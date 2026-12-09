import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import disnake

from app.modules.rpg_game import RpgError, new_player, set_loot_filter
from app.modules.rpg_market import (
    MARKET_PRICES,
    ROTATION_SECONDS,
    MarketLauncher,
    MarketView,
    buy_market_item,
    market_goods,
    market_rotation,
)


class MarketTests(unittest.TestCase):
    def setUp(self):
        self.guild_id = 12
        self.rotation = 2
        self.now = self.rotation * ROTATION_SECONDS
        self.player = new_player("Мира", "scout")
        self.player["coins"] = 100
        self.item_key = market_goods(self.guild_id, self.rotation)[0]

    def test_assortment_is_stable_but_changes_at_boundary(self):
        self.assertEqual(market_rotation(self.now - 0.1), self.rotation - 1)
        self.assertEqual(market_rotation(self.now), self.rotation)
        goods = market_goods(self.guild_id, self.rotation)
        self.assertEqual(goods, market_goods(self.guild_id, self.rotation))
        self.assertNotEqual(goods, market_goods(self.guild_id, self.rotation - 1))
        self.assertEqual(len(goods), len(set(goods)))

    def test_purchase_ignores_filter_and_repeated_purchase_has_no_effect(self):
        set_loot_filter(self.player, [self.item_key])
        buy_market_item(self.player, self.guild_id, self.rotation, self.item_key, now=self.now)
        self.assertEqual(self.player["inventory"][self.item_key], 1)
        self.assertEqual(self.player["coins"], 100 - MARKET_PRICES[self.item_key])
        before_repeat = deepcopy(self.player)
        with self.assertRaises(RpgError):
            buy_market_item(self.player, self.guild_id, self.rotation, self.item_key, now=self.now)
        self.assertEqual(self.player, before_repeat)

    def test_stale_offer_or_insufficient_funds_never_mutate_character(self):
        self.player["coins"] = 0
        before_purchase = deepcopy(self.player)
        with self.assertRaisesRegex(RpgError, "Ассортимент"):
            buy_market_item(self.player, self.guild_id, self.rotation, self.item_key, now=self.now + ROTATION_SECONDS)
        with self.assertRaisesRegex(RpgError, "Для покупки"):
            buy_market_item(self.player, self.guild_id, self.rotation, self.item_key, now=self.now)
        self.assertEqual(self.player, before_purchase)


class MarketPanelTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_panel_does_not_spend_coins_at_rotation_boundary(self):
        guild_id, author_id, rotation = 12, 14, 2
        player = new_player("Мира", "scout")
        player["coins"] = 100
        initial = deepcopy(player)
        storage = SimpleNamespace(
            get=AsyncMock(return_value=deepcopy(player)),
            mutate=AsyncMock(side_effect=lambda guild, user, operation: operation(player)),
        )
        launcher = MarketLauncher(storage, guild_id, author_id)
        inter = SimpleNamespace(
            id=16,
            guild_id=guild_id,
            author=SimpleNamespace(id=author_id),
            bot=SimpleNamespace(logger=Mock()),
            response=SimpleNamespace(defer=AsyncMock()),
            edit_original_response=AsyncMock(),
        )
        with patch("app.modules.rpg_market.time.time", return_value=rotation * ROTATION_SECONDS):
            await launcher.show_market.callback(inter)
        view = inter.edit_original_response.await_args.kwargs["view"]
        self.assertIsInstance(view, MarketView)
        inter.response.defer.assert_awaited_once_with(with_message=True, ephemeral=True)

        with patch("app.modules.rpg_market.time.time", return_value=(rotation + 1) * ROTATION_SECONDS):
            await view.children[0].callback(inter)
        self.assertIsNone(inter.edit_original_response.await_args.kwargs["view"])
        self.assertTrue(view.is_finished())
        self.assertEqual(player, initial)

    async def test_expired_discord_interaction_does_not_attempt_purchase(self):
        storage = SimpleNamespace(mutate=AsyncMock())
        view = MarketView(storage, 12, 14, 2, set())
        error = disnake.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            {"code": 10062, "message": "Unknown interaction"},
        )
        inter = SimpleNamespace(
            id=16,
            response=SimpleNamespace(defer=AsyncMock(side_effect=error)),
            bot=SimpleNamespace(logger=Mock()),
        )
        await view.children[0].callback(inter)
        storage.mutate.assert_not_awaited()
