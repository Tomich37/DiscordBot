import asyncio
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import disnake

from app.modules.rpg_game import RpgError
from app.modules.rpg_trade import MAX_TRADE_PRICE, Trade, TradeView


class RpgTradeTests(unittest.TestCase):
    def setUp(self):
        self.trade = Trade(1, 2, "copper", "salve", 2, 1)
        self.players = {1: {"inventory": {"copper": 3}}, 2: {"inventory": {"salve": 1}}}

    def test_moves_both_items_and_removes_empty_stack(self):
        result = self.trade.exchange(self.players)
        self.assertIn("Обмен завершён", result)
        self.assertEqual(self.players[1]["inventory"], {"copper": 1, "salve": 1})
        self.assertEqual(self.players[2]["inventory"], {"copper": 2})

    def test_rechecks_availability_of_both_items_before_moving(self):
        self.players[2]["inventory"].clear()
        initial = deepcopy(self.players)
        with self.assertRaises(RpgError):
            self.trade.exchange(self.players)
        self.assertEqual(self.players, initial)

    def test_paid_sale_uses_total_price_and_keeps_item_despite_loot_filter(self):
        sale = Trade(1, 2, "copper", None, 2, 1, price=17)
        self.players[1]["coins"] = 4
        self.players[2].update(coins=17, loot_filter=["copper"])
        self.assertIn("Цена за всю партию:** 17", sale.describe())

        result = sale.exchange(self.players)

        self.assertIn("Продажа завершена", result)
        self.assertEqual(self.players[1]["coins"], 21)
        self.assertEqual(self.players[2]["coins"], 0)
        self.assertEqual(self.players[1]["inventory"], {"copper": 1})
        self.assertEqual(self.players[2]["inventory"], {"salve": 1, "copper": 2})

    def test_paid_sale_rechecks_stock_and_balance_without_partial_changes(self):
        sale = Trade(1, 2, "copper", None, 2, 1, price=17)
        self.players[1]["coins"] = 4
        self.players[2]["coins"] = 16
        initial = deepcopy(self.players)
        with self.assertRaisesRegex(RpgError, "недостаточно монет"):
            sale.exchange(self.players)
        self.assertEqual(self.players, initial)

        self.players[2]["coins"] = 17
        self.players[1]["inventory"]["copper"] = 1
        initial = deepcopy(self.players)
        with self.assertRaisesRegex(RpgError, "нет нужного количества"):
            sale.exchange(self.players)
        self.assertEqual(self.players, initial)

    def test_request_or_price_required_and_price_limits_apply(self):
        for request, request_quantity, price in (
            (None, 1, None),
            ("salve", 1, 20),
            (None, 1, 0),
            (None, 1, MAX_TRADE_PRICE + 1),
            (None, 1, True),
            (None, 2, 1),
        ):
            with self.subTest(request=request, request_quantity=request_quantity, price=price):
                with self.assertRaises(RpgError):
                    Trade(1, 2, "copper", request, 1, request_quantity, price)


class RpgTradeViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_recipient_can_commit_once_with_two_clicks(self):
        async def exchange(*_args):
            await asyncio.sleep(0)
            return "Обмен завершён."

        def interaction(user_id):
            return SimpleNamespace(
                author=SimpleNamespace(id=user_id),
                response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                message=SimpleNamespace(edit=AsyncMock()),
                edit_original_response=AsyncMock(),
            )

        storage = SimpleNamespace(mutate_party=AsyncMock(side_effect=exchange))
        view = TradeView(storage, 10, Trade(1, 2, "copper", "salve", 2, 1))
        outsider = interaction(3)
        await view.accept.callback(outsider)
        outsider.response.send_message.assert_awaited_once()
        storage.mutate_party.assert_not_awaited()

        first, second = interaction(2), interaction(2)
        await asyncio.gather(view.accept.callback(first), view.accept.callback(second))
        storage.mutate_party.assert_awaited_once()
        self.assertTrue(view.closed)

    async def test_purchase_without_discord_ack_does_not_run_transaction(self):
        error = disnake.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            {"code": 10062, "message": "Unknown interaction"},
        )
        interaction = SimpleNamespace(
            id=3,
            author=SimpleNamespace(id=2),
            response=SimpleNamespace(defer=AsyncMock(side_effect=error)),
        )
        storage = SimpleNamespace(mutate_party=AsyncMock())
        view = TradeView(storage, 10, Trade(1, 2, "copper", None, 2, 1, price=17))
        self.assertEqual(view.accept.label, "Подтвердить покупку")

        await view.accept.callback(interaction)

        storage.mutate_party.assert_not_awaited()
        self.assertFalse(view.closed)
