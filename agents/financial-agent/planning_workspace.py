"""Authenticated, bounded exploratory planning worksheets."""

import json
from datetime import date, timedelta
from decimal import Decimal
from pydantic import ValidationError
from uuid import uuid4

import goal_projection as gp
import simulations as sim
from data_selection_client import call_financial_data_tool
from planning import Capacity, Commitment, Context, Limit, Proposal, Reference, Resource, manual, validate
from simulation_contract import signed, utc, Configuration

READ = "financial_planning_resources"
WRITE = "save_planning_context"
WRITES = {"context_create", "context_update", "context_archive", "context_restore"}
NOTICE = "Exploració sense reserves ni recomanacions. Els límits declarats no garanteixen liquiditat ni viabilitat futura."


def request(body, op, **args):
    write = op in WRITES
    if write:
        args.update(confirmed=True, execution=body["execution"])
    envelope = signed(body["owner"], op, **args)
    return call_financial_data_tool(
        "commit_planning_context" if write else "planning_records", {"envelope": envelope}
    )


def field(key, label, value="", kind="number", options=None, optional=False):
    return dict(
        key=key,
        label=label,
        value=value,
        kind="select" if options else kind,
        options=options or {},
        optional=optional,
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


def show(state, title, columns, rows, keys, commands, notes, label="Obre"):
    state["request"] = str(uuid4())
    binding = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    if len(binding) > 24576 or len(notes) > 31:
        raise ValueError("Context massa gran. Redueix les seleccions.")
    sheet = dict(
        mode="open",
        period="select",
        currency=state.get("currency", "—"),
        scope="planning",
        skill=READ,
        keys=keys,
        label=label,
        commands=commands,
        notes=[NOTICE, *notes],
        binding=binding,
    )
    table = dict(title=title, format="table", columns=columns, rows=rows, summary=title + ". " + NOTICE)
    kind = (
        "financial.allocation_validation"
        if state["page"] in ("pick", "allocation")
        else "financial.resource_management"
    )
    return table["summary"], gp.attach(table, sheet, kind, "planning", NOTICE)


def catalogue(body, state):
    live = request(body, "resources")
    state.update(currency=live["currency"], catalogue=live["items"])
    if "context" not in state:
        state["context"] = Context(currency=live["currency"]).model_dump()
    if state["context"]["currency"] != live["currency"]:
        raise ValueError("Divisa de planificació incompatible.")
    return state


def contexts(body):
    items = request(body, "contexts")["items"]
    return show(
        dict(page="contexts"),
        "Contextos de planificació",
        ["Nom", "Versió", "Estat"],
        [[x["name"], str(x["revision"]), x["status"]] for x in items],
        [sim.token(x) for x in items],
        [cmd("new", "Nou context")],
        [],
    )


def limits(ctx):
    return {l.resource.key: l for l in ctx.limits}


def inventory(state, ctx):
    result = {r["key"]: Resource.model_validate(r) for r in state["catalogue"]}
    for key, l in limits(ctx).items():
        if key not in result:
            result[key] = (
                l.resource
                if l.resource.kind == "manual"
                else l.resource.model_copy(update={"quality": "missing", "value": None})
            )
    return result


def overview(state, today, extra=()):
    state["page"] = "resources"
    ctx = Context.model_validate(state["context"])
    current = inventory(state, ctx)
    chosen = limits(ctx)
    rows = []
    notes = list(extra)
    name = state.get("name", "")
    archived = state.get("status") == "archived"
    title = (
        (f"{name} · v{state['revision']}" if name else "Recursos i capacitat mensual") + " · " + ctx.currency
    )
    if state.get("dirty"):
        notes.append("Esborrany pendent de desar. Les propostes no es desen.")
    if state.get("id"):
        notes.append("Estat desat · " + state["status"])
    for k, r in current.items():
        l = chosen.get(k)
        issue = r.issue(ctx.currency, today)
        if l:
            issue = issue or l.issue(ctx.currency, today)
            if r != l.resource:
                checked = l.model_copy(update={"resource": r})
                issue = checked.issue(ctx.currency, today) or "changed"
                notes.append(
                    f"{r.name} · Observació diferent. Desada {l.resource.value}, actual {r.value or '—'}, límit {l.amount}. Torna a confirmar."
                )
        rows.append(
            [
                r.name,
                r.kind,
                r.currency or "—",
                r.value or "—",
                r.effective or "—",
                l.resource.value if l else "—",
                l.resource.effective if l else "—",
                l.ownership if l else "?",
                l.liquidity if l else "?",
                l.protected if l else "—",
                l.amount if l else "—",
                issue or "observed",
                r.provenance.split("@", 1)[0],
                ", ".join(current[x].name if x in current else "?" for x in r.related) or "—",
            ]
        )
    columns = [
        "Recurs",
        "Tipus",
        "Divisa",
        "Actual",
        "Data",
        "Referència",
        "Data de referència",
        "Propietat %",
        "Liquiditat",
        "Protegit",
        "Límit",
        "Qualitat",
        "Font",
        "Possibles solapaments",
    ]
    commands = [cmd("contexts", "Contextos desats"), cmd("refresh", "Consulta valoracions actuals")]
    if archived:
        commands.append(cmd("context_restore", "Restaura el context"))
    else:
        commands.extend(
            [
                cmd(
                    "manual",
                    "Declara un recurs manual",
                    field("name", "Nom", kind="text"),
                    field("value", "Import declarat"),
                ),
                cmd("budget", "Consulta el pressupost", field("period", "Mes AAAA-MM", kind="text")),
                cmd(
                    "history",
                    "Consulta el diari",
                    field("period", "Mesos tancats", "6", options={n: n for n in ("3", "6", "12")}),
                ),
                cmd("pick", "Tria simulacions simultànies"),
            ]
        )
        if state.get("proposals"):
            commands.append(cmd("resume", "Reprèn les propostes"))
        if state.get("id"):
            commands.append(cmd("context_archive", "Arxiva el context"))
        if ctx.limits or ctx.capacity:
            commands.append(
                cmd(
                    "context_update" if name else "context_create",
                    "Desa el context",
                    field("name", "Nom del context", name, "text"),
                )
            )
        if state.get("focus") in current:
            k = state["focus"]
            r = current[k]
            l = chosen.get(k)
            notes.append("Selecció · " + r.name)
            if r.issue(ctx.currency, today) in (None, "manual_unverified"):
                commands.append(
                    cmd(
                        "limit",
                        "Confirma el límit",
                        field("ownership", "Participació %", l.ownership if l else ""),
                        field(
                            "liquidity",
                            "Liquiditat",
                            l.liquidity if l else "",
                            options={
                                "cash": "Efectiu disponible",
                                "liquid": "Inversió líquida",
                                "restricted": "Restringida",
                                "illiquid": "Il·líquida",
                                "unknown": "Desconeguda",
                            },
                        ),
                        field("protected", "Import protegit", l.protected if l else ""),
                        field("amount", "Límit net", l.amount if l else ""),
                    )
                )
            if l:
                commands.append(cmd("exclude", "Exclou el recurs"))
    c = ctx.capacity
    if c:
        net, available = c.totals()
        notes.append(
            f"Excedent confirmat {c.surplus} · Marge {c.margin} · {c.start} – {c.end or 'obert'} · final de mes"
        )
        notes.append(
            "Inclusió desconeguda. Capacitat sense verificar."
            if net is None
            else f"Net mensual {net} · Disponible {available}"
        )
        notes.append(
            "Compromisos · "
            + (", ".join(f"{x.name} {x.amount} ({x.inclusion})" for x in c.commitments) or "cap")
        )
        if c.reference:
            ref = c.reference
            notes.append(
                f"Referència adoptada · {ref.source} {ref.period} · {ref.original} → {c.surplus} · {ref.warnings}"
            )
    if not archived:
        options = {"manual": "Manual"}
        if c and c.reference:
            options["saved"] = "Conserva la referència"
        if state.get("reference"):
            ref = Reference.model_validate(state["reference"])
            notes.append(
                f"Referència pendent · {ref.period} · {ref.original} {ref.currency} · {ref.warnings}"
            )
            options["pending"] = "Adopta la referència pendent"
        commands.append(
            cmd(
                "capacity",
                "Confirma la capacitat",
                field("source", "Font", "saved" if "saved" in options else "manual", options=options),
                field("surplus", "Excedent mensual", c.surplus if c else ""),
                field("margin", "Marge de seguretat", c.margin if c else ""),
                field("start", "Inici", c.start if c else str(today), "date"),
                field("end", "Fi", c.end if c else "", "date", optional=True),
            )
        )
        if c:
            commands.append(
                cmd(
                    "commitment",
                    "Afegeix compromís",
                    field("name", "Nom", kind="text"),
                    field("amount", "Import"),
                    field(
                        "inclusion",
                        "Inclusió",
                        options={
                            "included": "Ja inclòs",
                            "additional": "Addicional",
                            "unknown": "Desconeguda",
                        },
                    ),
                )
            )
            if c.commitments:
                commands.append(
                    cmd(
                        "remove",
                        "Elimina compromís",
                        field(
                            "index",
                            "Compromís",
                            options={str(i): x.name for i, x in enumerate(c.commitments)},
                        ),
                    )
                )
    return show(state, title, columns, rows, list(current), commands, notes, "Selecciona")


def pick(body, state):
    items = sim.request(body, "list", status="active")["items"]
    state["page"] = "pick"
    commands = [cmd("back", "Torna als recursos")]
    if items:
        commands.append(cmd("choose", "Inclou simultàniament", minimum=1, maximum=5))
    return show(
        state,
        "Selecció explícita de simulacions",
        ["Simulació", "Objectiu", "Divisa", "Inicial", "Mensual"],
        [
            [
                x["name"],
                x["config"]["goal"]["name"],
                *[x["config"]["inputs"][k] for k in ("currency", "opening", "monthly")],
            ]
            for x in items
        ],
        [sim.token(x) for x in items],
        commands,
        ["Una alternativa per objectiu. Les altres simulacions queden fora."],
        "Inclou només aquesta",
    )


def choose(body, state, tokens):
    proposals = []
    for token in tokens:
        item = sim.selected(body, token)
        cfg = Configuration.model_validate(item["config"])
        cfg.reproduce()
        if item["status"] != "active" or gp.lookup(cfg.goal.financial_goal_id) != [cfg.goal.model_dump()]:
            raise ValueError("Revisa la simulació i l’objectiu actual.")
        v = cfg.inputs
        if v.currency != state["currency"]:
            raise ValueError("Divises incompatibles. No es fan conversions.")
        proposals.append(
            Proposal(
                simulation=token,
                goal=cfg.goal.financial_goal_id,
                name=cfg.goal.name + " · " + item["name"],
                currency=v.currency,
                opening=v.opening,
                monthly="0" if v.start == v.deadline else v.monthly,
                start=str(
                    min(date.fromisoformat(v.deadline), date.fromisoformat(v.start) + timedelta(days=1))
                ),
                end=v.deadline,
            )
        )
    if len({x.goal for x in proposals}) != len(proposals):
        raise ValueError("Selecciona una sola alternativa per objectiu.")
    state.update(page="allocation", proposals=[p.model_dump() for p in proposals], focus=proposals[0].goal)


def allocation(state, today, check=False):
    ctx = Context.model_validate(state["context"])
    ps = [Proposal.model_validate(p) for p in state["proposals"]]
    selected = next(p for p in ps if p.goal == state["focus"])
    notes = [
        "Selecció · " + selected.name,
        "Cada import substitueix la proposta per al recurs triat. Aportacions a final de mes.",
    ]
    commands = [
        cmd("back", "Torna als recursos"),
        cmd("pick", "Canvia la selecció"),
        cmd("validate", "Valida les assignacions"),
        cmd(
            "payment",
            "Edita l’aportació",
            field("monthly", "Mensual", selected.monthly),
            field("start", "Inici", selected.start, "date"),
            field("end", "Fi", selected.end, "date"),
        ),
    ]
    if ctx.limits:
        commands.append(
            cmd(
                "map",
                "Assigna capital",
                field(
                    "index",
                    "Recurs",
                    options={str(i): f"{i + 1}. {l.resource.name}"[:160] for i, l in enumerate(ctx.limits)},
                ),
                field("amount", "Capital"),
            )
        )
    bykey = limits(ctx)
    if check:
        current = inventory(state, ctx)
        report = validate(ctx, ps, today)
        for k, l in bykey.items():
            if current[k] != l.resource:
                report["issues"][k] = current[k].issue(ctx.currency, today) or "changed"
                if current[k].quality == "ambiguous_resource_overlap":
                    report["status"] = "ambiguous_resource_overlap"
                report["capital"] = report["remaining"] = None
                if report["status"] == "within_confirmed_limits":
                    report["status"] = "incomplete_information"

        def display(x):
            return "—" if x is None else str(x)

        labels = {
            "capital": "Capital confirmat",
            "proposed": "Proposat",
            "remaining": "Restant",
            "excess": "Excés per recurs",
            "net": "Net mensual",
            "capacity": "Capacitat",
            "deficit": "Dèficit mensual màxim",
        }
        descriptions = {
            "within_confirmed_limits": "Dins dels límits confirmats",
            "overallocated": "Assignació excessiva",
            "incomplete_information": "Informació incompleta",
            "ambiguous_resource_overlap": "Possible solapament de recursos",
            "unsupported_configuration": "Configuració incompatible",
        }
        notes.extend(
            [
                descriptions[report["status"]],
                " · ".join(f"{label} {display(report[k])}" for k, label in labels.items()),
                "Incidències · " + (", ".join(report["issues"].values()) or "—"),
            ]
        )
        for k, r in report["resources"].items():
            notes.append(
                f"{bykey[k].resource.name} · Límit {bykey[k].amount} · Assignat {r['used']} · Restant {r['remaining']} · Excés {r['excess']}"
            )
        for r in report["periods"]:
            notes.append(
                f"Des del {r['month']} · Mensual {r['proposed']} · Restant {display(r['remaining'])} · Dèficit {display(r['deficit'])}"
            )
    rows = []
    for p in ps:
        mapped = ", ".join(f"{bykey[k].resource.name} {v}" for k, v in p.mapping.items())
        rows.append(
            [
                p.name,
                p.currency,
                p.opening,
                mapped or "—",
                str(Decimal(p.opening) - sum(map(Decimal, p.mapping.values()))),
                p.monthly,
                p.start,
                p.end,
            ]
        )
    return show(
        state,
        "Validació simultània · " + ctx.currency,
        ["Objectiu", "Divisa", "Inicial", "Recursos", "Sense assignar", "Mensual", "Inici", "Fi"],
        rows,
        [p.goal for p in ps],
        commands,
        notes,
        "Edita",
    )


def run(text, envelope, today, skill):
    try:
        return dispatch(gp.authorized(envelope, skill), today, skill)
    except ValidationError:
        raise ValueError("Revisa imports, dates, percentatges i límits. No s’ha desat cap canvi.") from None


def dispatch(body, today, skill):
    if body["period"] == "start" and skill == READ:
        return overview(catalogue(body, {}), today)
    state = json.loads(body["binding"])
    op = body.get("operation")
    if body["period"] == "select" and skill == READ:
        key = body["key"]
        if state["page"] == "contexts":
            uid, rev = key.split("@")
            item = request(body, "context", id=uid, revision=int(rev))
            return overview(catalogue(body, item), today)
        if state["page"] == "pick":
            choose(body, state, [key])
        else:
            state["focus"] = key
        return allocation(state, today) if state["page"] == "allocation" else overview(state, today)
    write = op in WRITES
    if body["period"] != "action" or skill != (WRITE if write else READ) or body["confirmed"] != write:
        raise ValueError("Acció no autoritzada.")
    v = body["values"]
    if op == "contexts":
        return contexts(body)
    if op == "new":
        return overview(catalogue(body, {}), today)
    if op == "back":
        state.pop("focus", None)
        return overview(state, today)
    if op == "resume":
        state.update(page="allocation", focus=state["proposals"][0]["goal"])
        return allocation(state, today)
    if op == "pick":
        return pick(body, state)
    if op == "choose":
        choose(body, state, body["selected"])
        return allocation(state, today)
    ctx = Context.model_validate(state["context"])
    if op in ("payment", "map", "validate"):
        p = next(x for x in state["proposals"] if x["goal"] == state["focus"])
        if op == "payment":
            p.update(v)
        if op == "map":
            p["mapping"][ctx.limits[int(v["index"])].resource.key] = v["amount"]
        return allocation(state, today, op == "validate")
    if write:
        saved = request(
            body,
            op,
            request=state["request"],
            id=state.get("id"),
            revision=state.get("revision"),
            context=ctx.model_dump(),
            name=v.get("name", state.get("name")),
        )
        return overview(catalogue(body, saved), today)
    if state.get("status") == "archived" and op != "refresh":
        raise ValueError("Context arxivat.")
    if op == "refresh":
        return overview(catalogue(body, state), today)
    if op in ("budget", "history"):
        data = request(body, "capacity_" + op, period=v["period"])
        state["reference"] = data["evidence"]
        return overview(state, today, data["notes"])
    if op == "manual":
        r = manual(v["name"], v["value"], ctx.currency, today)
        if len(state["catalogue"]) >= 32 or any(
            x.name.strip().casefold() == r.name.casefold() for x in inventory(state, ctx).values()
        ):
            raise ValueError("Nom repetit o massa recursos.")
        state["catalogue"].append(r.model_dump())
        state["focus"] = r.key
    elif op in ("limit", "exclude"):
        key = state["focus"]
        current = inventory(state, ctx)
        ctx.limits = [l for l in ctx.limits if l.resource.key != key]
        if op == "exclude":
            for p in state.get("proposals", []):
                p["mapping"].pop(key, None)
        if op == "limit":
            limit = Limit(resource=current[key], confirmed=utc(), **v)
            issue = limit.issue(ctx.currency, today)
            if issue not in (None, "manual_unverified"):
                raise ValueError("Revisa la disponibilitat, propietat i límit net.")
            ctx.limits.append(limit)
    elif op == "capacity":
        source = v.pop("source")
        ref = (
            state.get("reference")
            if source == "pending"
            else ctx.capacity.reference
            if source == "saved"
            else None
        )
        ctx.capacity = Capacity(
            confirmed=utc(), reference=ref, commitments=ctx.capacity.commitments if ctx.capacity else [], **v
        )
    elif op == "commitment":
        ctx.capacity.commitments.append(Commitment(**v))
        ctx.capacity.confirmed = utc()
    elif op == "remove":
        ctx.capacity.commitments.pop(int(v["index"]))
        ctx.capacity.confirmed = utc()
    else:
        raise ValueError("Acció desconeguda.")
    state.update(context=Context.model_validate(ctx.model_dump()).model_dump(), dirty=True)
    return overview(state, today)
