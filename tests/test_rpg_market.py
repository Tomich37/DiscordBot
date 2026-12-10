import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import disnake

from app.modules.cogs.rpg_commands import RpgCommands
from app.modules.rpg_game import ITEMS, SHOP, RpgError, new_player, set_loot_filter
from app.modules.rpg_market import (
    MARKET_PRICES,
    ROTATION_SECONDS,
    MarketLauncher,
    MarketView,
    _equipment_comparison,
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

    def test_comparison_counts_every_item_displaced_by_two_handed_gear(self):
        self.player["equipment"] = {"weapon": "sling", "offhand": "tide_shield"}
        text = _equipment_comparison(self.player, "tideblade")
        self.assertIn("Обе руки", text)
        self.assertIn("Праща ловчего", text)
        self.assertIn("Щит берегового дозора", text)
        self.assertIn("Защита -2, Сила +5, Смекалка -1, Оберег -2, Выносливость -2, Удача -2", text)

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
    async def test_shop_select_previews_item_then_confirmation_purchases_once(self):
        guild_id, author_id = 12, 14
        player = new_player("Мира", "scout")
        player["equipment"]["weapon"] = "spear"
        cog = RpgCommands(SimpleNamespace(async_db=SimpleNamespace(session_factory=None)))
        cog.storage = SimpleNamespace(
            get=AsyncMock(side_effect=lambda *_: deepcopy(player)),
            mutate=AsyncMock(side_effect=lambda guild, user, operation: operation(player)),
        )
        inter = SimpleNamespace(
            id=16, guild_id=guild_id, author=SimpleNamespace(id=author_id), bot=SimpleNamespace(logger=Mock()),
            send=AsyncMock(), response=SimpleNamespace(defer=AsyncMock()), edit_original_response=AsyncMock(),
        )
        await RpgCommands.rpg_shop.callback(cog, inter)
        reply = inter.send.await_args.kwargs
        self.assertTrue(reply["ephemeral"])
        catalog = inter.send.await_args.args[0]
        for key in SHOP:
            self.assertIn(f"**{ITEMS[key].name}**", catalog)
        self.assertIn("Основная рука · Удача +2, Смекалка +3", catalog)
        self.assertIn("Сейчас: Копьё дозорного (Выносливость +2, Сила +3)", catalog)
        self.assertIn("Если надеть: Сила -3, Смекалка +3, Выносливость -2, Удача +2", catalog)
        self.assertIn("характеристики не изменятся", catalog)
        self.assertLess(len(catalog), 2000)
        view = reply["view"]
        picker = next(item for item in view.children if isinstance(item, disnake.ui.StringSelect))
        self.assertEqual({option.label for option in picker.options}, {f"{ITEMS[key].name} · {ITEMS[key].value} мон." for key in SHOP})
        self.assertEqual(next(option.description for option in picker.options if option.value == "coat"), "Корпус · Защита +2, Выносливость +3")
        inter.values = ["salve"]
        await picker.callback(inter)
        cog.storage.mutate.assert_not_awaited()
        preview = inter.edit_original_response.await_args.kwargs
        self.assertIn("восстанавливает до 10 здоровья", preview["content"])
        buy = next(button for button in preview["view"].children if getattr(button, "label", None) == "Купить: Полевая мазь · 8 мон.")
        await buy.callback(inter)
        self.assertEqual(player["inventory"]["salve"], 2)
        self.assertIn("Монеты: **6**", inter.edit_original_response.await_args.kwargs["content"])
        await buy.callback(inter)
        cog.storage.mutate.assert_awaited_once()
        fresh = inter.edit_original_response.await_args.kwargs["view"]
        retry = next(button for button in fresh.children if getattr(button, "label", None) == buy.label)
        await retry.callback(inter)
        self.assertEqual(player["inventory"]["salve"], 2)
        self.assertEqual(player["coins"], 6)
        self.assertIn("Для покупки нужно 8 монет", inter.edit_original_response.await_args.kwargs["content"])

    async def test_old_panel_does_not_spend_coins_at_rotation_boundary(self):
        guild_id, author_id, rotation = 12, 14, 2
        player = new_player("Мира", "scout")
        player["coins"] = 100
        initial = deepcopy(player)
        storage = SimpleNamespace(
            get=AsyncMock(return_value=deepcopy(player)),
            mutate=AsyncMock(side_effect=lambda guild, user, operation: operation(player)),
        )
        launcher = MarketLauncher(storage, guild_id, author_id, player)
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
