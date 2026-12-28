"""Completed-close monitoring views. Bind only opaque references and revisions."""

import json
from datetime import timedelta
from uuid import uuid4
import goal_projection as gp
from planning_workspace import field, call_financial_data_tool
from simulation_contract import signed
from coordinated import require
from observations import KINDS

READ = "monitor_financial_plan"
WRITE = "confirm_financial_observation"
ACTIVITY = "financial.long_term_monitoring"
NOTICE = "Seguiment mensual. — indica informació no disponible. El residu no demostra rendiment."
WRITES = {"manual", "portion", "allocate", "classify", "pair", "clear", "coverage", "save_report"}
MODES = {"effective": "Vigent al tancament", "original": "Original", "current": "Activa avui"}


def request(b, op, **kw):
    if op in WRITES:
        kw.update(confirmed=True, execution=b["execution"])
    return call_financial_data_tool(
        "commit_monitoring" if op in WRITES else "monitoring_records",
        {"envelope": signed(b["owner"], op, **kw)},
    )


def cmd(code, label, *fields, count=0):
    write = code in WRITES
    return dict(
        code=code,
        label=label,
        fields=list(fields),
        skill=WRITE if write else READ,
        mode="save" if write else "open",
        minimum=count,
        maximum=count,
    )


def show(s, title, cols, rows, commands, notes=(), keys=None, chart=None):
    s["request"] = str(uuid4())
    sheet = dict(
        mode="open",
        period="select",
        currency=s.get("currency", "—"),
        scope="monitoring",
        skill=READ,
        keys=keys or [str(i) for i in range(len(rows))],
        label="Obre" if s["page"] == "history" else "Resum",
        commands=commands,
        notes=[NOTICE, *notes[:30]],
        binding=json.dumps(s),
        chart=chart,
    )
    table = dict(
        title=title,
        format="table",
        columns=cols,
        rows=[[str(v) if v is not None and v != "" else "—" for v in r] for r in rows],
        summary=title + ". " + NOTICE,
    )
    gp.attach(table, sheet, "financial.plan_monitoring", "monitoring", NOTICE)
    table[gp.PANEL]["activity"] = ACTIVITY
    return table["summary"], table


def navigation(day, mode="effective"):
    return [
        cmd(
            "date",
            "Consulta",
            field("day", "Tancament", day, "date"),
            field("mode", "Base", mode, options=MODES),
        ),
        cmd("history", "Informes"),
    ]


def history(b, offset=0):
    result = request(b, "monitor_history", offset=offset)
    items = result["items"]
    commands = [cmd("start", "Seguiment")]
    if offset:
        commands.append(cmd("prev", "Més recents"))
    if result["more"]:
        commands.append(cmd("next", "Més antics"))
    return show(
        dict(page="history", offset=offset),
        "Informes desats",
        ["Data", "Versió", "Operació", "Base", "Registre"],
        [(i["day"], i["revision"], i["operation"], i["baseline"], i["stamp"]) for i in items],
        commands,
        keys=[i["id"] for i in items],
    )


def render(r, page="overview"):
    report = r["report"]
    actual = report["state"]
    resources = actual["resources"]
    overview = report["overview"]
    future = report["future"]
    historical = r.get("historical", False)
    s = dict(
        page=page,
        offset=r["offset"],
        day=r["day"],
        mode=r["mode"],
        token=r["token"],
        revision=r["revision"],
        currency=report["currency"],
        saved=r.get("id") if historical else None,
    )
    commands = navigation(s["day"], s["mode"])
    if not historical:
        commands += [cmd("refresh", "Actualitza"), cmd("save_report", "Desa informe")]
    commands.extend(
        [
            cmd("overview", "Recursos"),
            cmd("movements", "Moviments"),
            cmd("goals", "Objectius"),
            cmd("forecast", "Previsió"),
            cmd("analysis", "Desviacions"),
            cmd("events", "Esdeveniments"),
        ]
    )
    if page!="movements":
        commands.append(cmd("months","Tancaments"))
    notes = [
        f"{r['name']} · {MODES[r['mode']]} · {r['baseline']} · {r['status']}",
        f"{r['day']} · v{r['revision']} · {report['currency']} · Importacions {r['import_cutoff'] or '—'}",
        f"Comparables {overview['count']}/{overview['total']} · Previst total {overview['expected']} · Observat total {overview['actual'] or '—'}",
    ]
    if overview["difference"] is not None:
        notes.append(
            ("Subconjunt" if overview["actual"] is None else "Pla")
            + f" · {overview['subset_actual']} − {overview['subset_expected']} = {overview['difference']} · {overview['percent'] or '—'} %"
        )
    if actual["complete"]:
        notes.append("Fluxos confirmats · Traspàs net "+str(actual["internal"]))
    prior=next((x["day"] for x in reversed(report["history"]) if x["actual"] is not None and x["day"]!=r["start"]),None)
    if overview["actual"] is None and prior:
        notes.append("Darrer tancament comparable disponible · "+prior)
    if r["reset"]:
        notes.append("Fonts modificades. Cal revisar les assignacions. Es conserva l’informe anterior.")
    if any(x["quality"] == "manual_unverified" for x in resources.values()):
        notes.append("Inclou observacions manuals no verificades.")
    notes.extend(future["warnings"][:5])
    if not actual["complete"]:
        notes.append(
            f"Cobertura de fluxos no confirmada · {r['unresolved']} moviments pendents. No es pressuposen aportacions zero."
        )
    if historical:
        notes.append("Informe immutable · " + r["generated"])
    keys = None
    chart = None
    if page == "overview":
        title = "Seguiment del pla"
        cols = [
            "Recurs",
            "Estat",
            "Data real",
            "Valor",
            "Comparable",
            "Previst",
            "Diferència",
            "Sense atribuir",
            "Qualitat",
            "Origen",
            "Evidència",
        ]
        rows = [
            (
                x["name"],
                x["status"],
                x["date"],
                x["value"],
                x["available"],
                x["expected"],
                x["difference"],
                x["unassigned"],
                x["quality"],
                x["source"],
                str(x["reference"] or "")[:360],
            )
            for x in resources.values()
        ]
        labels = {str(i): x["name"] for i, x in enumerate(resources.values())}
        s["resources"] = list(resources)
        s["pools"] = list(r["pools"])
        notes.extend(
            k + " · " + resources[v]["name"] + " · " + str(actual["pools"].get(k, "—"))
            for k, v in r["pools"].items()
        )
        if not historical:
            for op, label in [("manual", "Saldo manual"), ("portion", "Capital del pla")]:
                commands.append(
                    cmd(
                        op, label, field("resource", "Recurs", "0", options=labels), field("amount", "Import")
                    )
                )
            commands.append(
                cmd(
                    "allocate",
                    "Atribueix",
                    field("pool", "Fons", "0", options={str(i): k for i, k in enumerate(r["pools"])}),
                    field("amount", "Import"),
                )
            )
    elif page == "movements":
        title = "Moviments observats"
        flows = actual["flows"]
        keys = list(flows)
        cols = [
            "Registre",
            "Data",
            "Recurs",
            "Import",
            "Estat",
            "Pendent",
            "Parella",
            "Candidats",
            "Categoria",
            "Assignació",
        ]
        rows = [
            (
                k,
                f["day"],
                resources[f["resource"]]["name"],
                f["amount"],
                f["status"],
                f["remaining"],
                f["pair"],
                ", ".join(f["candidates"]),
                f["category"],
                str(f["parts"]),
            )
            for k, f in flows.items()
        ]
        if r["offset"]:
            commands.append(cmd("prev", "Anteriors"))
        if r["offset"] + 20 < r["count"]:
            commands.append(cmd("next", "Següents"))
        if not historical:
            if keys:
                commands.extend(
                    [
                        cmd("pair", "Confirma traspàs", count=2),
                        cmd("clear", "Desvincula", count=1),
                        cmd(
                            "classify",
                            "Classifica",
                            field(
                                "kind",
                                "Tipus",
                                "payment",
                                options=dict(
                                    zip(
                                        KINDS,
                                        [
                                            "Aportació",
                                            "Entrada",
                                            "Retirada",
                                            "Despesa",
                                            "Comissió",
                                            "Impost",
                                            "Devolució",
                                            "Operació interna",
                                            "Reversió",
                                        ],
                                    )
                                ),
                            ),
                            field("amount", "Import"),
                            field("event", "Vincle", kind="text", optional=True),
                            count=1,
                        ),
                    ]
                )
                notes.append("Vincle opcional · " + ", ".join(r["events"]))
            commands.append(
                cmd(
                    "coverage",
                    "Confirma cobertura",
                    field(
                        "accept",
                        "Extractes",
                        options={"yes": "He comprovat tots els extractes i fluxos del pla des de l’inici"},
                    ),
                )
            )
    elif page == "goals":
        title = "Objectius observats"
        cols = [
            "Objectiu",
            "Tipus",
            "Fita",
            "Termini",
            "Previst",
            "Atribuït",
            "Diferència",
            "Reserva incomplerta",
            "Previsió",
            "Dèficit",
            "Primer assoliment futur",
            "Incompliments futurs",
        ]
        rows = [
            tuple(
                g[k]
                for k in "name behavior target deadline expected actual difference breach forecast shortfall first breaches".split()
            )
            for g in report["goals"]
        ]
    elif page=="months":
        title="Tancaments amb evidència"
        cols=["Data","Base","Observat","Aportació prevista","Aportació confirmada","Desviació acumulada"]
        history=report["history"]
        rows=[tuple(x[k] for k in ("day","expected","actual","planned","confirmed","cumulative")) for x in history[-100:]]
        notes.append("Últims 100 registres. Les dates sense observació es deixen en blanc.")
        if actual["complete"] and len(history)>1:
            chart=dict(labels=[x["day"] for x in history[1:]],markers=[],series=[dict(label=name,values=[str(x[key]) for x in history[1:]]) for key,name in (("confirmed","Aportat"),("planned","Previst"),("cumulative","Diferència acumulada"))])
    elif page == "analysis":
        notes.append("Moviment de saldo sense explicar · "+str(report["movement_residual"] if report["movement_residual"] is not None else "—"))
        title = "Desviacions de capital"
        cols = ["Període", "Flux", "Previst", "Confirmat", "Diferència", "Impacte en capital"]
        rows = [
            (
                span,
                k,
                v["planned"],
                v["confirmed"],
                v["difference"],
                report["impacts"].get(k) if span == "all" else None,
            )
            for span, items in report["flows"].items()
            for k, v in items.items()
        ]
        rows.append(("all", "Residu sense explicar", None, None, None, report["impacts"].get("residual")))
        notes.append(
            "Impacte acumulat respecte al capital executat previst. Despesa positiva redueix el capital."
        )
    elif page == "events":
        title = "Execució dels esdeveniments"
        cols = ["Moviment", "Data prevista", "Tipus", "Previst", "Confirmat", "Estat"]
        rows = [
            (e["key"], e["date"], e["kind"], e["planned"], e["confirmed"], e["status"])
            for e in future["events"]
        ]
    else:
        title = "Previsió actualitzada"
        cols = ["Data", "Base", "Previsió", "Diferència"]
        series = report["series"]
        rows = [(x["day"], x["baseline"], x["forecast"], x["difference"]) for x in series[:100]]
        if series:
            chart = dict(
                labels=[x["day"] for x in series],
                markers=[s["day"]],
                series=[
                    dict(label=name, values=[x[k] for x in series])
                    for k, name in [("baseline", "Base"), ("forecast", "Previsió")]
                ],
            )
            notes.append(
                f"Tancament {series[-1]['day']} · {series[-1]['forecast']} · Diferència {series[-1]['difference']}. Taula dels primers 100 tancaments."
            )
    return show(s, title, cols, rows, commands, notes, keys, chart)


def run(text, envelope, today, skill):
    b = gp.authorized(envelope, skill)
    if b["period"] == "start" and skill == READ:
        return show(
            dict(page="start"),
            "Seguiment financer",
            ["Data"],
            [],
            navigation(str(today.replace(day=1) - timedelta(days=1))),
            ["Tria un final de mes complet dins del pla aprovat."],
        )
    s = json.loads(b["binding"])
    if b["period"] == "select" and skill == READ:
        if s["page"] == "history":
            return render(request(b, "monitor_open", id=b["key"]))
        op = "overview"
    else:
        op = b["operation"]
        write = op in WRITES
        require(
            b["period"] == "action" and skill == (WRITE if write else READ) and b["confirmed"] == write,
            "Acció no autoritzada.",
        )
    if op == "start":
        return show(
            dict(page="start"),
            "Seguiment financer",
            ["Data"],
            [],
            navigation(str(today.replace(day=1) - timedelta(days=1))),
        )
    if op == "history":
        return history(b)
    if op == "date":
        return render(request(b, "monitor", **b["values"]))
    step = 1 if op == "next" else -1
    if s["page"] == "history":
        return history(b, s["offset"] + step * 25)
    ref = dict(day=s["day"], mode=s["mode"])
    if op in WRITES:
        require(not s["saved"], "Informe històric.")
        v = b["values"].copy()
        if op in ("manual", "portion"):
            v["resource"] = s["resources"][int(v["resource"])]
        if op == "allocate":
            v["pool"] = s["pools"][int(v["pool"])]
        if op in ("pair", "classify", "clear"):
            v["id"] = b["selected"][0]
        if op == "pair":
            v["other"] = b["selected"][1]
        r = request(b, op, **ref, revision=s["revision"], token=s["token"], request=s["request"], values=v)
        return render(r, s["page"])
    offset = s["offset"] + 20 * step if op in ("next", "prev") else 0
    if s["saved"]:
        r = request(b, "monitor_open", id=s["saved"], offset=offset)
    else:
        r = request(b, "monitor", **ref, token=None if op == "refresh" else s["token"], offset=offset)
    return render(r, "movements" if op in ("next", "prev") else "overview" if op == "refresh" else op)
