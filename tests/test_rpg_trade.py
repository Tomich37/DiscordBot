import asyncio
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.modules.rpg_game import RpgError
from app.modules.rpg_trade import Trade, TradeView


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
