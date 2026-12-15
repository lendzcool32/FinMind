from datetime import date, timedelta


def _monday(day=None):
    anchor = day or date.today()
    return anchor - timedelta(days=anchor.weekday())


def _add_expense(client, headers, amount, when, expense_type="EXPENSE", **extra):
    payload = {
        "amount": amount,
        "description": extra.pop("description", "entry"),
        "date": when.isoformat(),
        "expense_type": expense_type,
    }
    payload.update(extra)
    r = client.post("/expenses", json=payload, headers=headers)
    assert r.status_code == 201, r.get_json()
    return r.get_json()


def _add_category(client, headers, name):
    r = client.post("/categories", json={"name": name}, headers=headers)
    assert r.status_code == 201, r.get_json()
    return r.get_json()["id"]


def _register_second_user(client):
    r = client.post(
        "/auth/register",
        json={"email": "other@example.com", "password": "password123"},
    )
    assert r.status_code in (200, 201, 409)
    r = client.post(
        "/auth/login",
        json={"email": "other@example.com", "password": "password123"},
    )
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.get_json()['access_token']}"}


def test_weekly_digest_requires_auth(client):
    r = client.get("/insights/weekly-digest")
    assert r.status_code == 401


def test_weekly_digest_empty_week(client, auth_header):
    r = client.get("/insights/weekly-digest", headers=auth_header)
    assert r.status_code == 200
    payload = r.get_json()
    assert payload["total_expenses"] == 0
    assert payload["total_income"] == 0
    assert payload["net_flow"] == 0
    assert payload["category_breakdown"] == []
    assert len(payload["daily_breakdown"]) == 7
    assert payload["insights"]


def test_weekly_digest_totals_wow_and_breakdown(client, auth_header):
    monday = _monday()
    prev_monday = monday - timedelta(days=7)
    food_id = _add_category(client, auth_header, "Food")
    transport_id = _add_category(client, auth_header, "Transport")

    # Current week
    _add_expense(client, auth_header, 1000, monday, "INCOME", description="Salary")
    _add_expense(
        client, auth_header, 200, monday + timedelta(days=1),
        description="Groceries", category_id=food_id,
    )
    _add_expense(
        client, auth_header, 50, monday + timedelta(days=2),
        description="Bus", category_id=transport_id,
    )
    # Previous week
    _add_expense(
        client, auth_header, 800, prev_monday, "INCOME", description="Salary"
    )
    _add_expense(
        client, auth_header, 100, prev_monday + timedelta(days=1),
        description="Groceries", category_id=food_id,
    )
    _add_expense(
        client, auth_header, 100, prev_monday + timedelta(days=2),
        description="Taxi", category_id=transport_id,
    )

    r = client.get(
        f"/insights/weekly-digest?week_start={monday.isoformat()}",
        headers=auth_header,
    )
    assert r.status_code == 200
    payload = r.get_json()
    assert payload["week_start"] == monday.isoformat()
    assert payload["week_end"] == (monday + timedelta(days=6)).isoformat()
    assert payload["total_income"] == 1000
    assert payload["total_expenses"] == 250
    assert payload["previous_week"]["total_expenses"] == 200
    assert payload["week_over_week_change"] == 50
    assert payload["week_over_week_change_pct"] == 25.0
    assert payload["net_flow"] == 750
    assert payload["savings_rate_pct"] == 75.0

    breakdown = {item["category"]: item for item in payload["category_breakdown"]}
    assert breakdown["Food"]["amount"] == 200
    assert breakdown["Food"]["previous_amount"] == 100
    assert breakdown["Food"]["change_pct"] == 100.0
    assert breakdown["Food"]["pct_of_spending"] == 80.0
    assert payload["category_breakdown"][0]["category"] == "Food"

    tuesday = payload["daily_breakdown"][1]
    assert tuesday["date"] == (monday + timedelta(days=1)).isoformat()
    assert tuesday["amount"] == 200
    assert payload["top_expenses"][0]["amount"] == 200
    assert payload["trends"]["top_category"] == "Food"
    assert payload["trends"]["spending_direction"] == "up"
    assert any("Food" in text for text in payload["insights"])
    assert any("25.0%" in text for text in payload["insights"])

    # The /digest/weekly alias serves the same payload shape.
    alias = client.get("/digest/weekly", headers=auth_header)
    assert alias.status_code == 200
    assert alias.get_json()["total_expenses"] == 250


def test_weekly_digest_currency_filter(client, auth_header):
    monday = _monday()
    _add_expense(
        client, auth_header, 999, monday + timedelta(days=1),
        description="Euro spend", currency="EUR",
    )

    default = client.get("/insights/weekly-digest", headers=auth_header)
    assert default.status_code == 200
    assert default.get_json()["currency"] == "INR"
    assert default.get_json()["total_expenses"] == 0

    euro = client.get(
        "/insights/weekly-digest?currency=EUR", headers=auth_header
    )
    assert euro.status_code == 200
    assert euro.get_json()["currency"] == "EUR"
    assert euro.get_json()["total_expenses"] == 999


def test_weekly_digest_week_normalization_and_invalid(client, auth_header):
    monday = _monday()
    wednesday = monday + timedelta(days=2)
    r = client.get(
        f"/insights/weekly-digest?week_start={wednesday.isoformat()}",
        headers=auth_header,
    )
    assert r.status_code == 200
    assert r.get_json()["week_start"] == monday.isoformat()

    bad = client.get(
        "/insights/weekly-digest?week_start=not-a-date", headers=auth_header
    )
    assert bad.status_code == 400


def test_weekly_digest_isolated_per_user(client, auth_header):
    monday = _monday()
    other = _register_second_user(client)
    _add_expense(
        client, other, 500, monday, description="Someone else's spend"
    )
    _add_expense(client, auth_header, 10, monday, description="Mine")

    r = client.get("/insights/weekly-digest", headers=auth_header)
    assert r.status_code == 200
    assert r.get_json()["total_expenses"] == 10


def test_weekly_digest_includes_upcoming_bills(client, auth_header):
    monday = _monday()
    r = client.post(
        "/bills",
        json={
            "name": "Rent",
            "amount": 1200,
            "next_due_date": (monday + timedelta(days=3)).isoformat(),
            "cadence": "MONTHLY",
        },
        headers=auth_header,
    )
    assert r.status_code == 201

    r = client.get("/insights/weekly-digest", headers=auth_header)
    assert r.status_code == 200
    bills = r.get_json()["upcoming_bills"]
    assert len(bills) == 1
    assert bills[0]["name"] == "Rent"
    assert bills[0]["amount"] == 1200
