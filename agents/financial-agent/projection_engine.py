"""Pure, single-allocation projection. Rates are effective annual fractions."""
import calendar
import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Context, Decimal, ROUND_CEILING, ROUND_HALF_EVEN, localcontext

D = Decimal
CENT = D(".01")
CURRENCIES = ("EUR", "USD", "GBP", "CHF")
POLICY = "calendar-eom/1"
ENGINE = "accumulation/1"
CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)


@dataclass(frozen=True)
class Goal:
    identifier: str
    amount: Decimal
    deadline: date
    basis: str


@dataclass(frozen=True)
class Pool:
    opening: Decimal
    confirmed: bool
    source: str = "manual"


@dataclass(frozen=True)
class Allocation:
    goal_id: str
    monthly: Decimal


@dataclass(frozen=True)
class Projection:
    calculation_date: date
    currency: str
    horizon_months: int
    goals: tuple[Goal, ...]
    pools: tuple[Pool, ...]
    allocations: tuple[Allocation, ...]
    annual_return: Decimal
    inflation: Decimal | None = None
    financial_data_cutoff: date | None = None
    policy: str = POLICY
    inflation_reference: date | None = None

    def normalized(self):
        def encode(value):
            if isinstance(value, Decimal):
                return format(value.normalize(), "f") if value else "0"
            return value.isoformat()
        with localcontext(CONTEXT):
            fields = asdict(self)
            if self.inflation_reference is None:
                del fields["inflation_reference"]  # Keep the canonical v1 byte stream.
            return json.dumps(fields, default=encode, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class Point:
    day: date
    opening: Decimal
    contribution: Decimal
    growth: Decimal
    capital: Decimal
    target: Decimal


@dataclass(frozen=True)
class Result:
    inputs: Projection
    fingerprint: str
    points: tuple[Point, ...]
    deadline: Point
    first: date | None
    achievement: str
    covered: bool
    required: Decimal | None
    contributions: Decimal
    growth: Decimal
    shortfall: Decimal
    surplus: Decimal
    coverage: Decimal
    engine: str = ENGINE


def end_of_month(day, shift=0):
    year, month = divmod(day.year * 12 + day.month - 1 + shift, 12)
    return date(year, month + 1, calendar.monthrange(year, month + 1)[1])


def validate(p):
    expected = POLICY if p.inflation_reference is None else "calendar-eom/2"
    if (p.policy != expected or any(len(group) != 1 for group in (p.goals, p.pools, p.allocations))
            or p.financial_data_cutoff is not None):
        raise ValueError("Només s’admet un objectiu i una aportació manual.")
    goal, pool, allocation = p.goals[0], p.pools[0], p.allocations[0]
    if not goal.identifier or allocation.goal_id != goal.identifier or pool.source != "manual" or pool.confirmed is not True:
        raise ValueError("Confirma el capital inicial i l’objectiu.")
    if p.currency not in CURRENCIES:
        raise ValueError("Divisa no admesa. No es fan conversions.")
    if type(p.calculation_date) is not date or type(goal.deadline) is not date:
        raise ValueError("Cal indicar les dues dates.")
    if type(p.horizon_months) is not int or not 1 <= p.horizon_months <= 600 or p.calculation_date.year > 9948:
        raise ValueError("Horitzó vàlid d’1 a 600 mesos.")
    if goal.deadline < p.calculation_date:
        raise ValueError("Termini vençut. Indica una nova data de simulació.")
    if goal.deadline > end_of_month(p.calculation_date, p.horizon_months):
        raise ValueError("El termini supera l’horitzó de simulació.")
    for value in (goal.amount, pool.opening, allocation.monthly):
        if (not isinstance(value, D) or not value.is_finite() or not 0 <= value < 10**18
                or value != value.quantize(CENT)):
            raise ValueError("Imports no negatius amb un màxim de dos decimals.")
    if goal.amount <= 0:
        raise ValueError("L’objectiu ha de ser positiu.")
    if (goal.basis not in ("fixed_nominal", "current_purchasing_power")
            or (goal.basis == "fixed_nominal") != (p.inflation is None)):
        raise ValueError("Revisa la base del preu i la inflació.")
    for rate in [p.annual_return] + ([] if p.inflation is None else [p.inflation]):
        if (not isinstance(rate, D) or not rate.is_finite() or not D("-.50") <= rate <= 1
                or rate != rate.quantize(D("1e-8"))):
            raise ValueError("Taxa anual entre −50% i 100%, fins a sis decimals percentuals.")


def growth_factor(ctx, rate, months):
    return ctx.power(1 + rate, months / 12)


def price_months(ref, day):
    return ((day.year-ref.year)*12 + day.month-ref.month
            + D(day.day)/end_of_month(day).day - D(ref.day)/end_of_month(ref).day)


def project(p: Projection) -> Result:
    with localcontext(CONTEXT) as ctx:
        validate(p)
        goal, pool, payment = p.goals[0], p.pools[0], p.allocations[0].monthly
        start = p.calculation_date
        stop = end_of_month(start, p.horizon_months)
        threshold = goal.amount
        if p.inflation_reference is not None:
            ref = p.inflation_reference
            if (p.inflation is None or ref > start or (start.year-ref.year)*12 + start.month-ref.month > 600):
                raise ValueError("Revisa la data de referència de la inflació (màxim 600 mesos anteriors).")
            # Serial calendar-month coordinate, with each month-end an integer.
            threshold *= growth_factor(ctx, p.inflation, price_months(ref, start))
        initial = Point(start, pool.opening, D(0), D(0), pool.opening, threshold)
        points = [initial]
        factors = {}
        # A partial period uses actual days divided by days in its calendar month.
        # Split the deadline month once, without crediting its contribution early.
        cursor = start
        balance = pool.opening
        schedule = []
        while cursor < stop:
            last = end_of_month(cursor)
            if cursor == last:
                last = end_of_month(cursor, 1)
            day = goal.deadline if cursor < goal.deadline < last else last
            elapsed = D((day - cursor).days) / last.day
            if elapsed not in factors:
                factors[elapsed] = tuple(growth_factor(ctx, rate, elapsed)
                                         for rate in (p.annual_return, p.inflation or D(0)))
            factor, index = factors[elapsed]
            due = day == last
            contribution = payment if due else D(0)
            closing = balance * factor + contribution
            threshold *= index
            points.append(Point(day, balance, contribution, closing - balance - contribution, closing, threshold))
            if day <= goal.deadline:
                schedule.append((factor, due))
            cursor, balance = day, closing

        # Suppress only root/exponentiation noise at exact thresholds.
        def difference(a, b):
            return D(0) if abs(a - b) <= max(abs(a), abs(b)) * D("1e-42") else a - b

        deadline = points[len(schedule)]
        first = next((v.day for v in points if difference(v.capital, v.target) >= 0), None)
        achievement = ("outside_horizon" if first is None else "already" if first == start else
                       "before" if first < goal.deadline else "at" if first == goal.deadline else "after")
        gap = difference(deadline.capital, deadline.target)
        # Affine final balance = no-payment balance + coefficient * monthly payment.
        base, coefficient = pool.opening, D(0)
        for factor, due in schedule:
            base = base * factor
            coefficient = coefficient * factor + int(due)
        required = None
        if difference(base, deadline.target) >= 0:
            required = D(0)
        elif coefficient:
            required = ((deadline.target - base) / coefficient).quantize(CENT, rounding=ROUND_CEILING)
            def covers(amount):
                value = pool.opening
                for factor, due in schedule:
                    value = value * factor + (amount if due else 0)
                return difference(value, deadline.target) >= 0
            if required >= CENT and covers(required - CENT):
                required -= CENT
            if not covers(required):
                raise ValueError("No s’ha pogut verificar l’aportació.")
        total = payment * sum(due for _, due in schedule)
        return Result(p, hashlib.sha256(p.normalized().encode()).hexdigest(), tuple(points), deadline,
                      first, achievement, gap >= 0, required, total, deadline.capital - pool.opening - total,
                      max(-gap, D(0)), max(gap, D(0)), deadline.capital / deadline.target)
