"""Financial simulation lifecycle and server-side worksheet bindings."""

import json
import re
from datetime import date
from decimal import Decimal
from uuid import uuid4

import goal_projection as gp
from data_selection_client import DataSelectionTableMissing, call_financial_data_tool
from simulation_contract import Configuration, signed, summary, utc

LIST = "list_financial_simulations"
WRITE = "manage_financial_simulations"
MUTATIONS = {"create", "update", "duplicate", "archive", "restore"}
NOTICE = "Alternatives independents. No es poden sumar els recursos. Cap simulació reserva capital ni és un pla aprovat."


def request(body, operation, **args):
    tool = "commit_simulation" if operation in MUTATIONS else "simulation_records"
    return call_financial_data_tool(tool, {"envelope": signed(body["owner"], operation, **args)})


def command(code, label, fields=(), count=0, maximum=None):
    write = code in MUTATIONS
    return dict(
        code=code,
        label=label,
        mode="save" if write else "open",
        skill=WRITE if write else LIST,
        minimum=count,
        maximum=maximum or count,
        fields=list(fields),
    )


def name_field(name=""):
    return dict(key="name", label="Nom de la simulació", kind="text", value=name[:64], options={})


def snapshot(g):
    return {k: g.get(k) for k in gp.COLUMNS}


def provenance(g, inputs, previous):
    result = {}
    stamp = utc()
    for key in ("opening", "monthly", "target"):
        value = inputs[key]
        source = previous.get(key)
        if key == "target":
            source = dict(
                source="financial_goal",
                identifier=g["financial_goal_id"],
                revision=g["updated_at"],
                method="target_value",
                original=g["target_value"],
                retrieved=stamp,
            )
        if not source or source["source"] == "manual":
            source = dict(source="manual", original=value, method="input", retrieved=stamp)
        if source.get("currency", inputs["currency"]) != inputs["currency"]:
            raise ValueError("La referència té una altra divisa. Torna a obrir la projecció.")
        result[key] = dict(
            source,
            amount=value,
            currency=inputs["currency"],
            confirmed_at=stamp,
            overridden=Decimal(value) != Decimal(source["original"]),
        )
    return result


def workspace(g, controls, state, result=None, *, saved=None, notes=()):
    text, table = gp.present(g, controls, result)
    sheet = table[gp.SHEET]
    state = dict(state, goal=snapshot(g), request=str(uuid4()))
    commands = [command("list", "Simulacions de l’objectiu")]
    values = {f["key"]: f["value"] for f in controls}
    state["values"] = values
    if values["currency"] and not state.get("blocked") and g["status"] == "active":
        commands += [
            command(
                "budget",
                "Consulta el pressupost",
                [dict(key="period", label="Mes (AAAA-MM)", kind="text", value="", options={})],
            ),
            command(
                "history",
                "Consulta el diari",
                [
                    dict(
                        key="period",
                        label="Mesos tancats",
                        kind="select",
                        value="6",
                        options={n: n for n in ("3", "6", "12")},
                    )
                ],
            ),
        ]
        if g["scope_type"] == "asset":
            commands.append(command("valuation", "Consulta la valoració"))
        if state.get("suggestion"):
            source = state["suggestion"]
            commands.append(
                command(
                    "use_reference",
                    "Aplica a l’esborrany",
                    [
                        dict(
                            key="amount",
                            label="Import a simular · referència " + source["original"],
                            kind="number",
                            value="",
                            options={},
                        )
                    ],
                )
            )
    if result:
        config = saved or dict(
            schema_version=1,
            goal=snapshot(g),
            inputs=values,
            provenance=provenance(g, values, state.get("provenance", {})),
            policy=result.inputs.policy,
            engine=result.engine,
            fingerprint=result.fingerprint,
            result=summary(result),
        )
        state.update(config=config, provenance=config["provenance"])
        if g["status"] == "active" and not state.get("blocked"):
            if state.get("id"):
                commands += [
                    command("update", "Actualitza la simulació", [name_field(state["name"])]),
                    command("duplicate", "Desa una còpia", [name_field()]),
                ]
            else:
                commands.append(command("create", "Desa la simulació", [name_field()]))
    else:
        state.pop("config", None)
    if state.get("id") and state.get("status") == "active":
        commands.append(
            command(
                "refresh",
                "Reinicia des de la versió desada amb data i fita noves",
                [dict(key="date", label="Nova data de càlcul", kind="date", value="", options={})],
            )
        )
    labels = list(dict.fromkeys([NOTICE, *state.get("changes", []), *notes]))
    if state.get("id"):
        table["title"] = table[gp.PANEL]["title"] = (
            f"{state['name'][:64]} · v{state['revision']} · {g['name'][:60]}"
        )
        labels.append(state["saved_label"])
    if state.get("suggestion") and state["suggestion"]["currency"] != values["currency"]:
        state.pop("suggestion")
        commands = [c for c in commands if c["code"] != "use_reference"]
    if state.get("suggestion"):
        observation = state["suggestion"]
        labels.append(
            f"Referència pendent · {observation['original']} {observation['currency']} · "
            f"{observation.get('period') or observation.get('effective')} · {observation['warnings']}"
        )
    state["original"] = bool(saved)
    if not saved:
        labels.append("Esborrany sense desar. Recalcular no desa els canvis.")
    for key, evidence in state.get("provenance", {}).items():
        label = {"opening": "Capital", "monthly": "Aportació", "target": "Fita"}[key]
        labels.append(
            f"{label} · {evidence['source']} · {evidence['original']} → {evidence['amount']} "
            f"{evidence['currency']} · {evidence.get('period') or evidence.get('effective') or ''} "
            f"· {evidence['method']} · {evidence['retrieved'][:10]} · "
            f"{'modificat manualment' if evidence['overridden'] else ''} {evidence.get('warnings', '')}"
        )
    sheet.update(binding=json.dumps(state, ensure_ascii=False), commands=commands, notes=labels)
    return text, table


def token(item):
    return f"{item['id']}@{item['revision']}"


def selected(body, ref):
    uid, _ = ref.split("@")
    records = request(body, "list", id=uid)["items"]
    if len(records) != 1 or token(records[0]) != ref:
        raise ValueError("Versió caducada. Torna a obrir la llista.")
    return records[0]


def display(x):
    return "—" if x is None else format(Decimal(x), ".2f")


def report(items, status, goal=None, comparison=False):
    if not items and not comparison:
        message = "Sense simulacions en aquesta vista. Demana les simulacions arxivades o obre un objectiu."
    else:
        message = "Comparació de resultats desats" if comparison else "Simulacions desades"
    columns = [
        "Nom",
        "Objectiu",
        "Divisa",
        "Fita",
        "Termini",
        "Inicial",
        "Mensual",
        "Retorn %",
        "Inflació %",
        "Base",
        "Referència",
        "Càlcul",
        "Capital",
        "Dèficit",
        "Excedent",
        "Cobertura %",
        "Assoliment",
        "Mensual necessari",
        "Modificat",
        "Estat",
    ]
    rows = []
    for item in items:
        cfg = item["config"]
        v, r = cfg["inputs"], cfg["result"]
        rows.append(
            [
                item["name"],
                cfg["goal"]["name"],
                v["currency"],
                v["target"],
                v["deadline"],
                v["opening"],
                v["monthly"],
                v["rate"],
                v["inflation"] or "—",
                v["basis"],
                v.get("reference") or v["start"],
                v["start"],
                display(r["capital"]),
                display(r["shortfall"]),
                display(r["surplus"]),
                display(Decimal(r["coverage"]) * 100),
                r["first"] or "—",
                display(r["required"]),
                item["updated_at"][:10],
                item["status"],
            ]
        )
    table = dict(title=message, summary=message + ". " + NOTICE, format="table", columns=columns, rows=rows)
    commands = [
        command("active", "Actives"),
        command("archived", "Arxivades"),
        command("new", "Nova simulació"),
    ]
    if items:
        if status == "active":
            commands += [
                command("archive", "Arxiva", count=1),
                command("compare", "Compara", count=2, maximum=4),
            ]
        else:
            commands.append(command("restore", "Restaura", count=1))
    sheet = dict(
        mode="open",
        period="select",
        currency="—",
        scope="saved",
        skill=LIST,
        keys=[token(i) for i in items],
        label="Obre",
        commands=commands,
        binding=json.dumps(dict(request=str(uuid4()), filter=goal)),
        notes=[NOTICE],
    )
    if comparison:
        configs = [Configuration.model_validate(i["config"]) for i in items]
        if (
            len(
                {
                    (
                        c.goal.financial_goal_id,
                        c.goal.goal_type,
                        c.inputs.currency,
                        c.inputs.basis,
                        c.inputs.deadline,
                        Decimal(c.inputs.target),
                        c.inputs.reference or (c.inputs.start if c.inputs.inflation else ""),
                    )
                    for c in configs
                }
            )
            != 1
        ):
            raise ValueError("Cal el mateix objectiu, divisa, fita, termini i base de preus.")
        results = [c.reproduce() for c in configs]
        common = set.intersection(*[{p.day for p in r.points} for r in results])
        labels = sorted(common)
        if len(labels) > 1:
            sheet["chart"] = dict(
                labels=list(map(str, labels)),
                markers=[configs[0].inputs.deadline],
                series=[
                    dict(label=item["name"], values=[display(p.capital) for p in r.points if p.day in common])
                    for r, item in zip(results, items)
                ],
            )
            sheet["notes"].append("Gràfic de capital només per a les dates comunes.")
    return table["summary"], gp.attach(table, sheet, "financial.projection_configurations", "saved", NOTICE)


def manager(body, status="active", goal=None, text=""):
    items = request(body, "list", status=status, goal=goal)["items"]
    if text:
        matches = [i for i in items if re.search(r"(?<!\w)" + re.escape(i["name"]) + r"(?!\w)", text, re.I)]
        if len(matches) == 1 and re.search(r"\b(obre|open|abre)\b", text, re.I):
            return reopen(matches[0])
    return report(items, status, goal)


def saved_state(item):
    c = item["config"]
    r = c["result"]
    return dict(
        status=item["status"],
        id=item["id"],
        revision=item["revision"],
        name=item["name"],
        provenance=c["provenance"],
        saved_label=f"Desada · {item['status']} · {c['inputs']['start']} · "
        f"{display(r['capital'])} {c['inputs']['currency']} · {c['policy']} · {c['engine']} · "
        f"Fita ajustada {display(r['adjusted'])} · Dèficit {display(r['shortfall'])} · "
        f"Excedent {display(r['surplus'])} · Assoliment {r['first'] or '—'}",
    )


def reopen(item, refresh=None):
    cfg = item["config"]
    goal = cfg["goal"]
    try:
        current = gp.lookup(goal["financial_goal_id"])
    except DataSelectionTableMissing:
        current = []
    actual = snapshot(current[0]) if len(current) == 1 else None
    changed = [
        f"{k}: {goal.get(k) or '—'} → {actual.get(k) or '—'}"
        for k in goal
        if actual and actual.get(k) != goal.get(k) and k not in ("scope_id", "financial_goal_id")
    ]
    if actual and actual.get("scope_id") != goal.get("scope_id"):
        changed.append("Ha canviat l’actiu de referència.")
    if not actual:
        changed.append("Objectiu actual no disponible.")
    state = saved_state(item)
    if changed:
        state["changes"] = changed.copy()
    state["blocked"] = bool(changed or item["status"] != "active")
    values = dict(cfg["inputs"])
    result = None
    if refresh:
        if (
            not actual
            or actual["status"] != "active"
            or item["status"] != "active"
            or not gp.eligible(actual)
            or any(goal[k] != actual[k] for k in ("goal_type", "target_currency", "scope_type", "scope_id"))
        ):
            raise ValueError("Cal una nova simulació amb un objectiu actiu compatible.")
        if values["inflation"] and not values.get("reference"):
            values["reference"] = values["start"]
        values.update(start=refresh, confirmed="")
        if goal["target_value"] != actual["target_value"]:
            values["target"] = actual["target_value"]
        if goal["target_date"] != actual["target_date"]:
            values["deadline"] = actual["target_date"] or ""
        goal = actual
        state["blocked"] = False
        state.pop("changes", None)
        changed.append(
            "Data i fita actualitzades explícitament. Capital i aportacions anteriors pendents de confirmar."
        )
    else:
        try:
            result = Configuration.model_validate(cfg).reproduce()
        except ValueError:
            changed.append(
                "No es pot reproduir aquesta versió. Només resum històric. Recalcular usa el motor vigent."
            )
    controls = [
        dict(f, value=values.get(f["key"], "")) for f in gp.fields(goal, date.fromisoformat(values["start"]))
    ]
    return workspace(goal, controls, state, result, saved=None if refresh else cfg, notes=changed)


def dispatch(text, body, today):
    period = body["period"]
    if period == "start" and body["skill"] == LIST:
        return manager(body, "archived" if re.search("arxivad|archiv", text, re.I) else "active", text=text)
    if period == "select" and body["skill"] == LIST:
        return reopen(selected(body, body["key"]))
    if period != "action":
        raise ValueError("Utilitza una acció de l’espai de simulacions.")
    op = body["operation"]
    write = op in MUTATIONS
    if body["skill"] != (WRITE if write else LIST) or body["confirmed"] != write:
        raise ValueError("Acció no autoritzada.")
    state = json.loads(body["binding"])
    if op in ("active", "archived"):
        return manager(body, op, state.get("filter"))
    if op == "new":
        goals = gp.lookup()
        if not goals:
            return "No hi ha objectius.", None
        return gp.CHOICE, gp.choices(
            dict(
                title="Objectius",
                format="table",
                columns=["Nom", "Fita"],
                rows=[[g["name"], g["target_value"]] for g in goals],
            ),
            goals,
        )
    if op == "list":
        return manager(body, goal=state["goal"]["financial_goal_id"])
    if op in ("history", "budget", "valuation", "use_reference"):
        goal, values = state["goal"], state["values"]
        notes = []
        config = state.get("config")
        if op == "use_reference":
            evidence = state.pop("suggestion")
            key = "opening" if evidence["source"] == "financial_valuation" else "monthly"
            amount = body["values"]["amount"]
            if Decimal(amount) < 0:
                raise ValueError("Cal un import no negatiu.")
            values.update({key: amount, "confirmed": ""})
            state.setdefault("provenance", {})[key] = dict(
                evidence,
                amount=amount,
                overridden=Decimal(amount) != Decimal(evidence["original"]),
                confirmed_at="",
            )
            config = None
            notes.append("Referència aplicada. Confirma i recalcula per validar-la.")
        else:
            response = call_financial_data_tool(
                "simulation_references",
                {
                    "envelope": signed(
                        body["owner"],
                        op,
                        goal=goal,
                        currency=values["currency"],
                        period=body["values"].get("period"),
                    )
                },
            )
            state["suggestion"] = response["evidence"]
            notes = response["notes"]
        fields = [dict(f, value=values[f["key"]]) for f in gp.fields(goal, today)]
        result = Configuration.model_validate(config).reproduce() if config else None
        return workspace(
            goal, fields, state, result, saved=config if state.get("original") else None, notes=notes
        )
    if op == "compare":
        if not 2 <= len(body["selected"]) <= 4:
            raise ValueError("Selecciona de dues a quatre alternatives.")
        records = request(body, "list", status="active", goal=state.get("filter"))["items"]
        by_token = {token(item): item for item in records}
        if not set(body["selected"]) <= by_token.keys():
            raise ValueError("Versions caducades. Torna a obrir la llista.")
        return report([by_token[k] for k in body["selected"]], "active", state.get("filter"), True)
    if op == "refresh":
        return reopen(selected(body, token(state)), body["values"]["date"])
    if not write:
        raise ValueError("Acció desconeguda.")
    args = dict(request=state["request"], execution=body["execution"])
    if op in ("archive", "restore"):
        item = selected(body, body["selected"][0])
        request(
            body,
            op,
            id=item["id"],
            revision=item["revision"],
            goal=item["config"]["goal"]["financial_goal_id"],
            **args,
        )
        return manager(body, "active" if op == "archive" else "archived", state.get("filter"))
    config = state["config"]
    if state.get("blocked"):
        raise ValueError("Cal actualitzar l’objectiu.")
    Configuration.model_validate(config).reproduce()
    item = request(
        body,
        op,
        id=state.get("id"),
        revision=state.get("revision"),
        goal=config["goal"]["financial_goal_id"],
        name=body["values"]["name"],
        config=config,
        **args,
    )
    return reopen(item)
