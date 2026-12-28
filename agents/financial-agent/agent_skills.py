from a2a.types import AgentSkill


MONTHLY_OVERVIEW = "monthly_financial_overview"
MONTHLY_PLANNER = "plan_monthly_budget"
CREATE_BUDGET = "create_budget"
EDIT_BUDGET = "edit_budget"
LIST_BUDGETS = "list_budgets"
CREATE_FINANCIAL_GOAL = "create_financial_goal"
LIST_FINANCIAL_GOALS_WITH_STATUS = "list_financial_goals_with_status"
ADD_CATEGORY = "add_category"
AUTO_CATEGORIZE_JOURNAL_ENTRIES = "auto_categorize_journal_entries"
ASSIGN_JOURNAL_CATEGORY_BY_SELECTION = "assign_journal_category_by_selection"
ASSIGN_JOURNAL_CATEGORY_BY_RECORD_ID = "assign_journal_category_by_record_id"
MANAGE_CATEGORIES = "manage_categories"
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
    AgentSkill(id="monitor_financial_plan",name="Long-term financial monitoring",
        description="Inspect monthly actual observations, deviation attribution and updated forecasts against approved baselines.",
        tags=["finance","planning","requires:signed-context"],
        examples=['Com va el meu pla financer?', 'Ens estem desviant del pla financer?', 'Quants diners hem aportat respecte al que teníem previst?', 'Actualitza la previsió dels meus objectius financers.', 'Quins objectius financers van endarrerits?', 'Per què ens estem desviant del pla?', "Mostra'm les desviacions del pla financer original.", '¿Cómo va mi plan financiero?', '¿Nos estamos desviando de nuestros objetivos financieros?', 'Actualiza la previsión de mi plan financiero.', '¿Cuánto hemos aportado respecto a lo previsto?', 'Explícame las desviaciones de mi estrategia financiera.', 'How is my financial plan progressing?', 'Are we behind our approved financial strategy?', 'Update my long-term financial forecast.', 'Compare actual contributions with planned contributions.', 'Explain the deviations from my financial baseline.', 'Show the actual financial observations for my plan.', 'Which financial observations are missing from my plan?', 'Attribute actual balances to my virtual financial pools.', 'Show the unexplained residual in my financial plan.', 'Compare current and forecast deviations for my financial plan.']),
    AgentSkill(id="confirm_financial_observation",name="Confirm financial evidence",
        description="Explicit signed monitoring confirmations only.",tags=["finance","contextual-only"],examples=[]),
    AgentSkill(id="financial_baselines",name="Approved financial strategies",
        description="Inspect active and historical financial baselines or begin explicit approval, replacement or termination review.",
        tags=["finance","planning","requires:signed-context"],
        examples=['Vull aprovar aquest pla financer.', "Mostra'm el meu pla financer aprovat.", 'Quina és la meva estratègia financera actual?', "Mostra'm les versions aprovades del meu pla financer.", 'Vull substituir el pla financer actual per aquesta nova versió.', 'Quines previsions vaig aprovar inicialment?', 'Quiero aprobar este plan financiero.', 'Muéstrame mi estrategia financiera aprobada.', 'Compara las versiones aprobadas de mi plan financiero.', 'Quiero sustituir el plan financiero actual.', 'Approve this financial plan.', 'Show my approved financial strategy.', 'Show my original financial baseline.', 'Compare my approved financial plans.', 'Replace my active financial baseline.', 'Terminate my approved baseline.', 'Show my approved baseline rather than a new forecast.', 'Show my historical approved strategies.']),
    AgentSkill(id="list_financial_plans",name="Coordinated financial plans",
        description="Create, inspect and compare multi-goal long-term drafts with dated expenditure, protected reserves, transfers and changing capacity.",
        tags=["finance","planning","requires:signed-context"],
        examples=['Vull crear un pla financer a llarg termini.', 'Vull planificar tots els meus objectius financers.', "Mostra'm els meus plans financers.", 'Podré assolir tots aquests objectius alhora?', 'Compara aquests dos plans financers.', 'Quiero crear un plan financiero a largo plazo.', 'Quiero planificar conjuntamente mis objetivos financieros.', 'Compara mis planes financieros.', 'Create a long-term financial plan.', 'Can I fund all these financial goals simultaneously?', 'Show my financial plans.', 'Compare these financial strategies.',
            'Schedule dated expenditure in my financial plan.', 'Will spending consume capital in my coordinated plan?', 'Redistribute contributions across my financial plan.', 'Protect a reserve in my financial plan.', 'Check future capacity deficits in my financial plan.']),
    AgentSkill(id="manage_financial_plans",name="Confirm financial plan changes",
        description="Signed draft plan mutations only.",tags=["finance","contextual-only"],examples=[]),
    AgentSkill(id="financial_planning_resources",name="Planning resources and contribution capacity",
        description="Inspect funding limits, monthly capacity, overlap and simultaneous allocations across goals.",
        tags=["finance","planning","requires:signed-context"],
        examples=["Quins recursos financers tinc disponibles?", "Vull definir el capital disponible per als meus objectius.",
        "Quina capacitat d'aportació mensual tinc?", "Comprova si aquests objectius comparteixen els mateixos diners.",
        "Valida si puc finançar aquests objectius simultàniament.", "Quiero ver mis recursos financieros disponibles.",
        "Calcula mi capacidad mensual de aportación.", "Comprueba si estoy asignando el mismo dinero a varios objetivos.",
        "Show my financial planning resources.", "Define my monthly contribution capacity.",
        "Validate the funding allocations for these financial goals.", "Do my planned contributions exceed monthly capacity?",
        "Which planning resources overlap?", "Is this goal capital mapped to a funding resource?"]),
    AgentSkill(id="save_planning_context",name="Confirm planning context",
        description="Signed planning context transitions only.",tags=["finance","contextual-only"],examples=[]),
    AgentSkill(id="list_financial_simulations", name="Saved financial simulations",
        description="Find, reopen or compare previously saved financial goal simulations.",
        tags=["finance", "simulations", "requires:signed-context"],
        examples=["Vull veure les meves simulacions financeres", "Obre la simulació que vaig guardar per als estudis universitaris",
                  "Compara les simulacions del meu objectiu financer", "Vull recuperar la projecció que vaig guardar",
                  "Quiero ver mis simulaciones financieras", "Abre la simulación que guardé", "Compara las proyecciones de este objetivo",
                  "Show my saved financial simulations", "Open my previous financial projection",
                  "Compare the scenarios for this financial goal"]),
    AgentSkill(id="manage_financial_simulations", name="Confirmed simulation changes",
        description="Only signed workspace actions. Use list_financial_simulations for interactive changes.",
        tags=["finance", "contextual-only"], examples=[]),
    AgentSkill(id="project_financial_goal", name="Project a financial goal",
        description="Simulate future accumulation, deadline funding, inflation or required monthly contributions for one financial goal.",
        tags=["finance", "goals", "projection", "requires:signed-context"],
        examples=["Projecta el meu objectiu financer", "Projecta aquest objectiu financer", "Quan podré assolir el meu objectiu?",
                  "Quant hauria d’estalviar cada mes?", "Podré arribar al meu objectiu abans del 2035?",
                  "Vull simular la rendibilitat del meu objectiu financer", "Vull veure una projecció dels meus objectius financers",
                  "Proyecta este objetivo financiero", "¿Cuándo podré alcanzar mi objetivo?",
                  "¿Cuánto tendría que ahorrar cada mes?", "Quiero simular diferentes aportaciones",
                  "Project my financial goal", "When will I achieve this goal?",
                  "How much do I need to contribute each month?", "Simulate the effect of inflation on my financial goal"]),
    AgentSkill(id=MONTHLY_OVERVIEW, name="Monthly financial overview",
        description="Show monthly finances and compare expenses by category with a budget. Read only.",
        tags=["finance", "budgets", "monthly"],
        examples=["Vull veure com van les finances aquest mes.", "Vull veure les finances del mes de novembre.",
                  "Vull comparar les despeses d'aquest mes amb el pressupost.",
                  "Quiero comparar mis gastos de este mes con el presupuesto", "Cómo van mis finanzas en noviembre",
                  "Show my finances this month", "Compare monthly spending with my budget"]),
    AgentSkill(id=MONTHLY_PLANNER, name="Open monthly budget planner",
        description="Start a new monthly budget or review a monthly draft interactively. Opens the planner without saving.",
        tags=["finance", "budgets", "monthly"],
        examples=["Vull crear un nou pressupost mensual.", "Obre el planificador mensual",
                  "Quiero crear un presupuesto mensual", "Planificar el presupuesto del mes",
                  "Create a new monthly budget", "Open my monthly budget planner"]),
    AgentSkill(id=LIST_BUDGETS, name="List budgets", description="List planned budgets (pressupostos) by period.",
        tags=["finance", "budgets"],
        examples=[
            "Llista els pressupostos",
            "Consulta els pressupostos previstos",
            "Ver mis presupuestos mensuales",
            "Which budgets have I planned?",
        ],
    ),
    AgentSkill(id=CREATE_BUDGET, name="Create budget", description="Create a period budget after confirmation.",
        tags=["finance", "budgets"],
        examples=[
            "Vull crear un nou pressupost",
            "Crear un presupuesto",
            "Create a budget",
            "Prepara un pressupost nou",
            "Preparar otro presupuesto",
            "Start a new budget draft",
        ],
    ),
    AgentSkill(id=EDIT_BUDGET, name="Edit budget", description="Edit a budget by name or ID after confirmation.",
        tags=["finance", "budgets"],
        examples=[
            "Modifica l’estalvi del pressupost de gener",
            "Revisa i modifica el pressupost existent",
            "Ajustar un presupuesto existente",
            "Update the current budget",
        ],
    ),
    AgentSkill(
        id=CREATE_FINANCIAL_GOAL, name="Create financial goal",
        description="Draft a financial target and save it after explicit confirmation.",
        tags=["finance", "goals"],
        examples=[
            "Crea un objectiu financer de 10000 EUR en efectiu",
            "Em proposo estalviar 3000 euros aquest any",
            "Crear una meta de ahorro para diciembre",
            "Set a financial goal of 5000 euros",
        ],
    ),
    AgentSkill(
        id=LIST_FINANCIAL_GOALS_WITH_STATUS, name="List financial goals with status",
        description="List financial goals with their status, target and current valuation.",
        tags=["finance", "goals"],
        examples=[
            "Com van els meus objectius financers?",
            "Quin progrés tenen les metes d'estalvi?",
            "Ver el progreso de mis objetivos financieros",
            "Review progress towards my financial goals",
            "¿Cuánto falta para alcanzar mis metas de ahorro?",
            "How are my savings targets doing?",
        ],
    ),
    AgentSkill(
        id=LIST_ACCOUNTING_ENTRIES,
        name="List accounting entries",
        description="List all imported journal entries without filters or grouping.",
        tags=["accepts:recent-results", "accounting", "finance"],
        examples=[
            "list accounting entries",
            "Ensenya tots els assentaments importats",
            "Listado completo de apuntes contables",
            "Show the entire journal without filters",
        ],
    ),
    AgentSkill(
        id=READ_ATTACHED_FILE,
        name="Read attached file",
        description="Returns uploaded UTF-8 text and legacy Excel .xls workbooks as Markdown.",
        tags=["requires:attachments", "attachments", "files"],
        examples=[
            "Read the attached file",
            "Llegeix el full de càlcul adjunt",
            "Muéstrame el contenido del fichero de texto",
            "Preview this Excel workbook",
        ],
    ),
    AgentSkill(
        id=IMPORT_ATTACHED_FILE,
        name="Import attached file",
        description="Imports Excel bank movements into the journal_entries Delta table.",
        tags=["requires:attachments", "attachments", "accounting", "import"],
        examples=[
            "Import attached file",
            "Importa el fitxer adjunt",
            "Carrega els moviments bancaris del full Excel",
            "Importa el extracto bancario adjunto al diario",
            "Import transactions from this Excel statement",
        ],
    ),
    AgentSkill(
        id=QUERY_JOURNAL_ENTRIES,
        name="Query journal entries",
        description="Filter journal entries by date, amount or record UUID. For counts and sums by category use the category report.",
        tags=["accepts:recent-results", "accounting", "finance", "sql"],
        examples=[
            "Llista els assentaments comptables de novembre",
            "Digues els meus assentaments contables de desembre",
            "Llista els assentaments comptables de desembre sense categoritzar",
            "Cerca moviments comptables de març",
            "Consultar los asientos contables del mes de abril",
            "Find journal entries recorded in June",
            "Busca apunts comptables per import",
            "Busca movimientos de noviembre",
            "Look up ledger entries by date",
        ],
    ),
    AgentSkill(
        id=QUERY_BANK_ACCOUNTS,
        name="Query bank accounts",
        description=(
            "Query bank accounts. Llistar comptes bancaris, incloent saldos i IBAN. Optional filters match "
            "on bank_account_id, asset_id, institution_id, iban, account_holder, institution_short_name, bic, currency, account_type, alias, and asset status."
        ),
        tags=["banking", "finance"],
        examples=[
            "Voldria llistar les meves contes bancaries",
            "Voldria llistar els meus comptes bancaris",
            "Digues quins comptes bancaris tinc",
            "Mostra els comptes actius en EUR",
            "Ensenya'm els saldos dels comptes del banc",
            "Consulta mis cuentas bancarias en euros",
            "Which bank accounts are denominated in EUR?",
            "¿Qué cuentas tengo en el banco?",
            "Show bank balances and IBANs",
        ],
    ),
    AgentSkill(
        id=ADD_CATEGORY,
        name="Add category",
        description=(
            "Prepares a journal category for confirmation. Send a data part with skill, name, and type "
            "(INCOME, EXPENSE or TRANSFER). Optional fields are parent_id and description."
        ),
        tags=["accounting", "finance", "categories"],
        examples=[
            "Add an expense category named Groceries",
            "Afegeix una categoria de despeses",
            "Crea una categoria per als ingressos",
            "Añade una categoría de gasto llamada Ocio",
            "Create an income category called Salary",
        ],
    ),
    AgentSkill(id=MANAGE_CATEGORIES, name="Confirmed category change",
        description="Only for signed category workspace actions. Open list_categories to manage categories.",
        tags=["finance", "categories"], examples=[]),
    AgentSkill(
        id=LIST_CATEGORIES,
        name="List categories",
        description="Lists active and inactive journal categories in display order.",
        tags=["accounting", "finance", "categories"],
        examples=[
            "Voldria veure les meves categories.",
            "Mostra'm les meves categories.",
            "Vull gestionar les categories dels assentaments comptables.",
            "Quiero gestionar las categorías de mis asientos contables",
            "Muéstrame mis categorías",
            "Manage my journal categories",
            "List categories",
            "Llista les categories",
            "Quines categories de despesa hi ha?",
            "Enséñame las categorías activas e inactivas",
            "Show my journal categories",
        ],
    ),
    AgentSkill(
        id=ASSIGN_JOURNAL_CATEGORY_BY_SELECTION,
        name="Assign a category to selected journal entries",
        description="Use only when the user refers to a previous selection. Assign the category to all selected rows.",
        tags=["accepts:recent-results", "requires:selection", "accounting", "finance", "categories"],
        examples=[
            "Assign category Groceries to the previous selection",
            "Canvia la categoria dels assentaments seleccionats a Transport",
            "Classifica aquests moviments com a Menjar",
            "Pon la categoría Viajes a la selección anterior",
            "Label the selected transactions as Travel",
        ],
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
            "Clasifica el asiento <uuid> como <category>",
            "Move transaction <uuid> to category <category>",
        ],
        tags=["accounting", "finance", "categories"],
    ),
    AgentSkill(
        id=AUTO_CATEGORIZE_JOURNAL_ENTRIES,
        name="Automatically categorize selected journal entries",
        description="Write only when explicitly asked to automatically assign categories using rules to selected entries.",
        tags=["accepts:recent-results", "requires:selection", "accounting", "finance", "categories"],
        examples=[
            "Aplica les regles per categoritzar automàticament els assentaments seleccionats",
            "Categoritza aquests moviments amb les regles",
            "Clasifica automáticamente los asientos seleccionados",
            "Apply categorization rules to the previous selection",
        ],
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
            "Suma els imports per categoria",
            "Agrupar movimientos por categoría y sumar importes",
            "Break down journal totals by category",
        ],
    ),
    AgentSkill(
        id=FINANCIAL_ENTRY,
        name="Enter financial records",
        description="Create a bank account, institution, investment account, asset or liability via confirmed draft.",
        tags=["finance"],
        examples=[
            "Afegeix una cartera gestionada",
            "Vull donar d’alta un compte d’inversió",
            "Dona d’alta un compte bancari",
            "Registrar una nueva entidad financiera",
            "Add a brokerage account",
            "Create a new liability",
        ],
    ),
    AgentSkill(
        id=EDIT_FINANCIAL_RECORD,
        name="Edit financial records",
        description="Identifies an existing bank account, managed investment account, or institution, validates edits, and saves after confirmation.",
        tags=["finance"],
        examples=[
            "Canvia la descripció de la cartera gestionada Indexa Capital",
            "Canvia el titular del compte bancari",
            "Modifica el nom de la institució",
            "Corrige el titular de mi cuenta bancaria",
            "Update the description of my managed portfolio",
        ],
    ),
    AgentSkill(
        id=QUERY_PATRIMONY,
        name="Query patrimony",
        description="List holdings by group, including managed investment accounts.",
        tags=["finance"],
        examples=[
            "Llista les meves carteres gestionades",
            "Llista les meves institucions",
            "Consulta els meus comptes de valors i les carteres gestionades",
            "Ver mis cuentas de valores de bolsa",
            "Enséñame las carteras gestionadas por terceros",
            "Which brokerage accounts do I own?",
            "Show managed investment portfolios",
            "Review my assets and liabilities",
            "Quins actius i passius tinc?",
            "Consulta mis entidades financieras",
            "List my managed investment accounts",
        ],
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
        _input("type", "financial.category_type.v1", "INCOME, EXPENSE or TRANSFER"),
        _input("parent_id", "common.uuid.v1", "Parent category", False),
        _input("description", "common.string.v1", "Category description", False),
    ],
    ASSIGN_JOURNAL_CATEGORY_BY_SELECTION: [_CATEGORY],
    ASSIGN_JOURNAL_CATEGORY_BY_RECORD_ID: [dict(field, verbatim=True) for field in (_RECORD, _CATEGORY)],
}
_DRAFTS = {CREATE_BUDGET, EDIT_BUDGET, CREATE_FINANCIAL_GOAL, FINANCIAL_ENTRY, EDIT_FINANCIAL_RECORD}
_WRITES = _DRAFTS | {"confirm_financial_observation", "manage_financial_plans", "save_planning_context", "manage_financial_simulations", MANAGE_CATEGORIES, ADD_CATEGORY, IMPORT_ATTACHED_FILE, AUTO_CATEGORIZE_JOURNAL_ENTRIES,
                     ASSIGN_JOURNAL_CATEGORY_BY_SELECTION, ASSIGN_JOURNAL_CATEGORY_BY_RECORD_ID}
_EXCLUSIONS = {
    "project_financial_goal": ["Current goal status", "Monthly budget monitoring", "Current investment valuation"],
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
