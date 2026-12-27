"""Server-bound coordinated plan worksheets."""

import json
from uuid import uuid4
from decimal import Decimal
from pydantic import ValidationError
import goal_projection as gp
import planning_workspace as pw
import simulations as sim
from planning_workspace import field
from simulation_contract import signed
from coordinated import Plan, Target, Partition, Flow, project, require

READ = "list_financial_plans"
WRITE = "manage_financial_plans"
WRITES = {"plan_create", "plan_update", "plan_copy", "plan_archive", "plan_restore"}
NOTICE = "Esborrany exploratori. No executa moviments ni reserva capital. Imports nominals a final de mes."
BEHAVIOR = {"accumulate": "Acumulació", "reserve": "Reserva protegida", "spend": "Despesa"}
LABELS = dict(
    targets="Objectiu",
    pools="Fons",
    payment="Aportació",
    capacity="Capacitat",
    transfer="Transferència",
    addition="Entrada externa",
    withdrawal="Retirada",
)
GID = "financial_goal_id"


def request(body, op, **args):
    write = op in WRITES
    if write:
        args.update(confirmed=True, execution=body["execution"])
    return pw.call_financial_data_tool(
        "commit_plan" if write else "plan_records", {"envelope": signed(body["owner"], op, **args)}
    )


def cmd(code, label, *fields, minimum=0, maximum=0):
    write = code in WRITES
    return dict(
        code=code,
        label=label,
        fields=list(fields),
        skill=WRITE if write else READ,
        mode="save" if write else "open",
        minimum=minimum,
        maximum=maximum,
    )


def show(s, page, title, columns, rows, commands, notes=(), label="Obre", chart=None):
    s.update(page=page, request=str(uuid4()))
    binding = json.dumps(s, ensure_ascii=False, separators=(",", ":"))
    require(len(binding) <= 24576, "Pla massa gran per a l’editor.")
    sheet = dict(
        mode="open",
        period="select",
        currency=s.get("currency", "—"),
        scope="plans",
        skill=READ,
        keys=[r[0] for r in rows],
        label=label,
        commands=commands,
        notes=[NOTICE, *notes[:30], *(["Més avisos a les fonts."] if len(notes) > 30 else [])],
        binding=binding,
        chart=chart,
    )
    table = dict(
        title=title,
        format="table",
        columns=columns,
        rows=[[str(v) if v is not None and v != "" else "—" for v in r[1:]] for r in rows],
        summary=title + ". " + NOTICE,
    )
    kind = "financial.plan_management" if page in ("list", "history", "compare") else "financial.plan_editor"
    return table["summary"], gp.attach(table, sheet, kind, "plans", NOTICE)


def info(s):
    d = s.get("plan", {})
    return [
        field("name", "Nom", s.get("name", ""), "text"),
        field("description", "Descripció", s.get("description", ""), "text", optional=True),
        field("start", "Inici", d.get("start", ""), "date"),
        field("months", "Mesos", str(d.get("months", 60)), "integer"),
    ]


def manager(b, today, uid=None):
    items = request(b, "plan_history", id=uid)["items"] if uid else request(b, "plan_list")["items"]
    commands = (
        [cmd("plans", "Plans")] if uid else [cmd("new", "Nou pla", *info({"plan": {"start": str(today)}}))]
    )
    if not uid:
        commands.append(cmd("approved", "Base aprovada"))
    if items and not uid:
        commands.append(cmd("review", "Revisa aprovació", minimum=1, maximum=1))
        commands.append(cmd("history", "Historial", minimum=1, maximum=1))
        if len(items) > 1:
            commands.append(cmd("compare", "Compara", minimum=2, maximum=4))
    return show(
        {},
        "history" if uid else "list",
        "Historial" if uid else "Plans financers",
        [
            "Nom",
            "Versió",
            "Estat",
            "Descripció",
            "Divisa",
            "Inici",
            "Final",
            "Capital",
            "Incidències",
            "Objectius",
            "Inicial",
            "Capacitat",
            "Assignació / Fites / Qualitat",
            "Càlcul",
        ],
        [
            (
                sim.token(i),
                i["name"],
                i["revision"],
                i["status"],
                i["description"],
                i["currency"],
                i["summary"]["start"],
                i["summary"]["end"],
                i["summary"]["closing"],
                i["summary"]["issue_count"],
                len(i["summary"]["goals"]),
                i["summary"]["opening"],
                i["summary"]["capacity"],
                " / ".join(
                    "✓" if i["summary"]["dimensions"][k] else "⚠"
                    for k in ("allocation", "outcomes", "quality")
                ),
                i.get("calculated_at"),
            )
            for i in items
        ],
        commands,
    )


def choices(key, label, options, default=""):
    return field(key, label, default or next(iter(options)), options=options)


def editor_fields(d, kind, row):
    def f(key, label, typ="number", default="", optional=False):
        return field(key, label, row.get(key, default), typ, optional=optional)

    prices = [
        f("inflation", "Inflació anual (%)", "percent", optional=True),
        f("reference", "Data de preus", "date", optional=True),
    ]
    if kind == "targets":
        return [
            choices("behavior", "Comportament", BEHAVIOR, row["behavior"]),
            f("amount", "Fita"),
            f("deadline", "Termini", "date"),
            f("since", "Inici reserva", "date", optional=True),
            *prices,
        ]
    fields = [f("key", "Etiqueta", "text")]
    if kind == "pools":
        limits = d["context"]["limits"]
        require(limits, "Cal un context amb recursos.")
        resources = {str(i): l["resource"]["name"] + " · " + l["amount"] for i, l in enumerate(limits)}
        goals = {"free": "Lliure", **{str(i): t["goal"]["name"] for i, t in enumerate(d["targets"])}}
        return fields + [
            choices(
                "resource",
                "Recurs",
                resources,
                next(
                    (str(i) for i, l in enumerate(limits) if l["resource"]["key"] == row.get("resource")), ""
                ),
            ),
            choices(
                "goal",
                "Objectiu",
                goals,
                next((str(i) for i, t in enumerate(d["targets"]) if t["goal"][GID] == row.get("goal")), ""),
            ),
            f("opening", "Capital inicial"),
            f("rate", "Rendiment anual (%)", "percent", "0"),
        ]
    pools = {p["key"]: p["key"] for p in d["pools"]}
    for key, label, kinds in [
        ("source", "Origen", ("withdrawal", "transfer")),
        ("destination", "Destí", ("payment", "transfer", "addition")),
    ]:
        if kind in kinds:
            fields.append(choices(key, label, pools, row.get(key)))
    fields.extend(
        [
            f("amount", "Import"),
            f("day", "Data", "date", d["start"] if kind in ("payment", "capacity") else ""),
        ]
    )
    if kind in ("payment", "capacity"):
        fields.append(f("end", "Fi inclòs", "date", optional=True))
    if kind == "withdrawal":
        fields.extend(prices)
    if kind == "addition":
        fields.append(field("external", "Capital extern nou, sense duplicar", options={"yes": "Ho confirmo"}))
    return fields


def editor(s):
    d = s["plan"]
    rows = []
    goals = {t["goal"][GID]: t["goal"]["name"] for t in d["targets"]}
    limits = {l["resource"]["key"]: l["resource"]["name"] for l in d["context"]["limits"]}
    for i, t in enumerate(d["targets"]):
        rows.append(
            (
                f"targets:{i}",
                t["goal"]["name"],
                BEHAVIOR[t["behavior"]],
                t["amount"],
                t["deadline"],
                t["template"] and "Simulació",
                t["inflation"],
            )
        )
    for i, p in enumerate(d["pools"]):
        rows.append(
            (
                f"pools:{i}",
                p["key"],
                "Fons",
                p["opening"],
                limits.get(p["resource"], "Desvinculat"),
                goals.get(p["goal"], "Lliure"),
                p["rate"],
            )
        )
    for i, f in enumerate(d["flows"]):
        rows.append(
            (
                f"flows:{i}",
                f["key"],
                LABELS[f["kind"]],
                f["amount"],
                f["day"] + " " + f["end"],
                f["source"] + " → " + f["destination"],
                f["inflation"],
            )
        )
    commands = []
    if not s.get("historical") and s.get("status") != "archived":
        commands = [
            cmd("info", "Dades", *info(s)),
            cmd("goals", "Objectius", choices("behavior", "Comportament", BEHAVIOR)),
            cmd("templates", "Simulacions", choices("behavior", "Comportament", BEHAVIOR)),
        ]
        for kind in list(LABELS)[1:]:
            if (kind == "pools" and limits) or (kind != "pools" and d["pools"]):
                commands.append(cmd(kind, LABELS[kind], *editor_fields(d, kind, {})))
        commands.append(cmd("refresh", "Actualitza fonts"))
        if s.get("calculated") and not s.get("stale"):
            if s.get("id"):
                commands.extend(
                    [
                        cmd("plan_update", "Desa canvis"),
                        cmd("plan_copy", "Duplica", field("name", "Nom", "", "text")),
                    ]
                )
            else:
                commands.append(cmd("plan_create", "Desa pla"))
        if s.get("id"):
            commands.append(cmd("plan_archive", "Arxiva"))
    elif not s.get("historical"):
        commands.append(cmd("plan_restore", "Restaura"))
    commands.extend([cmd("calculate", "Recalcula"), cmd("plans", "Plans")])
    notes = [
        f"{s.get('description', '')} · {d['start']} · {d['months']} mesos · Context {s.get('context_name', d['context_id'])} v{d['revision']}",
        *s.get("warnings", []),
    ]
    if s.get("summary"):
        a = s["summary"]
        notes.append(
            f"Revisió desada · {a['engine']} · {a['policy']} · Capital final {a['closing']} · {a['issue_count']} incidències"
        )
    if s.get("dirty"):
        notes.append("Canvis sense desar. Només es pot aprovar una revisió desada des de Plans.")
    if not limits:
        notes.append("Cal un context amb límits.")
    return show(
        s,
        "editor",
        s["name"]
        + " · "
        + ("Historial" if s.get("historical") else "Esborrany")
        + " v"
        + str(s.get("revision", 0)),
        ["Nom", "Tipus", "Import", "Data / recurs", "Assignació", "%"],
        rows,
        commands,
        notes,
        "Edita" if not locked(s) else "Detall",
    )


def locked(s):
    return s.get("historical") or s.get("status") == "archived"


def back():
    return cmd("back", "Editor")


def chart(lines, markers=()):
    return dict(
        labels=[r["day"] for r in lines[0][1]],
        markers=list(markers)[:8],
        series=[dict(label=k, values=[str(get(r)) for r in data]) for k, data, get in lines],
    )


def report(s, view="goals", offset=0):
    result = project(Plan.model_validate(s["plan"]), s.get("id"), s.get("revision"))
    a = result["summary"]
    if s.get("historical"):
        require(json.loads(json.dumps(a, default=str)) == s["summary"], "Versió històrica incompatible.")
    s.update(calculated=a["fingerprint"], view=view, offset=offset)
    traj = result["trajectory"]
    pools = list(traj[0]["pools"])
    options = dict(
        goals="Objectius",
        coverage="Cobertura",
        trajectory="Capital",
        events="Moviments",
        issues="Conflictes",
        capacity="Capacitat",
    )
    for i in range(0, len(pools), 4):
        options[str(i)] = "Fons · " + ", ".join(pools[i : i + 4])[:130]
    commands = [back(), cmd("view", "Informe", choices("view", "Vista", options, view))]
    graph = chart([("Capital", traj, lambda r: r["closing"])], [e["day"] for e in result["events"]])
    notes = [
        f"{a['start']} → {a['end']} · {a['opening']} → {a['closing']} {s['currency']} · {a['issue_count']} incidències",
        " · ".join(k + (" ✓" if ok else " ⚠") for k, ok in a["dimensions"].items()),
        *s.get("warnings", []),
    ]
    if view in ("goals", "coverage"):
        data = list(a["goals"].values())
        cols = "name behavior deadline adjusted capital remaining shortfall first breaches first_breach lowest scheduled executed unfunded first_shortfall funded".split()
        if view == "coverage":
            cols = "name target adjusted capital surplus shortfall coverage first at_deadline".split()
            for item in data:
                if item["coverage"] is not None:
                    item["coverage"] = format(item["coverage"], ".2%")
        notes.extend(
            l["resource"]["name"] + " · Sense assignar " + str(a["free"][l["resource"]["key"]])
            for l in s["plan"]["context"]["limits"]
        )
    elif view == "issues":
        data = result["issues"]
        cols = "date type severity dimension key amount explanation".split()
        names = {k: v["name"] for k, v in a["goals"].items()}
        names.update({l["resource"]["key"]: l["resource"]["name"] for l in s["plan"]["context"]["limits"]})
        for r in data:
            r["key"] = names.get(r["key"], r["key"])
    elif view == "events":
        data = result["events"]
        cols = "key kind original day requested executed unfunded remaining".split()
    else:
        data = traj
        cols = "day opening growth contributions capacity additions transfers requested withdrawals closing".split()
        if view == "capacity":
            lines = traj[1:]
            graph = chart(
                [("Aportacions", lines, lambda r: r["contributions"])]
                + (
                    [("Capacitat", lines, lambda r: r["capacity"])]
                    if all(r["capacity"] is not None for r in lines)
                    else []
                )
            )
            cols = "day contributions capacity".split()
        elif view.isdigit():
            keys = pools[int(view) : int(view) + 4]
            graph = chart([(k, traj, lambda r, k=k: r["pools"][k]) for k in keys])
            data = [{"Data": r["day"], **r["pools"]} for r in traj]
            cols = ["Data", *keys]
    if offset:
        commands.append(cmd("prev", "Anterior"))
    if offset + 100 < len(data):
        commands.append(cmd("next", "Següent"))
    rows = [(str(i), *[r[k] for k in cols]) for i, r in enumerate(data[offset : offset + 100])]
    labels = dict(
        name="Objectiu",
        behavior="Tipus",
        deadline="Termini",
        adjusted="Fita nominal",
        target="Fita original",
        surplus="Excedent",
        coverage="Cobertura",
        at_deadline="Fita al termini",
        capital="Capital",
        remaining="Saldo",
        shortfall="Dèficit",
        first="Primer assoliment",
        breaches="Incompliments",
        first_breach="Primer incompliment",
        lowest="Mínim",
        scheduled="Despesa",
        executed="Executat",
        unfunded="Pendent",
        first_shortfall="Primer dèficit",
        funded="Cobert",
        date="Data",
        type="Tipus",
        severity="Gravetat",
        dimension="Àmbit",
        key="Referència",
        amount="Import",
        explanation="Detall",
        kind="Tipus",
        original="Data inicial",
        day="Data efectiva",
        requested="Sol·licitat",
        opening="Inicial",
        growth="Rendiment",
        contributions="Aportacions",
        capacity="Capacitat",
        additions="Entrades",
        transfers="Transferències",
        withdrawals="Retirades",
        closing="Final",
    )
    if not view.isdigit():
        cols = [labels[k] for k in cols]
    return show(s, "report", options[view], cols, rows, commands, notes, "Editor", graph)


def opened(b, key, historical=False):
    uid, rev = key.split("@")
    return request(b, "plan_open", id=uid, revision=int(rev), historical=historical)


def compare(items):
    lines = []
    rows = []
    definitions = []
    for i, item in enumerate(items):
        plan = Plan.model_validate(item["plan"])
        r = project(plan)
        a = r["summary"]
        require(json.loads(json.dumps(a, default=str)) == item["summary"], "Versió incompatible.")
        definitions.append(
            (
                item["currency"],
                a["start"],
                a["end"],
                {
                    t.goal.financial_goal_id: (
                        t.behavior,
                        Decimal(t.amount),
                        t.deadline,
                        t.since,
                        t.reference,
                    )
                    for t in plan.targets
                },
            )
        )
        name = f"{i + 1}. {item['name']}"
        lines.append((name, r["trajectory"], lambda x: x["closing"]))
        for key, o in a["goals"].items():
            rows.append(
                (
                    str(len(rows)),
                    name,
                    a["opening"],
                    a["capacity"],
                    a["closing"],
                    o["name"],
                    o["capital"],
                    o["shortfall"],
                    o["breaches"],
                    o["scheduled"],
                    o["executed"],
                    ", ".join(p.key + " " + p.rate + "%" for p in plan.pools if p.goal == key),
                    next(t.inflation for t in plan.targets if t.goal.financial_goal_id == key),
                )
            )
    require(
        all(x == definitions[0] for x in definitions), "Divisa, dates o definicions d’objectiu incompatibles."
    )
    return show(
        {"currency": items[0]["currency"]},
        "compare",
        "Alternatives",
        [
            "Pla",
            "Inicial",
            "Capacitat inicial",
            "Final",
            "Objectiu",
            "Capital",
            "Dèficit",
            "Incompliments",
            "Despesa",
            "Cobert",
            "Rendiment",
            "Inflació",
        ],
        rows,
        [cmd("plans", "Plans")],
        ["Alternatives independents."],
        "Plans",
        chart(lines),
    )


def sources(b, s, refresh=False):
    d = s["plan"]
    warnings = []
    current = next(
        (
            x
            for x in pw.request(b, "contexts")["items"]
            if x["id"] == d["context_id"] and x["status"] == "active"
        ),
        None,
    )
    if not current:
        warnings.append("Context no disponible.")
    else:
        s["context_name"] = current["name"]
        if current["revision"] != d["revision"]:
            warnings.append(f"Context v{d['revision']} → v{current['revision']}")
            ctx = pw.request(b, "context", id=current["id"], revision=current["revision"])["context"]

            def limits(context):
                return {l["resource"]["key"]: l for l in context["limits"]}

            old_limits, new_limits = limits(d["context"]), limits(ctx)
            for k in sorted(old_limits.keys() | new_limits.keys()):
                old, new = old_limits.get(k, {}), new_limits.get(k, {})
                if old != new:
                    name = (new or old)["resource"]["name"]
                    warnings.append(
                        f"{name} · Límit {old.get('amount', '—')} → {new.get('amount', '—')} · Valoració {old.get('resource', {}).get('value', '—')} → {new.get('resource', {}).get('value', '—')}"
                    )
            if d["context"]["capacity"] != ctx["capacity"]:

                def available(context):
                    cap = pw.Context.model_validate(context).capacity
                    return cap.totals()[1] if cap else "—"

                warnings.append(f"Capacitat {available(d['context'])} → {available(ctx)}")
            if refresh:
                require(ctx["currency"] == s["currency"], "Divisa incompatible.")
                d.update(context=ctx, revision=current["revision"])
    goals = {g[GID]: sim.snapshot(g) for g in gp.lookup()}
    for t in d["targets"]:
        old = t["goal"]
        g = goals.get(old[GID])
        if g != old:
            diff = (
                ", ".join(f"{k} {old.get(k)} → {g.get(k)}" for k in old if old.get(k) != g.get(k))
                if g
                else "No disponible"
            )
            warnings.append(old["name"] + " · " + diff)
            if refresh:
                require(g and g["status"] == "active", "Objectiu no disponible.")
                for k, src in (("amount", "target_value"), ("deadline", "target_date")):
                    if t[k] == old[src] and g[src]:
                        t[k] = g[src]
                t["goal"] = g
    s.update(warnings=warnings, stale=not current or bool(warnings and not refresh))
    return editor(s)


def pick(b, s, page, key):
    if page in ("list", "history"):
        item = opened(b, key, page == "history")
        if page == "history":
            return editor(dict(item, historical=True))
        return sources(b, item)
    if page == "contexts":
        uid, rev = key.split("@")
        c = pw.request(b, "context", id=uid, revision=int(rev))
        s["plan"].update(
            context_id=uid, revision=int(rev), context=c["context"], targets=[], pools=[], flows=[]
        )
        s.update(currency=c["context"]["currency"], context_name=c["name"])
        return editor(s)
    if page == "report":
        return editor(s)
    d = s["plan"]
    if page in ("goals", "templates"):
        cfg = sim.selected(b, key)["config"] if page == "templates" else None
        g = cfg["goal"] if cfg else sim.snapshot(gp.lookup(key)[0])
        v = cfg["inputs"] if cfg else {}
        require(
            len(d["targets"]) < 5 and all(t["goal"][GID] != g[GID] for t in d["targets"]),
            "Objectiu duplicat o límit assolit.",
        )
        d["targets"].append(
            Target(
                goal=g,
                behavior=s["behavior"],
                amount=v.get("target", g["target_value"]),
                deadline=v.get("deadline") or g["target_date"] or d["start"],
                inflation=(v.get("inflation") or "") if v.get("basis") == "current_purchasing_power" else "",
                reference=(v.get("reference") or v["start"])
                if v.get("inflation") and v.get("basis") == "current_purchasing_power"
                else "",
                template=key if cfg else "",
            ).model_dump()
        )
        s["dirty"] = True
        s.pop("calculated", None)
        return editor(s)
    group, i = key.split(":")
    row = d[group][int(i)]
    s.update(group=group, index=int(i))
    kind = row.get("kind", group)
    commands = [back()]
    if not locked(s):
        commands += [cmd("replace", "Aplica", *editor_fields(d, kind, row)), cmd("remove", "Elimina")]
    return show(
        s,
        "detail",
        LABELS[kind],
        ["Camp", "Valor"],
        [(k, k, v) for k, v in row.items() if k != "goal" and v != ""],
        commands,
        label="Editor",
    )


def dispatch(b, today, skill):
    if b["period"] == "start" and skill == READ:
        return manager(b, today)
    s = json.loads(b["binding"])
    if b["period"] == "select" and skill == READ:
        if s["page"] == "compare":
            return manager(b, today)
        if s["page"] == "detail":
            return editor(s)
        return pick(b, s, s["page"], b["key"])
    op = b["operation"]
    if s.get("baseline") and op != "plans":
        import baseline_workspace as baselines

        return baselines.dispatch(b, s, skill)
    write = op in WRITES
    require(
        b["period"] == "action" and skill == (WRITE if write else READ) and b["confirmed"] == write,
        "Acció no autoritzada.",
    )
    v = b["values"].copy()
    if op == "plans":
        return manager(b, today)
    if op in ("approved", "review"):
        import baseline_workspace as baselines

        if op == "approved":
            return baselines.opened(b)
        return baselines.review(b, b["selected"][0])
    if op == "history":
        return manager(b, today, b["selected"][0].split("@")[0])
    if op == "compare":
        require(2 <= len(b["selected"]) <= 4, "Tria entre dos i quatre plans.")
        return compare([opened(b, key) for key in b["selected"]])
    if op == "back":
        return editor(s)
    if op == "calculate":
        return report(s)
    if op in ("prev", "next", "view"):
        return report(
            s, v.get("view", s["view"]), 0 if op == "view" else s["offset"] + (100 if op == "next" else -100)
        )
    require(
        not s.get("historical") and (s.get("status") == "archived") == (op == "plan_restore"),
        "Versió de només lectura.",
    )
    if op == "new":
        items = [x for x in pw.request(b, "contexts")["items"] if x["status"] == "active"]
        return show(
            dict(
                name=v["name"],
                description=v.get("description", ""),
                plan=dict(start=v["start"], months=int(v["months"])),
            ),
            "contexts",
            "Tria el context",
            ["Context", "Versió"],
            [(sim.token(x), x["name"], x["revision"]) for x in items],
            [cmd("plans", "Plans")],
        )
    d = s["plan"]
    if write:
        args = dict(request=s["request"], id=s.get("id"), revision=s.get("revision"))
        if op not in ("plan_archive", "plan_restore"):
            plan = Plan.model_validate(d)
            a = project(plan)["summary"]
            require(
                not s.get("stale") and a["fingerprint"] == s.get("calculated"), "Recalcula abans de desar."
            )
            args.update(
                name=v.get("name", s["name"]),
                description=s["description"],
                plan=plan.model_dump(),
                summary=json.loads(json.dumps(a, default=str)),
            )
        return editor(request(b, op, **args))
    if op in ("goals", "templates"):
        s.update(behavior=v["behavior"])
        if op == "goals":
            rows = [
                (g[GID], g["name"], g["target_value"], g["target_date"])
                for g in gp.lookup()
                if gp.eligible(g)
                and g["status"] == "active"
                and g["target_currency"] in (None, s["currency"])
            ]
        else:
            rows = [
                (sim.token(x), x["name"], x["config"]["inputs"]["target"], x["config"]["inputs"]["deadline"])
                for x in sim.request(b, "list", status="active")["items"]
                if x["config"]["inputs"]["currency"] == s["currency"]
            ]
        return show(
            s,
            op,
            "Tria una fita",
            ["Nom", "Fita", "Termini"],
            rows,
            [back()],
            ["Les plantilles aporten fita, termini i inflació. Assigna capital i aportacions explícitament."],
            "Afegeix",
        )
    s["dirty"] = True
    s.pop("calculated", None)
    if op == "refresh":
        return sources(b, s, True)
    if op == "info":
        s.update(name=v["name"], description=v.get("description", ""))
        d.update(start=v["start"], months=int(v["months"]))
        return editor(s)
    if op in ("replace", "remove"):
        group = s["group"]
        index = s["index"]
        old = d[group].pop(index)
        kind = old.get("kind", group)
        if group == "targets":
            require(
                op != "remove" or all(p["goal"] != old["goal"][GID] for p in d["pools"]),
                "Desvincula primer els fons.",
            )
        if group == "pools" and old["key"] != v.get("key"):
            require(
                all(old["key"] not in (f["source"], f["destination"]) for f in d["flows"]),
                "Desvincula primer els moviments.",
            )
        if op == "remove":
            return editor(s)
    else:
        kind = op
        group = "pools" if kind == "pools" else "flows"
        index = len(d[group])
    if group == "targets":
        row = Target(goal=old["goal"], template=old["template"], **v)
    else:
        require(
            all(x["key"] != v["key"] for x in d[group]) and len(d[group]) < (12 if group == "pools" else 32),
            "Etiqueta repetida o límit assolit.",
        )
        if group == "pools":
            v["resource"] = d["context"]["limits"][int(v["resource"])]["resource"]["key"]
            v["goal"] = "" if v["goal"] == "free" else d["targets"][int(v["goal"])]["goal"][GID]
            row = Partition(**v)
        else:
            if kind == "addition":
                require(v.pop("external") == "yes", "Confirma l’origen extern.")
                v["provenance"] = v["key"]
            row = Flow(kind=kind, **v)
    d[group].insert(index, row.model_dump())
    return editor(s)


def run(text, envelope, today, skill):
    try:
        return dispatch(gp.authorized(envelope, skill), today, skill)
    except (ValidationError, IndexError):
        raise ValueError("Revisa imports, dates, camps obligatoris i límits.") from None
