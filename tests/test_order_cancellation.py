from datetime import datetime, timedelta

import pytest

import main
import storage
from orders import (build_order_report, cancel_order, change_order_status, find_order_by_id,
                    load_orders, save_orders, validate_order_cancellation,)

START = datetime(2026, 12, 1, 10, 0)

def make_order(status="NEW", method="CARD"):
    return {
        "id": "ORD-0001",
        "customer_id": "CUS-001",
        "status": status,
        "created_at": START.isoformat(),
        "payment_method": method,
        "delivery_method": "COURIER",
        "items": [{"product_id": "PRD-001", "quantity": 2, "unit_price": 10}],
        "total": 20,
    }

@pytest.mark.parametrize("status,seconds", [
    ("NEW", 10 * 86400), ("PROCESSING", 899), ("PROCESSING", 900),
    ("PAID", 1799), ("PAID", 1800),
])
def test_allowed_cancellation(status, seconds):
    order = make_order(status)
    cancel_order(order, START + timedelta(seconds=seconds))
    assert order == {**make_order(status), "status": "CANCELLED"}

@pytest.mark.parametrize("status,seconds,reason", [
    ("PROCESSING", 901, "15 minut"), ("PAID", 1801, "30 minut"),
    ("SHIPPED", 0, "SHIPPED"), ("DELIVERED", 0, "DELIVERED"),
    ("CANCELLED", 0, "już anulowane"),
])
def test_refusal_preserves_order(status, seconds, reason):
    order = make_order(status)
    with pytest.raises(ValueError, match=reason):
        cancel_order(order, START + timedelta(seconds=seconds))
    assert order == make_order(status)

@pytest.mark.parametrize("stamp", [None, "zła data"])
def test_invalid_or_missing_created_at(stamp):
    order = make_order("PAID")
    if stamp is None:
        del order["created_at"]
    else:
        order["created_at"] = stamp
    with pytest.raises(ValueError, match="daty utworzenia"):
        validate_order_cancellation(order, START)

def test_standard_status_change_still_works():
    order = make_order("DELIVERED")
    change_order_status(order, "NEW")
    assert order["status"] == "NEW"

@pytest.fixture
def test_file(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DATA_DIRECTORY", tmp_path)
    monkeypatch.setattr(main, "get_current_datetime", lambda: START)
    save_orders([make_order("PAID", "TRANSFER")])
    return tmp_path / "orders.json"

def enter_answers(monkeypatch, *answers):
    replies = iter(answers)
    monkeypatch.setattr("builtins.input", lambda prompt: next(replies))

@pytest.mark.parametrize("answers, message", [
    (("35",), "format ID"),
    (("ORD-9999",), "Nie znaleziono"),
    (("ORD-0001", "nie"), "Zrezygnowano"),
    (("ORD-0001", ""), "Zrezygnowano"),
])

def test_no_save_on_refusal_or_resignation(test_file, monkeypatch, capsys, answers, message):
    original = test_file.read_bytes()
    monkeypatch.setattr(main, "save_orders", lambda orders: pytest.fail("Nieoczekiwany zapis"))
    enter_answers(monkeypatch, *answers)
    main.handle_order_cancellation()
    assert message in capsys.readouterr().out
    assert test_file.read_bytes() == original

@pytest.mark.parametrize("status, method, refund", [
    ("PAID", "TRANSFER", "Wykonaj ręczny zwrot"),
    ("NEW", "TRANSFER", "Jeśli przelew wpłynął"),
    ("PROCESSING", "TRANSFER", "Jeśli przelew wpłynął"),
    ("PAID", "CARD", None),
    ("NEW", "CARD", None),
    ("NEW", "CASH_ON_DELIVERY", None),
])

def test_menu_save_search_and_report(test_file, monkeypatch, capsys, status, method, refund):
    order = make_order(status, method)
    other = {**make_order(), "id": "ORD-0002"}
    save_orders([order, other])
    enter_answers(monkeypatch, "6", "ord-0001", "tak", "0")
    main.main()
    output = capsys.readouterr().out
    assert "6. Anuluj zamówienie" in output
    assert "Anulowano zamówienie ORD-0001" in output
    if refund:
        assert refund in output
    else:
        assert "ręczny zwrot" not in output
    saved = load_orders()
    assert find_order_by_id(saved, order["id"]) == {**order, "status": "CANCELLED"}
    assert saved[1] == other
    report = build_order_report(saved)
    assert report["status_counts"]["CANCELLED"] == 1
    assert report["order_count"] == 2
    assert report["total_value"] == 40
    enter_answers(monkeypatch, "ORD-0001")
    main.handle_order_cancellation()
    assert "już anulowane" in capsys.readouterr().out
    assert load_orders() == saved

def test_limit_expires_before_confirmation(test_file, monkeypatch, capsys):
    original = test_file.read_bytes()
    times = iter([START + timedelta(minutes=30), START + timedelta(minutes=30, seconds=1)])
    monkeypatch.setattr(main, "get_current_datetime", lambda: next(times))
    enter_answers(monkeypatch, "ORD-0001", "TAK")
    main.handle_order_cancellation()
    assert "30 minut" in capsys.readouterr().out
    assert test_file.read_bytes() == original


def test_order_shipped_while_waiting_for_confirmation(monkeypatch, capsys):
    paid = make_order("PAID")
    shipped = make_order("SHIPPED")
    snapshots = iter([[paid], [shipped]])
    monkeypatch.setattr(main, "load_orders", lambda: next(snapshots))
    monkeypatch.setattr(main, "get_current_datetime", lambda: START)
    monkeypatch.setattr(main, "save_orders", lambda orders: pytest.fail("Nieoczekiwany zapis"))
    enter_answers(monkeypatch, "ORD-0001", "TAK")

    main.handle_order_cancellation()

    output = capsys.readouterr().out
    assert "SHIPPED" in output
    assert "Anulowano zamówienie" not in output
    assert paid == make_order("PAID")
    assert shipped == make_order("SHIPPED")


def test_save_error_in_menu(test_file, monkeypatch, capsys):
    def fail_save(orders):
        raise RuntimeError("Nie można zapisać zamówień.")

    original = test_file.read_bytes()
    monkeypatch.setattr(main, "save_orders", fail_save)
    enter_answers(monkeypatch, "6", "ORD-0001", "TAK", "0")
    main.main()
    output = capsys.readouterr().out
    assert "Nie można zapisać zamówień" in output
    assert "Anulowano zamówienie" not in output
    assert "ręczny zwrot" not in output
    assert test_file.read_bytes() == original