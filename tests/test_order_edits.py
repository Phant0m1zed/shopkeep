import copy
import unittest
from unittest.mock import MagicMock, patch

from shop import bot


PHONE = "+923000000003"
ORDER_ID = 17


def product(sku, name, price, stock):
    return {
        "sku": sku,
        "name": name,
        "unit": "kg",
        "price": price,
        "today_price": price,
        "daily_price": None,
        "bulk_min": None,
        "bulk_price": None,
        "piece_price": None,
        "stock": stock,
    }


def line(line_id, sku, name, qty, price):
    return {
        "id": line_id,
        "sku": sku,
        "name": name,
        "qty": qty,
        "unit": "kg",
        "sell_as": "unit",
        "pieces": None,
        "unit_price": price,
        "amount": qty * price,
        "display": f"{qty:g} kg",
    }


def order(lines, payment="cash", status="new", version=1):
    return {
        "id": ORDER_ID,
        "phone": PHONE,
        "lines": copy.deepcopy(lines),
        "total": sum(item["amount"] for item in lines),
        "payment": payment,
        "delivery": "today",
        "stock_applied": True,
        "status": status,
        "version": version,
    }


def transaction_cursor(fetch_values):
    cursor = MagicMock()
    cursor.execute.return_value = cursor
    cursor.fetchone.side_effect = fetch_values
    transaction = MagicMock()
    transaction.__enter__.return_value = cursor
    transaction.__exit__.return_value = False
    return transaction, cursor


class OrderEditTests(unittest.TestCase):
    def setUp(self):
        self.edit = {
            "action": "set_quantity",
            "item": "rice",
            "item_en": "rice",
            "quantity": 2,
            "quantity_raw": "2",
            "unit": "kg",
        }
        self.match_one = {"status": "ok", "sku": "RICE-1", "candidates": ["RICE-1"]}
        self.rice = product("RICE-1", "Basmati rice", 60, 9)

    def test_credit_limit_edit_waits_for_owner_without_writing(self):
        current = order([line("rice-line", "RICE-1", "Basmati rice", 1, 60)], payment="credit")
        transaction, cursor = transaction_cursor([
            {"version": 1, "status": "new"},
            {"credit_limit": 100, "balance": 90},
        ])
        decision_args = []
        state_args = []

        with patch.object(bot, "get_order", return_value=current), \
                patch.object(bot.E, "products", return_value=[self.rice]), \
                patch.object(bot.E, "match", return_value=self.match_one), \
                patch.object(bot.db, "conn", return_value=transaction), \
                patch.object(bot, "decision", side_effect=lambda *args: decision_args.append(args)), \
                patch.object(bot, "set_state", side_effect=lambda *args: state_args.append(args)), \
                patch.object(bot, "say", side_effect=lambda phone, text, oid=None: text), \
                patch.object(bot, "trace") as trace, \
                patch.object(bot.E, "stock_delta") as stock_delta, \
                patch.object(bot.E, "ledger_entry") as ledger_entry:
            replies = bot.apply_edits(ORDER_ID, [self.edit], mid=23)

        self.assertIn("approval", replies[0].lower())
        self.assertIn("pehle jaise", replies[0].lower())
        self.assertEqual(decision_args[0][0], "credit_limit")
        self.assertEqual(decision_args[0][4]["operation"], "edit")
        self.assertEqual(state_args[0][1]["pending"]["type"], "awaiting_owner")
        self.assertEqual(cursor.execute.call_count, 2)
        self.assertTrue(all(not call.args[0].lstrip().upper().startswith(("UPDATE", "INSERT"))
                            for call in cursor.execute.call_args_list))
        stock_delta.assert_not_called()
        ledger_entry.assert_not_called()
        trace.assert_not_called()

    def test_owner_approval_routes_credit_edit_with_approval_flag(self):
        edit_payload = {"operation": "edit", "edits": [self.edit], "version": 1}
        decision = {
            "id": 31,
            "kind": "credit_limit",
            "phone": PHONE,
            "order_id": ORDER_ID,
            "status": "open",
            "payload": edit_payload,
        }
        current = order([line("rice-line", "RICE-1", "Basmati rice", 1, 60)], payment="credit")
        with patch.object(bot.db, "one", return_value=decision), \
                patch.object(bot, "get_order", return_value=current), \
                patch.object(bot, "set_state") as set_state, \
                patch.object(bot, "apply_edits", return_value=["updated"]) as apply_edits, \
                patch.object(bot.db, "run"):
            result = bot.owner_resolve(31, "approve")

        self.assertEqual(result["messages"], ["updated"])
        apply_edits.assert_called_once_with(ORDER_ID, [self.edit], owner_approved=True, expected_version=1)
        set_state.assert_called_once_with(PHONE, {})

    def test_owner_approved_credit_edit_updates_stock_and_ledger(self):
        current = order([line("rice-line", "RICE-1", "Basmati rice", 1, 60)], payment="credit")
        transaction, cursor = transaction_cursor([{"version": 1, "status": "new"}])
        with patch.object(bot, "get_order", return_value=current), \
                patch.object(bot.E, "products", return_value=[self.rice]), \
                patch.object(bot.E, "match", return_value=self.match_one), \
                patch.object(bot.db, "conn", return_value=transaction), \
                patch.object(bot, "say", side_effect=lambda phone, text, oid=None: text), \
                patch.object(bot, "trace"), \
                patch.object(bot, "whatsapp_text", return_value="updated"), \
                patch.object(bot.whatsapp, "queue_receipt"), \
                patch.object(bot.E, "stock_delta") as stock_delta, \
                patch.object(bot.E, "ledger_entry") as ledger_entry:
            replies = bot.apply_edits(ORDER_ID, [self.edit], owner_approved=True)

        self.assertEqual(replies, ["updated"])
        stock_delta.assert_called_once()
        ledger_entry.assert_called_once()
        self.assertEqual(ledger_entry.call_args.args[5], 60)
        self.assertEqual(cursor.execute.call_count, 3)

    def test_ambiguous_rice_edit_asks_then_changes_only_selected_line(self):
        lines = [
            line("basmati-line", "RICE-1", "Basmati rice", 1, 60),
            line("sella-line", "RICE-2", "Sella rice", 2, 50),
        ]
        current = order(lines)
        products = [self.rice, product("RICE-2", "Sella rice", 50, 8)]
        ambiguous_match = {"status": "ambiguous", "sku": None, "candidates": ["RICE-1", "RICE-2"]}
        issue = {}
        stock_delta = MagicMock()
        transaction, cursor = transaction_cursor([{"version": 1, "status": "new"}])

        with patch.object(bot, "get_order", return_value=current), \
                patch.object(bot.E, "products", return_value=products), \
                patch.object(bot.E, "match", return_value=ambiguous_match), \
                patch.object(bot, "get_state", return_value={}), \
                patch.object(bot, "ask",
                             side_effect=lambda phone, state, pending, mid=None:
                             issue.update(pending) or [pending["question"]]) as ask, \
                patch.object(bot.db, "conn") as connection_factory, \
                patch.object(bot.E, "stock_delta", stock_delta):
            first_reply = bot.apply_edits(ORDER_ID, [self.edit], mid=24)

        self.assertIn("Basmati rice", first_reply[0])
        self.assertIn("Sella rice", first_reply[0])
        ask.assert_called_once()
        connection_factory.assert_not_called()
        self.assertEqual(bot.parse_answer(issue, "2"), {"choice": 1})

        transaction, cursor = transaction_cursor([{"version": 1, "status": "new"}])
        with patch.object(bot, "get_order", return_value=current), \
                patch.object(bot.E, "products", return_value=products), \
                patch.object(bot.E, "match", return_value=ambiguous_match), \
                patch.object(bot.db, "one", return_value=current), \
                patch.object(bot.db, "conn", return_value=transaction), \
                patch.object(bot, "set_state"), \
                patch.object(bot, "say", side_effect=lambda phone, text, oid=None: text), \
                patch.object(bot, "trace"), \
                patch.object(bot, "whatsapp_text", return_value="updated"), \
                patch.object(bot.whatsapp, "queue_receipt"), \
                patch.object(bot.E, "stock_delta", stock_delta), \
                patch.object(bot.E, "ledger_entry"):
            replies = bot.resolve(PHONE, {}, {"order_id": ORDER_ID, "pending": issue},
                                  issue, {"choice": 1}, mid=25)

        self.assertEqual(replies[0], "updated")
        updated_lines = stock_delta.call_args.args[3]
        basmati, sella = updated_lines
        self.assertEqual((basmati["qty"], basmati["amount"], basmati["changed"]), (1, 60, False))
        self.assertEqual((sella["qty"], sella["amount"], sella["changed"]), (2, 100, True))
        self.assertEqual(cursor.execute.call_count, 3)

    def test_ambiguous_match_counts_as_edit_of_existing_order(self):
        current = order([
            line("basmati-line", "RICE-1", "Basmati rice", 1, 60),
            line("sella-line", "RICE-2", "Sella rice", 2, 50),
        ])
        with patch.object(bot.db, "one", return_value=current), \
                patch.object(bot.E, "match", return_value={
                    "status": "ambiguous", "sku": None, "candidates": ["RICE-1", "RICE-2"]
                }):
            self.assertTrue(bot.edits_touch_open_order(PHONE, [self.edit]))


if __name__ == "__main__":
    unittest.main()
