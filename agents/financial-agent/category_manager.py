from datetime import datetime, timezone

from pydantic import BaseModel

from categories import ROOTS, impact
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
    ready = {i["classification"] for i in items if not i["parent"] and i["active"] and i["classification"]} == ROOTS.keys()
    items = sorted(items, key=lambda i: (not i["classification"], bool(i["parent"])))
    by_id = {i["key"]: i for i in items}
    for item in items:
        key, kind = item["key"], item["classification"]
        state = "Activa" if item["active"] else "Arxivada"
        counts = impact(item["dependencies"])
        descendants = [c for c in items if key in c["ancestors"]]
        if descendants:
            entries = sum(c["dependencies"].get("assentaments", 0) for c in descendants)
            counts += f" · Subarbre: {len(descendants)} descendents amb {entries} assentaments"
        role = kind or "Pendent de classificació"
        inverted = item.get("invert_sign")
        if inverted is not None:
            state += " · Signe " + ("invertit" if inverted else "original")
            if item["parent"]:
                state += " (heretat)"
            else:
                state += " · Afecta tota la branca i tots els mesos. El diari no canvia."
        rows.append([item["path"], role, state, counts, item["description"]])
        actions, destinations = {}, []
        unavailable = {}
        hint = ""
        if ready and kind and item["active"]:
            actions["create"] = "Crear subcategoria de" if item["parent"] else "Crear categoria sota"
        else:
            unavailable["create"] = "Crear subcategoria"
            hint = "Cal una categoria superior activa i classificada."
        if not ready:
            hint = "Demana a l’administrador que inicialitzi Ingressos, Despeses i Transferències amb la migració sense assignacions. Després actualitza l’espai."
        elif kind and not item["parent"]:
            hint = "Arrel protegida. Pots crear categories a sota."
            if inverted is not None:
                actions["toggle"] = "Conservar el signe original de" if inverted else "Invertir el signe de"
        if ready and (item["parent"] or not kind):
            actions["edit"] = "Editar"
            destinations = [
                d["key"]
                for d in items
                if d["classification"] and (not kind or d["classification"] == kind)
                and d["active"]
                and key not in d["ancestors"]
                and d["key"] not in (key, item["parent"])
            ]
            if destinations:
                if kind:
                    actions["move"] = "Canviar el pare de"
                else:
                    actions["assign"] = "Classificar"
                    hint = "Tria un pare per classificar aquesta branca. Es conservaran els identificadors i les referències."
            else:
                unavailable["move"] = "Canviar el pare"
                hint = "No hi ha cap altre pare actiu compatible."
            refs = item["dependencies"]
            if item["active"]:
                if (refs.get("regles actives") or refs.get("línies de pressupost")
                        or any(c["active"] for c in descendants)):
                    unavailable["archive"] = "Arxivar"
                    hint += " Per arxivar, revisa els fills actius, les regles actives i les línies de pressupost."
                else:
                    actions["archive"] = "Arxivar"
            elif any(not by_id[k]["active"] for k in item["ancestors"]):
                unavailable["restore"] = "Restaurar"
                hint += " Restaura primer les categories superiors."
            else:
                actions["restore"] = "Restaurar"
            if refs:
                hint += " Les dependències impedeixen eliminar la categoria."
            actions["delete"] = "Eliminar"
        else:
            unavailable.update(edit="Editar", move="Canviar el pare", archive="Arxivar", delete="Eliminar")
        nodes.append(
            dict(
                key=key,
                parent=item["parent"],
                label=item["label"],
                path=item["path"],
                description=item["description"],
                detail=f"{role} · {state} · {counts}",
                group="Pendents de classificació" if ready and not kind and not item["parent"] else None,
                unavailable=unavailable,
                hint=hint,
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
        refresh_skill="list_categories",
        refresh_label="Actualitzar les categories",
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
