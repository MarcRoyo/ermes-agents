from a2a.types import AgentSkill


CREATE_BUDGET = "create_budget"
EDIT_BUDGET = "edit_budget"
LIST_BUDGETS = "list_budgets"
CREATE_FINANCIAL_GOAL = "create_financial_goal"
LIST_FINANCIAL_GOALS_WITH_STATUS = "list_financial_goals_with_status"
ADD_CATEGORY = "add_category"
AUTO_CATEGORIZE_JOURNAL_ENTRIES = "auto_categorize_journal_entries"
ASSIGN_JOURNAL_CATEGORY = "assign_journal_category"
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


AGENT_SKILLS = [
    AgentSkill(id=LIST_BUDGETS, name="List budgets", description="List budgets by period.",
               tags=["finance", "budgets"], examples=["Llista els pressupostos"]),
    AgentSkill(id=CREATE_BUDGET, name="Create budget", description="Create a period budget after confirmation.",
               tags=["finance", "budgets"], examples=["Crea un pressupost per al gener"]),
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
        description="Lists imported journal entries from the Delta table.",
        tags=["accounting", "finance"],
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
        description="Filters or summarizes imported journal entries using a read-only SQL query. Optional record_id (UUID).",
        tags=["accounting", "finance", "sql"],
        examples=["Llista els assentaments comptables de novembre"],
    ),
    AgentSkill(
        id=QUERY_BANK_ACCOUNTS,
        name="Query bank accounts",
        description=(
            "Lists the registered bank accounts. The optional filters object supports exact matches "
            "on bank_account_id, asset_id, institution_id, iban, account_holder, institution_short_name, bic, currency, account_type, alias, and asset status."
        ),
        tags=["banking", "finance"],
        examples=["Digues quins comptes bancaris tinc", "Mostra els comptes actius en EUR"],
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
        id=ASSIGN_JOURNAL_CATEGORY,
        name="Assign a category to selected journal entries",
        description="Assigns an existing category to a saved selection. Supply category (name or ID).",
        tags=["requires:selection", "accounting", "finance", "categories"],
        examples=["Assign category Groceries to the previous selection"],
    ),
    AgentSkill(
        id=ASSIGN_JOURNAL_CATEGORY_BY_RECORD_ID,
        name="Assign a category to a journal entry by record ID",
        description="Assign a single entry. Supply record_id (UUID) and category (name or ID).",
        tags=["accounting", "finance", "categories"],
    ),
    AgentSkill(
        id=AUTO_CATEGORIZE_JOURNAL_ENTRIES,
        name="Automatically categorize selected journal entries",
        description="Applies published deterministic category rules to a saved journal selection.",
        tags=["requires:selection", "accounting", "finance", "categories"],
        examples=["Categoritza automàticament els assentaments comptables de l’última selecció"],
    ),
    AgentSkill(
        id=JOURNAL_CATEGORY_DISTRIBUTION,
        name="Journal entries by category",
        description=(
            "Shows journal entry counts and total amounts by category and currency. "
            "Optionally filters by operation date; defaults to all dates."
        ),
        tags=["accepts:selection", "accounting", "finance", "categories"],
        examples=[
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
        description="List holdings. Supply view: assets, liabilities, brokerage, managed or institutions.",
        tags=["finance"],
        examples=["Llista les meves carteres gestionades", "Llista les meves institucions"],
    ),
]
