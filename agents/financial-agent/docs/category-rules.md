# Journal category rules

This proposed version 1 format defines how the financial agent can assign categories to `journal_entries`. A rule combines conditions on a movement with an action that assigns an existing category. Exact conditions can run locally. Rules that need inference can use semantic similarity or a classifier after their deterministic conditions pass.

## Rule document

```json
{
  "schema_version": 1,
  "rules": [
    {
      "id": "transfer-description",
      "enabled": true,
      "priority": 300,
      "when": {
        "field": "description",
        "op": "contains",
        "value": "Traspaso",
        "case_sensitive": false
      },
      "then": {
        "category_id": "31a9d260-ec48-41dd-9249-f5134dae5f89"
      }
    },
    {
      "id": "inversis-business-account",
      "enabled": true,
      "priority": 200,
      "when": {
        "all": [
          { "field": "account_number", "op": "eq", "value": "0001" },
          { "field": "description", "op": "contains", "value": "Inversis" }
        ]
      },
      "then": {
        "category_id": "a1ef563c-0778-4033-ba00-afdf8206ad95"
      }
    },
    {
      "id": "small-investment-on-account-0003",
      "enabled": true,
      "priority": 100,
      "when": {
        "all": [
          { "field": "account_number", "op": "eq", "value": "0003" },
          { "field": "currency", "op": "eq", "value": "EUR" },
          { "field": "amount", "op": "lt", "value": "50.00", "absolute": true },
          {
            "field": "description",
            "op": "semantic_similarity",
            "value": "Inversiones",
            "profile": "finance-multilingual-v1",
            "min_score": 0.8
          }
        ]
      },
      "then": {
        "category_id": "a1ef563c-0778-4033-ba00-afdf8206ad95"
      }
    }
  ]
}
```

The example UUIDs stand for **Traspaso** and **Negocios**. Use IDs from the `categories` Delta table. The `0001` and `0003` values stand for the full strings stored in `account_number`. For banks that return longer account identifiers, use the full stored value. The third rule matches amounts strictly below €50 in magnitude, so both €49.99 and −€49.99 qualify.

Each rule requires a unique, stable string `id`, a boolean `enabled`, an integer `priority`, a `when` expression, and a `then.category_id`. Larger priorities take precedence. Reject unsupported schema versions, unknown properties or operators, invalid condition types, and unknown or inactive category IDs when publishing a rule set. Resolve the category by ID again at assignment time to account for catalog changes.

## Conditions

A `when` expression is a single condition or a group. Use `{"all": [...]}` to require every child, `{"any": [...]}` to require at least one child, and `{"not": {...}}` to negate a child. Groups can nest and their arrays must have at least one child. Each expression uses one of these forms.

| Operator | Fields | Meaning |
| --- | --- | --- |
| `eq`, `ne`, `in` | Text, dates, decimals | Exact equality, inequality, or membership. `in` takes an array of values. |
| `contains`, `starts_with`, `ends_with` | Text | Literal substring, prefix, or suffix. |
| `regex` | Text | Search for a regular-expression match. Use anchors for full-field matching. Compile patterns at publication and bound execution time. |
| `lt`, `lte`, `gt`, `gte` | Dates, decimals | Ordered comparison. `absolute: true` compares the magnitude of an amount or balance. The default compares the signed value. |
| `is_null`, `is_not_null` | Any supported field | Test for a null value. Omit `value`. |
| `semantic_similarity` | `description` | Compare the description embedding with the example in `value`, using cosine similarity and an inclusive `min_score` between 0 and 1. |
| `infer` | `description` | Ask a configured classifier whether the description satisfies a predicate. Use `criterion` instead of `value` and require a positive decision with confidence at or above `min_score`. |

Supported text fields include `description`, `account_number`, `currency`, `reference_1`, `reference_2`, and `account_holder`. Use strings to preserve leading zeroes in account numbers and references. Text comparisons default to case-sensitive for identifiers and exact comparisons, and case-insensitive for literal substring, prefix, and suffix matching. Regex is case-sensitive by default. Supported text operators can override this with `case_sensitive`. Use Unicode case folding for case-insensitive literal comparisons.

Use ISO `YYYY-MM-DD` strings for `operation_date` and `value_date`, and decimal strings for `amount` and `balance`. Compare money as decimals. Add a `currency` condition when a threshold depends on the currency. A null field fails ordinary comparisons, including `ne`. Use an explicit null condition when nulls should qualify.

A regex for descriptions starting with a standalone `TRASPASO` and an inference predicate for investment fees can be written as follows.

```json
{
  "any": [
    {
      "field": "description",
      "op": "regex",
      "value": "^TRASPASO\\b",
      "case_sensitive": false
    },
    {
      "field": "description",
      "op": "infer",
      "criterion": "The description refers to an investment management fee.",
      "profile": "finance-classifier-v1",
      "min_score": 0.9
    }
  ]
}
```

Inference profiles identify a server-configured model and version. An embedding profile also fixes the vector dimensions, similarity metric, and text preprocessing. A classifier profile fixes its prompt version and a validated response contract with a boolean `matches` and a numeric `confidence` in the range [0, 1]. Treat descriptions as input data. The classifier answers the predicate and the rule supplies the category ID. Calibrate thresholds on representative labeled movements for each profile.

## Evaluation and assignment

1. Evaluate new, uncategorized movements after import deduplication. Use the same evaluator for explicit backfills. Preserve categories already assigned to a movement, including manual assignments.
2. Load an immutable rule-set revision and evaluate enabled rules by descending priority. Use exact account and currency conditions to narrow candidates only when the expression guarantees those conditions. Short-circuit `all` after a false child and `any` after a true child. For example, a movement from account `0001` cannot reach the semantic check in the third rule.
3. At the highest matching priority, assign the category if all matching rules agree. If matching rules disagree, leave the movement uncategorized and record the conflict. Lower priorities are considered once every higher-priority rule is known to have failed. A timeout, unavailable model, or malformed inference result makes that condition undecided. Negation preserves that state. Leave the movement pending if an undecided rule could change the winning category.
4. Write the active category's ID and current name to `journal_entries.category_id` and `journal_entries.category_name`. Use `record_id` for the update and recheck that the movement is uncategorized at commit time. Where available, record the rule ID, rule-set revision, inference profile and score, and outcome in an assignment audit. A retry should leave an existing assignment intact.

## Delta storage and vector indexing

| Store | Contents and role |
| --- | --- |
| Delta `categories` | Authoritative category catalog, including IDs, names, descriptions, and activation state. |
| Delta `journal_entries` | Authoritative movement rows and their assigned category IDs and names. |
| Delta `category_rules` (proposed) | Validated rule definitions, schema version, and published revision. Deterministic and inference-based rules both belong here. |
| Milvus (optional index) | Embeddings for semantic rule examples and, when explicitly enabled, selected category descriptions or approved labeled examples. Each vector carries its rule or category ID, revision, and embedding profile. |

Persist rule and category changes to Delta first. Publish vector changes asynchronously and key upserts by source ID, revision, and profile. Ignore stale versions and disabled entries. Rules with only deterministic conditions need no embeddings. Only index fields needed for matching, such as a rule's example phrase. Account numbers, amounts, and references can stay in Delta and be checked by deterministic predicates.

For a small eligible rule set, compare the movement embedding directly with the corresponding example embeddings. At larger scale, Milvus can retrieve candidates by profile and applicable rule scope. Verify similarity against the rule threshold and check all remaining predicates before assigning anything. Approximate nearest-neighbor results can miss candidates. Use an exact check or leave the result pending where an omitted candidate could alter priority or conflict resolution. If the vector index is unavailable or stale, deterministic rules can still run when their outcome is conclusive.
