from a2a.types import AgentSkill


CREATE_BUDGET = "create_budget"
EDIT_BUDGET = "edit_budget"
LIST_BUDGETS = "list_budgets"
CREATE_FINANCIAL_GOAL = "create_financial_goal"
LIST_FINANCIAL_GOALS_WITH_STATUS = "list_financial_goals_with_status"
ADD_CATEGORY = "add_category"
AUTO_CATEGORIZE_JOURNAL_ENTRIES = "auto_categorize_journal_entries"
ASSIGN_JOURNAL_CATEGORY_BY_SELECTION = "assign_journal_category_by_selection"
ASSIGN_JOURNAL_CATEGORY_BY_RECORD_ID = "assign_journal_category_by_record_id"
LIST_CATEGORIES = "list_categories"
CATEGORY_LIST_COMMANDS = {LIST_CATEGORIES, "list categories"}
QUERY_JOURNAL_ENTRIES = "query_journal_entries"
QUERY_BANK_ACCOUNTS = "query_bank_accounts"
JOURNAL_CATEGORY_DISTRIBUTION = "journal_category_distribution"
READ_ATTACHED_FILE = "read_attached_file"
IMPORT_ATTACHED_FILE = "import_attached_file"
LIST_ACCOUNTING_ENTRIES = "list_accounting_entries"
ACCOUNTING_COMMANDS = {LIST_ACCOUNTING_ENTRIES, "list accounting entries"}
ACCOUNTING_TITLE = "Journal entries"
EDIT_FINANCIAL_RECORD = "edit_financial_record"
FINANCIAL_ENTRY = "financial_entry"
QUERY_PATRIMONY = "query_patrimony"
PATRIMONY_VIEWS = ("assets", "liabilities", "brokerage", "managed", "institutions")


AGENT_SKILLS = [
    AgentSkill(id=LIST_BUDGETS, name="List budgets", description="List planned budgets (pressupostos) by period.",
               tags=["finance", "budgets"], examples=["Llista els pressupostos"]),
    AgentSkill(id=CREATE_BUDGET, name="Create budget", description="Create a period budget after confirmation.",
               tags=["finance", "budgets"], examples=["Vull crear un nou pressupost", "Crear un presupuesto", "Create a budget"]),
    AgentSkill(id=EDIT_BUDGET, name="Edit budget", description="Edit a budget by name or ID after confirmation.",
               tags=["finance", "budgets"], examples=["Modifica l’estalvi del pressupost de gener"]),
    AgentSkill(
        id=CREATE_FINANCIAL_GOAL, name="Create financial goal",
        description="Draft a financial target and save it after explicit confirmation.",
        tags=["finance", "goals"], examples=["Crea un objectiu financer de 10000 EUR en efectiu"],
    ),
    AgentSkill(
        id=LIST_FINANCIAL_GOALS_WITH_STATUS, name="List financial goals with status",
        description="List financial goals with their status, target and current valuation.",
        tags=["finance", "goals"], examples=["Com van els meus objectius financers?"],
    ),
    AgentSkill(
        id=LIST_ACCOUNTING_ENTRIES,
        name="List accounting entries",
        description="List all imported journal entries without filters or grouping.",
        tags=["accepts:recent-results", "accounting", "finance"],
        examples=[LIST_ACCOUNTING_ENTRIES, "list accounting entries"],
    ),
    AgentSkill(
        id=READ_ATTACHED_FILE,
        name="Read attached file",
        description="Returns uploaded UTF-8 text and legacy Excel .xls workbooks as Markdown.",
        tags=["requires:attachments", "attachments", "files"],
        examples=["Read the attached file"],
    ),
    AgentSkill(
        id=IMPORT_ATTACHED_FILE,
        name="Import attached file",
        description="Imports Excel bank movements into the journal_entries Delta table.",
        tags=["requires:attachments", "attachments", "accounting", "import"],
        examples=["Import attached file", "Importa el fitxer adjunt"],
    ),
    AgentSkill(
        id=QUERY_JOURNAL_ENTRIES,
        name="Query journal entries",
        description="Filter journal entries by date, amount or record UUID. For counts and sums by category use the category report.",
        tags=["accepts:recent-results", "accounting", "finance", "sql"],
        examples=["Llista els assentaments comptables de novembre"],
    ),
    AgentSkill(
        id=QUERY_BANK_ACCOUNTS,
        name="Query bank accounts",
        description=(
            "Query bank accounts. Llistar comptes bancaris, incloent saldos i IBAN. Optional filters match "
            "on bank_account_id, asset_id, institution_id, iban, account_holder, institution_short_name, bic, currency, account_type, alias, and asset status."
        ),
        tags=["banking", "finance"],
        examples=["Voldria llistar les meves contes bancaries", "Voldria llistar els meus comptes bancaris", "Digues quins comptes bancaris tinc", "Mostra els comptes actius en EUR"],
    ),
    AgentSkill(
        id=ADD_CATEGORY,
        name="Add category",
        description=(
            "Creates a journal category. Send a data part with skill, name, and type "
            "(INCOME or EXPENSE). Optional fields are parent_id, description, is_active, and sort_order."
        ),
        tags=["accounting", "finance", "categories"],
        examples=["Add an expense category named Groceries", "Afegeix una categoria de despeses"],
    ),
    AgentSkill(
        id=LIST_CATEGORIES,
        name="List categories",
        description="Lists active and inactive journal categories in display order.",
        tags=["accounting", "finance", "categories"],
        examples=["List categories", "Llista les categories"],
    ),
    AgentSkill(
        id=ASSIGN_JOURNAL_CATEGORY_BY_SELECTION,
        name="Assign a category to selected journal entries",
        description="Use only when the user refers to a previous selection. Assign the category to all selected rows.",
        tags=["accepts:recent-results", "requires:selection", "accounting", "finance", "categories"],
        examples=["Assign category Groceries to the previous selection",
                  "Canvia la categoria dels assentaments seleccionats a Transport"],
    ),
    AgentSkill(
        id=ASSIGN_JOURNAL_CATEGORY_BY_RECORD_ID,
        name="Assign a category to a journal entry by record ID",
        description=("Use for an explicit journal entry UUID even when a selection exists. "
                     "Copy the UUID into record_id and the category name or ID into category."),
        examples=[
            "Canvia l'assentament <uuid> a la categoria <category>",
            "Assigna la categoria <category> a l'assentament <uuid>",
            "Set the category of journal entry <uuid> to <category>",
        ],
        tags=["accounting", "finance", "categories"],
    ),
    AgentSkill(
        id=AUTO_CATEGORIZE_JOURNAL_ENTRIES,
        name="Automatically categorize selected journal entries",
        description="Write only when explicitly asked to automatically assign categories using rules to selected entries.",
        tags=["accepts:recent-results", "requires:selection", "accounting", "finance", "categories"],
        examples=["Aplica les regles per categoritzar automàticament els assentaments seleccionats"],
    ),
    AgentSkill(
        id=JOURNAL_CATEGORY_DISTRIBUTION,
        name="Show journal entry counts and totals grouped by category",
        description=(
            "Read-only report. Group existing entries by category and currency with counts and summed amounts. "
            "Report on selected entries or a new date range. "
            "Optionally filters by operation date; defaults to all dates."
        ),
        tags=["accepts:recent-results", "accounting", "finance", "categories"],
        examples=[
            "mostra els assentaments contables de la ultima selecció agrupats per categoria",
            "Agrupa'ls per categoria",
            "Agrupa els assentaments de gener per categoria",
            "Quants assentaments hi ha a cada categoria i quin import sumen?",
            "Digues quina distribució d'assentaments comptables tinc per categoria aquest novembre",
            "Quina distribució d'assentaments comptables per categoria he tingut del 16 al 23 de novembre?",
        ],
    ),
    AgentSkill(
        id=FINANCIAL_ENTRY,
        name="Enter financial records",
        description="Create a bank account, institution, investment account, asset or liability via confirmed draft.",
        tags=["finance"],
        examples=["Afegeix una cartera gestionada", "Vull donar d’alta un compte d’inversió"],
    ),
    AgentSkill(
        id=EDIT_FINANCIAL_RECORD,
        name="Edit financial records",
        description="Identifies an existing bank account, managed investment account, or institution, validates edits, and saves after confirmation.",
        tags=["finance"],
        examples=["Canvia la descripció de la cartera gestionada Indexa Capital", "Canvia el titular del compte bancari"],
    ),
    AgentSkill(
        id=QUERY_PATRIMONY,
        name="Query patrimony",
        description="List holdings by group, including managed investment accounts.",
        tags=["finance"],
        examples=["Llista les meves carteres gestionades", "Llista les meves institucions"],
    ),
]


def _input(name, kind, description, required=True, **constraints):
    return {"name": name, "type": kind, "description": description, "required": required, **constraints}


_RECORD = _input("record_id", "common.uuid.v1", "Journal entry UUID")
_CATEGORY = _input("category", "financial.category_reference.v1", "Category name or ID")
_INPUTS = {
    QUERY_BANK_ACCOUNTS: [_input("filters", "financial.account_filters.v1", "Exact matches", False, json_type="object")],
    QUERY_JOURNAL_ENTRIES: [{**_RECORD, "required": False}],
    QUERY_PATRIMONY: [_input(
        "view", "financial.patrimony_view.v1",
        "managed = carteres gestionades, brokerage = comptes de valors, assets = actius, "
        "liabilities = passius, institutions = entitats financeres",
        enum=list(PATRIMONY_VIEWS),
    )],
    ADD_CATEGORY: [
        _input("name", "common.string.v1", "Category name"),
        _input("type", "financial.category_type.v1", "INCOME or EXPENSE"),
        _input("parent_id", "common.uuid.v1", "Parent category", False),
        _input("description", "common.string.v1", "Category description", False),
        _input("is_active", "common.boolean.v1", "Active flag", False, json_type="boolean"),
        _input("sort_order", "common.integer.v1", "Display order", False, json_type="integer"),
    ],
    ASSIGN_JOURNAL_CATEGORY_BY_SELECTION: [_CATEGORY],
    ASSIGN_JOURNAL_CATEGORY_BY_RECORD_ID: [dict(field, verbatim=True) for field in (_RECORD, _CATEGORY)],
}
_DRAFTS = {CREATE_BUDGET, EDIT_BUDGET, CREATE_FINANCIAL_GOAL, FINANCIAL_ENTRY, EDIT_FINANCIAL_RECORD}
_WRITES = _DRAFTS | {ADD_CATEGORY, IMPORT_ATTACHED_FILE, AUTO_CATEGORIZE_JOURNAL_ENTRIES,
                     ASSIGN_JOURNAL_CATEGORY_BY_SELECTION, ASSIGN_JOURNAL_CATEGORY_BY_RECORD_ID}
_EXCLUSIONS = {
    AUTO_CATEGORIZE_JOURNAL_ENTRIES: ["Grouping, listing, counting or totaling entries by category"],
    JOURNAL_CATEGORY_DISTRIBUTION: ["Assigning categories or applying categorization rules"],
    ASSIGN_JOURNAL_CATEGORY_BY_SELECTION: ["A journal entry identified by record UUID"],
    ASSIGN_JOURNAL_CATEGORY_BY_RECORD_ID: ["Applying a category to a previous selection"],
    CREATE_BUDGET: ["Changing an existing budget", "Executing bank transactions"],
    EDIT_BUDGET: ["Creating a new budget"],
    LIST_BUDGETS: ["Bank account listings", "Changing budget data"],
    READ_ATTACHED_FILE: ["Importing movements"],
    QUERY_JOURNAL_ENTRIES: ["Grouping by category", "Changing categories"],
    LIST_ACCOUNTING_ENTRIES: ["Filtered or summarized queries"],
    EDIT_FINANCIAL_RECORD: ["Journal entries and category assignments"],
    FINANCIAL_ENTRY: ["Editing an existing record", "Creating budgets or goals"],
}


def _contract(skill):
    draft = skill.id in _DRAFTS
    write = skill.id in _WRITES
    conditions = []
    if "requires:attachments" in skill.tags:
        conditions.append({"id": "attachment", "description": "Uploaded file in the current session"})
    if "requires:selection" in skill.tags:
        conditions.append({"id": "selection", "description": "A journal selection is available"})
    outputs = [{"name": "response", "type": "common.text.v1"}]
    if skill.id == CREATE_BUDGET:
        outputs.append({"name": "task", "type": "a2a.task.v1"})
    elif draft:
        outputs.append({"name": "draft", "type": "financial.draft.v1"})
    elif not write and skill.id != READ_ATTACHED_FILE:
        outputs.append({"name": "table", "type": "common.table.v1"})
    return {
        "inputs": _INPUTS.get(skill.id, []),
        "outputs": outputs,
        "exclusions": _EXCLUSIONS.get(skill.id, []),
        "preconditions": conditions,
        "effects": [{"id": skill.id, "description": skill.description}] if write else [],
        "execution": {
            "side_effect": "write" if write else "read",
            "idempotent": not write,
            # The agent itself previews and confirms drafts before committing them.
            "requires_confirmation": False,
            "required_permissions": [],
        },
    }


SKILL_METADATA = {
    "domain": "financial",
    "skills": {skill.id: _contract(skill) for skill in AGENT_SKILLS},
}
