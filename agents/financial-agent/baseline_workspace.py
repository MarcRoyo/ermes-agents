"""Signed review, approval and read-only expectation views."""

import json
from uuid import uuid4
import approval
import goal_projection as gp
import plan_workspace as plans
from planning_workspace import field, call_financial_data_tool
from simulation_contract import signed
from coordinated import require

READ = "financial_baselines"
WRITE = plans.WRITE
MUTATIONS = {"approve", "replace", "terminate"}
NOTICE = (
    "Expectatives del pla. No són resultats reals ni una previsió actualitzada. No s’executen transaccions."
)


def request(b, op, **args):
    write = op in MUTATIONS
    if write:
        args.update(confirmed=True, execution=b["execution"])
    return call_financial_data_tool(
        "commit_baseline" if write else "baseline_records",
        {"envelope": signed(b["owner"], op if write else "baseline_" + op, **args)},
    )


def cmd(code, label, *fields, count=0):
    write = code in MUTATIONS
    return dict(
        code=code,
        label=label,
        fields=list(fields),
        skill=WRITE if write else READ,
        mode="save" if write else "open",
        minimum=count,
        maximum=count,
    )


def navigation():
    return [cmd("home", "Base activa"), cmd("history", "Bases aprovades"), plans.cmd("plans", "Plans")]


def show(state, title, columns, rows, commands, notes=(), series=(), keys=None):
    state.update(baseline=True, request=str(uuid4()))
    chart = None
    if series:
        chart = dict(
            labels=[p[0] for p in series[0][1]],
            markers=[],
            series=[dict(label=k, values=[p[1] for p in points]) for k, points in series],
        )
    sheet = dict(
        mode="open",
        period="select",
        currency=state.get("currency", "—"),
        scope="plans",
        skill=READ,
        keys=keys or [str(i) for i in range(len(rows))],
        label="Obre" if keys else "Historial",
        commands=commands,
        notes=[NOTICE, *notes],
        binding=json.dumps(state),
        chart=chart,
    )
    table = dict(
        title=title,
        format="table",
        columns=columns,
        rows=[[str(v) if v is not None and v != "" else "—" for v in r] for r in rows],
        summary=title + ". " + NOTICE,
    )
    return table["summary"], gp.attach(table, sheet, "financial.approved_baseline", "plans", NOTICE)


def history(b, offset=0):
    result = request(b, "list", offset=offset)
    items = result["items"]
    commands = navigation()
    if len(items) > 1:
        commands.append(cmd("compare", "Compara bases", count=2))
    if result.get("original") and result["active"] and result["original"] != result["active"]:
        commands.append(cmd("original", "Inicial i activa"))
    if offset:
        commands.append(cmd("previous", "Més recents"))
    if result["more"]:
        commands.append(cmd("next", "Més antigues"))
    rows = [
        (
            m["name"],
            m["plan"],
            m["status"],
            m["stamp"],
            m["until"],
            m["id"],
            m["successor"],
            (m["termination"] or {}).get("reason"),
        )
        for m in items
    ]
    return show(
        dict(page="history", offset=offset, original=result.get("original"), active=result["active"]),
        "Historial aprovat",
        ["Nom", "Pla i revisió", "Estat", "Inici", "Fi", "Base", "Successora", "Motiu"],
        rows,
        commands,
        keys=[m["id"] for m in items],
    )


def facts(data):
    p = data["plan"]
    a = data["summary"]
    rows = [
        ("Pla", data["name"], a["start"], a["end"], p["context"]["currency"]),
        ("Context", p["context_id"], p["revision"], a["capacity"], "Capacitat inicial"),
        ("Capital", "Inicial → final", a["opening"], a["closing"], a["policy"] + " · " + a["engine"]),
    ]
    cap = p["context"].get("capacity")
    if cap:
        rows.append(("Capacitat", cap["start"], cap["end"], cap["surplus"], "Marge " + cap["margin"]))
        for c in cap["commitments"]:
            rows.append(("Compromís", c.get("name"), c["amount"], c["inclusion"], ""))
        if cap["reference"]:
            rows.append(
                (
                    "Font",
                    cap["reference"]["source"],
                    cap["reference"]["period"],
                    cap["reference"]["original"],
                    cap["reference"]["warnings"],
                )
            )
    for l in p["context"]["limits"]:
        r = l["resource"]
        rows.append(
            (
                "Recurs",
                r["name"],
                r["effective"],
                l["amount"],
                f"{l['ownership']}% · Protegit {l['protected']} · {r['quality']} · {r['provenance']}",
            )
        )
    for pool in p["pools"]:
        rows.append(
            (
                "Fons",
                pool["key"],
                pool["resource"],
                pool["opening"],
                pool["rate"] + "% · " + a["goals"].get(pool["goal"], {}).get("name", "Lliure"),
            )
        )
    for f in p["flows"]:
        rows.append(
            (
                f["kind"],
                f["key"],
                f["day"] + " " + f["end"],
                f["amount"],
                f["source"] + " → " + f["destination"] + " · " + f["inflation"] + " " + f["reference"],
            )
        )
    for t in p["targets"]:
        o = a["goals"][t["goal"]["financial_goal_id"]]
        rows.append(
            (
                t["behavior"],
                o["name"],
                o["deadline"],
                o["capital"],
                f"Fita {o['target']} → {o['adjusted']} · Inflació {t['inflation'] or '—'} {t['reference']} · Dèficit {o['shortfall']} · Incompliments {o['breaches']} · Primer {o['first'] or '—'}",
            )
        )
    for e in data["events"]:
        rows.append(
            (
                "Moviment",
                e["key"],
                e["day"],
                e["executed"],
                f"Previst {e['requested']} · Pendent {e['unfunded']}",
            )
        )
    for k, message in data["warnings"].items():
        rows.append(("Avís", k, "", "", message))
    return rows


def comparison(left, right):
    a, b = left["summary"], right["summary"]
    notes = ["Canvi d’estratègia entre expectatives. No mesura el rendiment real."]
    for name, key in [
        ("Objectius", "targets"),
        ("Assignacions i rendiments", "pools"),
        ("Moviments i aportacions", "flows"),
        ("Context i capacitat", "context"),
    ]:
        if left["plan"][key] != right["plan"][key]:
            notes.append(name + " · diferències entre A i B")
    notes.append(f"Capital inicial {a['opening']} → {b['opening']} · Final {a['closing']} → {b['closing']}")

    def definitions(x):
        return {
            t["goal"]["financial_goal_id"]: (t["goal"], t["amount"], t["deadline"], t["behavior"])
            for t in x["plan"]["targets"]
        }

    series = []
    if (
        left["plan"]["context"]["currency"] != right["plan"]["context"]["currency"]
        or (a["start"], a["end"]) != (b["start"], b["end"])
        or definitions(left) != definitions(right)
    ):
        notes.append("Divisa, horitzó, dates o objectius diferents. No es superposen les trajectòries.")
    else:
        series = [("A · " + left["name"], left["chart"]), ("B · " + right["name"], right["chart"])]
    return notes, series


COLS = ["Tipus", "Element", "Data / origen", "Import", "Detall"]


def review(b, token):
    r = request(b, "review", plan=token)
    data = r["data"]
    s = dict(
        page="review",
        sequence=r["sequence"],
        active=r["active"],
        plan=token,
        content=r["content"],
        warnings=sorted(data["warnings"]),
        currency=data["plan"]["context"]["currency"],
    )
    notes = [
        f"{token} · {data['name']} · Càlcul {data['calculated']} · Tall {data['cutoff']} · Efecte {data['effective']}",
        "Contingut " + r["content"],
        *data["blocks"][:12],
        "Revisa totes les files i pàgines abans de confirmar.",
    ]
    commands = navigation()
    series = [(data["name"], data["chart"])]
    rows = facts(data) + [("Bloqueig", msg, "", "", "") for msg in data["blocks"]]
    if r["active"]:
        extra, series = comparison(r["prior"], data)
        notes.extend(["Substitució de " + r["active"] + " · " + r["previous"]["plan"], *extra])
        rows = [("B · " + str(x[0]), *x[1:]) for x in rows] + [
            ("A · " + str(x[0]), *x[1:]) for x in facts(r["prior"])
        ]
    if not data["blocks"]:
        notes.extend(["Avisos · " + ", ".join(s["warnings"]), approval.CONSENT])
        action, label = ("replace", "Substitueix") if r["active"] else ("approve", "Aprova")
        commands.insert(
            0,
            cmd(
                action,
                label,
                field("accept", "Consentiment", options={"yes": "Accepto les condicions i els avisos"}),
            ),
        )
    return show(
        s,
        "Aprovació bloquejada" if data["blocks"] else "Revisió per aprovar",
        COLS,
        rows,
        commands,
        notes,
        series,
    )


def opened(b, uid=None, op="open"):
    r = request(b, op, id=uid) if uid else request(b, "active")
    if "meta" not in r:
        return show(
            dict(page="empty"),
            "Sense base activa",
            ["Estat"],
            [],
            navigation(),
            [
                "Base finalitzada." if r["sequence"] else "Encara no hi ha cap aprovació.",
                "Obre Plans i tria Revisa aprovació per seleccionar una revisió desada.",
            ],
        )
    m, data = r["meta"], r["data"]
    s = dict(
        page="open",
        id=m["id"],
        active=r["active"],
        sequence=r["sequence"],
        content=m["content"],
        currency=data["plan"]["context"]["currency"],
    )
    notes = [
        m["plan"] + " · " + m["status"] + " · " + m["id"],
        f"Aprovació {m['stamp']} · Efecte {m['effective']} · Fi {m['until'] or '—'}",
        "Contingut " + m["content"],
    ]
    commands = navigation() + [
        cmd("periods", "Trajectòria"),
        cmd("changes", "Canvis de fonts"),
        cmd("evidence", "Evidència"),
    ]
    if r.get("latest"):
        notes.append(f"Revisió aprovada {m['plan'].split('@')[-1]} · Darrer esborrany v{r['latest']}")
    if data["compatible"]:
        commands.append(cmd("verify", "Verifica el càlcul"))
    else:
        notes.append("Motor històric no disponible per recalcular.")
    if "matches" in r:
        notes.append("Reproducció exacta." if r["matches"] else "Resultats diferents. Base conservada.")
    if "changes" in r:
        notes.extend(r["changes"] or ["Fonts sense canvis."])
    if m["status"] == "active":
        commands.append(cmd("terminate", "Finalitza", field("reason", "Motiu", "", "text", optional=True)))
    return show(
        s,
        data["name"] + " · " + m["status"],
        COLS,
        facts(data),
        commands,
        notes,
        [(data["name"], data["chart"])],
    )


def periods(b, s, offset, pool=""):
    result = request(b, "periods", id=s["id"], offset=offset)
    periods = result["periods"]
    s.update(page="periods", offset=offset, pool=pool)
    choices = {"total": "Total", **{str(i): k for i, k in enumerate(periods[0]["details"])}}
    commands = [
        cmd("open", "Torna"),
        cmd("pool", "Fons", field("pool", "Selecció", "total", options=choices)),
    ]
    if offset:
        commands.append(cmd("previous", "Anterior període"))
    if result["more"]:
        commands.append(cmd("next", "Següent període"))
    rows = []
    for r in periods:
        detail = r["details"][pool] if pool else r
        rows.append(
            [
                r["day"],
                *[
                    detail[k]
                    for k in (
                        "opening",
                        "growth",
                        "contributions",
                        "additions",
                        "transfers",
                        "requested",
                        "withdrawals",
                        "closing",
                    )
                ],
                r["capacity"],
                r["unallocated"],
                r["deficit"],
            ]
        )
    s["options"] = choices
    return show(
        s,
        pool or "Trajectòria",
        [
            "Data",
            "Inicial",
            "Rendiment",
            "Aportacions",
            "Entrades",
            "Traspassos",
            "Previst",
            "Retirat",
            "Final",
            "Capacitat total",
            "Lliure",
            "Dèficit",
        ],
        rows,
        commands,
    )


def run(text, envelope, today, skill):
    b = gp.authorized(envelope, skill)
    if b["period"] == "start" and skill == READ:
        return opened(b)
    return dispatch(b, json.loads(b["binding"]), skill)


def dispatch(b, s, skill):
    if b["period"] == "select" and skill == READ:
        return opened(b, b["key"]) if s["page"] == "history" else history(b)
    op = b["operation"]
    write = op in MUTATIONS
    require(
        b["period"] == "action" and skill == (WRITE if write else READ) and b["confirmed"] == write,
        "Acció no autoritzada.",
    )
    v = b["values"]
    if write:
        args = {k: s[k] for k in ("sequence", "active", "content", "request")}
        if op == "terminate":
            require(s["page"] == "open" and s["id"] == s["active"], "Base caducada.")
            args.update(reason=v["reason"])
        else:
            require(s["page"] == "review" and v["accept"] == "yes", "Cal consentiment.")
            args.update(plan=s["plan"], warnings=s["warnings"], consent=approval.VERSION)
        request(b, op, **args)
        return opened(b)
    if op == "home":
        return opened(b)
    if op == "history":
        return history(b)
    if op in ("compare", "original"):
        if op == "original":
            b["selected"] = [s["original"], s["active"]]
        a, z = [request(b, "open", id=k)["data"] for k in b["selected"]]
        notes, series = comparison(a, z)
        rows = [(name, *r) for name, data in [("A", a), ("B", z)] for r in facts(data)]
        return show(
            dict(page="compare"), "Estratègies aprovades", ["Base", *COLS], rows, navigation(), notes, series
        )
    if op in ("previous", "next"):
        direction = 1 if op == "next" else -1
        if s["page"] == "history":
            return history(b, s["offset"] + direction * 10)
        return periods(b, s, s["offset"] + direction * 12, s["pool"])
    if op == "periods":
        return periods(b, s, 0)
    if op == "pool":
        return periods(b, s, s["offset"], "" if v["pool"] == "total" else s["options"][v["pool"]])
    if op == "evidence":
        r = request(b, "open", id=s["id"])
        fields = {**r["meta"], **r["meta"]["evidence"]}
        del fields["evidence"]
        return show(s, "Evidència", ["Camp", "Valor"], list(fields.items()), [cmd("open", "Torna")])
    require(op in ("open", "verify", "changes"), "Acció no vàlida.")
    return opened(b, s["id"], op)
