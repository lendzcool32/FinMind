"""Deterministic weekly financial digest.

Aggregates one Monday-Sunday week of expenses/income for a user and
compares it with the previous week. No LLM/API key is required; every
insight string is generated from the aggregated numbers so the output is
reproducible and testable.
"""

from datetime import date, timedelta

from ..extensions import db
from ..models import Bill, Category, Expense, User

UNCATEGORIZED = "Uncategorized"


def _money(value) -> float:
    return round(float(value or 0), 2)


def _pct_change(current: float, previous: float):
    """Percent change from previous to current, or None if undefined."""
    if previous == 0:
        return None
    return round(((current - previous) / previous) * 100, 2)


def parse_week(monday_anchor: str | date | None) -> tuple[date, date]:
    """Return (monday, sunday) for the week containing the anchor date.

    ``monday_anchor`` may be any date in the desired week (ISO format
    string) or None for the current week. Raises ValueError on bad input.
    """
    if monday_anchor is None or monday_anchor == "":
        anchor = date.today()
    elif isinstance(monday_anchor, date):
        anchor = monday_anchor
    else:
        try:
            anchor = date.fromisoformat(str(monday_anchor).strip())
        except ValueError as exc:
            raise ValueError(
                "invalid week_start date (expected ISO YYYY-MM-DD)"
            ) from exc
    monday = anchor - timedelta(days=anchor.weekday())
    return monday, monday + timedelta(days=6)


def _rows(uid: int, start: date, end: date, currency: str) -> list[Expense]:
    return (
        db.session.query(Expense)
        .filter(
            Expense.user_id == uid,
            Expense.spent_at >= start,
            Expense.spent_at <= end,
            Expense.currency == currency,
        )
        .order_by(Expense.spent_at, Expense.id)
        .all()
    )


def _totals(rows: list[Expense]) -> tuple[float, float]:
    income = sum(
        float(r.amount) for r in rows if str(r.expense_type).upper() == "INCOME"
    )
    expenses = sum(
        float(r.amount) for r in rows if str(r.expense_type).upper() != "INCOME"
    )
    return _money(income), _money(expenses)


def weekly_digest(
    uid: int,
    week_start: str | date | None = None,
    currency: str | None = None,
) -> dict:
    """Build the weekly digest payload for ``uid``.

    ``currency`` defaults to the user's preferred currency so amounts are
    never summed across currencies.
    """
    start, end = parse_week(week_start)
    prev_start, prev_end = start - timedelta(days=7), start - timedelta(days=1)

    user = db.session.get(User, uid)
    code = (currency or "").strip().upper()
    if not code:
        code = (user.preferred_currency if user else None) or "INR"
    code = code[:10]

    current_rows = _rows(uid, start, end, code)
    previous_rows = _rows(uid, prev_start, prev_end, code)

    income, expenses = _totals(current_rows)
    prev_income, prev_expenses = _totals(previous_rows)
    net_flow = _money(income - expenses)
    prev_net_flow = _money(prev_income - prev_expenses)
    savings_rate = round((net_flow / income) * 100, 2) if income > 0 else 0.0
    wow_change_pct = _pct_change(expenses, prev_expenses)
    wow_change = _money(expenses - prev_expenses)

    category_names = {
        c.id: c.name
        for c in db.session.query(Category).filter_by(user_id=uid).all()
    }

    def category_name(category_id) -> str:
        if not category_id:
            return UNCATEGORIZED
        return category_names.get(category_id, UNCATEGORIZED)

    def category_key(category_id):
        return category_id if category_id else None

    current_by_cat: dict = {}
    previous_by_cat: dict = {}
    for row in current_rows:
        if str(row.expense_type).upper() == "INCOME":
            continue
        key = category_key(row.category_id)
        current_by_cat[key] = current_by_cat.get(key, 0.0) + float(row.amount)
    for row in previous_rows:
        if str(row.expense_type).upper() == "INCOME":
            continue
        key = category_key(row.category_id)
        previous_by_cat[key] = previous_by_cat.get(key, 0.0) + float(row.amount)

    breakdown = []
    for key in set(current_by_cat) | set(previous_by_cat):
        amount = _money(current_by_cat.get(key, 0.0))
        prev_amount = _money(previous_by_cat.get(key, 0.0))
        breakdown.append(
            {
                "category_id": key,
                "category": category_name(key),
                "amount": amount,
                "previous_amount": prev_amount,
                "change": _money(amount - prev_amount),
                "change_pct": _pct_change(amount, prev_amount),
                "pct_of_spending": round((amount / expenses) * 100, 2)
                if expenses > 0
                else 0.0,
            }
        )
    breakdown.sort(key=lambda item: item["amount"], reverse=True)

    daily_breakdown = []
    for offset in range(7):
        day = start + timedelta(days=offset)
        day_rows = [
            r
            for r in current_rows
            if r.spent_at == day and str(r.expense_type).upper() != "INCOME"
        ]
        daily_breakdown.append(
            {
                "date": day.isoformat(),
                "amount": _money(sum(float(r.amount) for r in day_rows)),
                "count": len(day_rows),
            }
        )

    expense_rows = [
        r for r in current_rows if str(r.expense_type).upper() != "INCOME"
    ]
    top_expenses = [
        {
            "id": r.id,
            "amount": _money(r.amount),
            "date": r.spent_at.isoformat(),
            "category_id": r.category_id,
            "category": category_name(r.category_id),
            "description": r.notes or "",
        }
        for r in sorted(expense_rows, key=lambda r: float(r.amount), reverse=True)[:5]
    ]

    upcoming_bills = []
    bills = (
        db.session.query(Bill)
        .filter(
            Bill.user_id == uid,
            Bill.active.is_(True),
            Bill.next_due_date >= start,
            Bill.next_due_date <= end + timedelta(days=7),
            Bill.currency == code,
        )
        .order_by(Bill.next_due_date)
        .all()
    )
    for bill in bills:
        upcoming_bills.append(
            {
                "id": bill.id,
                "name": bill.name,
                "amount": _money(bill.amount),
                "currency": bill.currency,
                "next_due_date": bill.next_due_date.isoformat(),
                "cadence": bill.cadence.value
                if hasattr(bill.cadence, "value")
                else str(bill.cadence),
            }
        )

    insights: list[str] = []
    top_category = breakdown[0] if breakdown and expenses > 0 else None
    biggest_increase = None
    biggest_decrease = None
    for item in breakdown:
        if item["change"] > 0:
            if biggest_increase is None or item["change"] > biggest_increase["change"]:
                biggest_increase = item
        elif item["change"] < 0:
            if biggest_decrease is None or item["change"] < biggest_decrease["change"]:
                biggest_decrease = item

    if not current_rows and not previous_rows:
        insights.append("No transactions recorded for this week yet.")
    else:
        if wow_change_pct is not None:
            if wow_change_pct > 0:
                insights.append(
                    f"Spending rose {wow_change_pct}% week over week "
                    f"({expenses} {code} vs {prev_expenses} {code} last week)."
                )
            elif wow_change_pct < 0:
                insights.append(
                    f"Spending fell {abs(wow_change_pct)}% week over week "
                    f"({expenses} {code} vs {prev_expenses} {code} last week)."
                )
            else:
                insights.append(
                    f"Spending was flat week over week at {expenses} {code}."
                )
        elif expenses > 0:
            insights.append(
                f"No spending in the previous week to compare against; "
                f"you spent {expenses} {code} this week."
            )
        if top_category:
            insights.append(
                f"{top_category['category']} was your largest spending category "
                f"at {top_category['amount']} {code} "
                f"({top_category['pct_of_spending']}% of weekly spending)."
            )
        if biggest_increase and biggest_increase is not top_category:
            insights.append(
                f"{biggest_increase['category']} spending increased the most, "
                f"up {biggest_increase['change']} {code} from last week."
            )
        if biggest_decrease:
            insights.append(
                f"{biggest_decrease['category']} spending fell the most, "
                f"down {abs(biggest_decrease['change'])} {code} from last week."
            )
        if income > 0:
            insights.append(
                f"You kept {savings_rate}% of income this week "
                f"(net {net_flow} {code})."
            )
        elif expenses > 0:
            insights.append(
                "No income recorded this week, so spending came entirely "
                "from your existing balance."
            )

    iso_year, iso_week, _ = start.isocalendar()
    return {
        "week": f"{iso_year}-W{iso_week:02d}",
        "week_start": start.isoformat(),
        "week_end": end.isoformat(),
        "previous_week_start": prev_start.isoformat(),
        "previous_week_end": prev_end.isoformat(),
        "currency": code,
        "total_income": income,
        "total_expenses": expenses,
        "net_flow": net_flow,
        "savings_rate_pct": savings_rate,
        "transaction_count": len(current_rows),
        "expense_count": len(expense_rows),
        "income_count": len(current_rows) - len(expense_rows),
        "week_over_week_change": wow_change,
        "week_over_week_change_pct": wow_change_pct,
        "previous_week": {
            "total_income": prev_income,
            "total_expenses": prev_expenses,
            "net_flow": prev_net_flow,
        },
        "category_breakdown": breakdown,
        "daily_breakdown": daily_breakdown,
        "top_expenses": top_expenses,
        "upcoming_bills": upcoming_bills,
        "trends": {
            "spending_direction": (
                "up"
                if (wow_change_pct or 0) > 0
                else "down"
                if (wow_change_pct or 0) < 0
                else "flat"
            )
            if wow_change_pct is not None
            else "unknown",
            "week_over_week_change_pct": wow_change_pct,
            "top_category": top_category["category"] if top_category else None,
            "biggest_increase_category": biggest_increase["category"]
            if biggest_increase
            else None,
            "biggest_decrease_category": biggest_decrease["category"]
            if biggest_decrease
            else None,
        },
        "insights": insights,
    }
