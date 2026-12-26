from datetime import datetime, timezone

from pydantic import BaseModel

from categories import impact
from data_selection_client import DataSelectionError, update_journal_categories
from financial_ids import uuid7


class Catalog(BaseModel):
    revision: str
    items: list[dict]


class Receipt(BaseModel):
    message: str


def manager(envelope=None, request=None):
    message = ""
    if envelope is not None:
        try:
            message = update_journal_categories("manage_categories", {"envelope": envelope}, Receipt).message
        except DataSelectionError as exc:
            message = str(exc)
    try:
        catalog = update_journal_categories("category_hierarchy", {}, Catalog)
    except DataSelectionError:
        return message + " No s’ha pogut carregar la jerarquia.", None
    return render(catalog.items, catalog.revision, message, request)


def render(items, revision, message="", request=None):
    nodes, rows = [], []
    ready = any(item["classification"] for item in items)
    for item in items:
        key, kind = item["key"], item["classification"]
        state = "Activa" if item["active"] else "Arxivada"
        counts = impact(item["dependencies"])
        descendants = [c for c in items if key in c["ancestors"]]
        if descendants:
            entries = sum(c["dependencies"].get("assentaments", 0) for c in descendants)
            counts += f" · Subarbre: {len(descendants)} descendents amb {entries} assentaments"
        role = kind or "Pendent de classificació"
        rows.append([item["path"], role, state, counts, item["description"]])
        actions, destinations = {}, []
        if kind and item["active"]:
            actions["create"] = "Crear subcategoria de"
        if ready and (item["parent"] or not kind):
            actions["edit"] = "Editar"
            destinations = [
                d["key"]
                for d in items
                if kind
                and d["classification"] == kind
                and d["active"]
                and key not in d["ancestors"]
                and d["key"] not in (key, item["parent"])
            ]
            if destinations:
                actions["move"] = "Moure a un altre grup"
            if item["active"]:
                actions["archive"] = "Arxivar"
            else:
                actions["restore"] = "Restaurar"
            actions["delete"] = "Eliminar"
        nodes.append(
            dict(
                key=key,
                parent=item["parent"],
                label=item["label"],
                path=item["path"],
                description=item["description"],
                detail=f"{role} · {state} · {counts}",
                actions=actions,
                destinations=destinations,
            )
        )
    if request:
        target = next((node for item, node in zip(items, nodes)
                       if item["classification"] == request.type.value.lower() and "create" in node["actions"]
                       and (node["key"] == str(request.parent_id) if request.parent_id else not node["parent"])), None)
        if target:
            target["draft"] = {"name": request.name, "description": request.description}
            message = f"Revisa la nova categoria {request.name} sota {target['label']} abans de confirmar."
        else:
            message = "Tria una categoria superior activa de la classificació indicada."
    title = "Categories del diari"
    summary = (
        message
        or f"{title} · {len(rows)} categories, {sum(not i['classification'] for i in items)} pendents de classificació."
    )
    if not ready:
        summary += " Cal inicialitzar les arrels per editar."
    handle = uuid7(datetime.now(timezone.utc))
    workspace = dict(
        version=1,
        activity="financial.category_management",
        type="financial.category_manager",
        scope="categories",
        title=title,
        short_title="Categories",
        result_ref=handle,
        ttl_s=120,
        description=summary,
        components=[{"type": "table"}, {"type": "actions"}],
    )
    if not nodes or len(nodes) > 500:
        summary += " Vista de només lectura."
    sheet = dict(
        mode="save",
        skill="manage_categories",
        scope="categories",
        label=title,
        currency="—",
        period="tree",
        revision=str(revision),
        keys=[n["key"] for n in nodes],
        nodes=nodes,
    )
    return summary, {
        "format": "table",
        "title": title,
        "selection_id": handle,
        "result_kind": "report",
        "columns": ["Ruta", "Tipus", "Estat", "Dependències", "Descripció"],
        "rows": rows,
        "summary": summary,
        "urn:ermes:workspace:v1": workspace,
        "urn:ermes:worksheet:v1": sheet if 0 < len(nodes) <= 500 else None,
    }
