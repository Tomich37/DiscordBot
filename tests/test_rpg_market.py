import unittest
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

import disnake

from app.modules.cogs.rpg_commands import RpgCommands
from app.modules.rpg_game import ITEMS, SHOP_BASICS, RpgError, equipment_bonus_text, new_player, set_loot_filter
from app.modules.rpg_market import (
    MARKET_PRICES,
    _equipment_comparison,
    buy_market_item,
    buy_shop_item,
    daily_shop_goods,
    market_goods,
    merchant_offer,
    open_shop,
    shop_day,
)


_BEFORE_SHOP_REFRESH = datetime(2026, 12, 12, 23, 59, tzinfo=ZoneInfo("Asia/Tomsk")).timestamp()
_SHOP_REFRESH = _BEFORE_SHOP_REFRESH + 60


class MarketTests(unittest.TestCase):
    def setUp(self):
        self.guild_id = 12
        self.ends_at = 900
        self.now = 300
        self.player = new_player("Мира", "scout")
        self.player["coins"] = 200
        self.item_key = market_goods(self.guild_id, self.ends_at)[0]

    def test_assortment_is_stable_and_has_a_price_premium(self):
        goods = market_goods(self.guild_id, self.ends_at)
        self.assertEqual(goods, market_goods(self.guild_id, self.ends_at))
        self.assertEqual(len(set(goods)), 3)
        self.assertEqual(len(ITEMS), 36)
        self.assertTrue(all(price > ITEMS[key].value for key, price in MARKET_PRICES.items()))

    def test_comparison_counts_every_item_displaced_by_two_handed_gear(self):
        self.player["equipment"] = {"weapon": "sling", "offhand": "tide_shield"}
        text = _equipment_comparison(self.player, "tideblade")
        self.assertIn("Обе руки", text)
        self.assertIn("Праща ловчего", text)
        self.assertIn("Щит берегового дозора", text)
        self.assertIn("Защита -2, Сила +5, Смекалка -1, Оберег -2, Выносливость -2, Удача -2", text)

    def test_purchase_ignores_filter_and_repeated_purchase_has_no_effect(self):
        set_loot_filter(self.player, [self.item_key])
        buy_market_item(self.player, self.guild_id, self.ends_at, self.item_key, now=self.now)
        self.assertEqual(self.player["inventory"][self.item_key], 1)
        self.assertEqual(self.player["coins"], 200 - MARKET_PRICES[self.item_key])
        before_repeat = deepcopy(self.player)
        with self.assertRaises(RpgError):
            buy_market_item(self.player, self.guild_id, self.ends_at, self.item_key, now=self.now)
        self.assertEqual(self.player, before_repeat)

    def test_stale_offer_or_insufficient_funds_never_mutate_character(self):
        self.player["coins"] = 0
        before_purchase = deepcopy(self.player)
        with self.assertRaisesRegex(RpgError, "торговец уже ушёл"):
            buy_market_item(self.player, self.guild_id, self.ends_at, self.item_key, now=self.ends_at)
        with self.assertRaisesRegex(RpgError, "Для покупки"):
            buy_market_item(self.player, self.guild_id, self.ends_at, self.item_key, now=self.now)
        self.assertEqual(self.player, before_purchase)

    def test_daily_shop_rotates_at_tomsk_midnight_and_only_offers_basic_rarities(self):
        day = shop_day(_SHOP_REFRESH - 1)
        next_day = shop_day(_SHOP_REFRESH)
        current = daily_shop_goods(self.guild_id, day)
        following = daily_shop_goods(self.guild_id, next_day)
        self.assertEqual(str(day), "2026-12-12")
        self.assertEqual(str(next_day), "2026-12-13")
        self.assertEqual(current, daily_shop_goods(self.guild_id, shop_day(_BEFORE_SHOP_REFRESH)))
        self.assertNotEqual(current, daily_shop_goods(self.guild_id + 1, day))
        self.assertEqual({len(current), len(following)}, {3, 4})
        for goods in (current, following):
            self.assertEqual(len(goods), len(set(goods)))
            self.assertEqual({ITEMS[key].rarity for key in goods}, {"common", "uncommon"})
            self.assertTrue(all(ITEMS[key].slot for key in goods))

    def test_shop_only_charges_for_current_offers_and_keeps_basics_available(self):
        day = shop_day(_BEFORE_SHOP_REFRESH)
        today = daily_shop_goods(self.guild_id, day)
        unavailable = deepcopy(self.player)
        with self.assertRaisesRegex(RpgError, "сегодняшнем ассортименте"):
            buy_shop_item(self.player, self.guild_id, day, "tideblade", now=_BEFORE_SHOP_REFRESH)
        with self.assertRaisesRegex(RpgError, "Ассортимент обновился"):
            buy_shop_item(self.player, self.guild_id, day, today[0], now=_SHOP_REFRESH)
        self.assertEqual(self.player, unavailable)

        buy_shop_item(self.player, self.guild_id, day, today[0], now=_BEFORE_SHOP_REFRESH)
        buy_shop_item(self.player, self.guild_id, day, "salve", now=_SHOP_REFRESH)
        self.assertEqual(self.player["inventory"][today[0]], 1)
        self.assertEqual(self.player["inventory"]["salve"], 2)


class MarketPanelTests(unittest.IsolatedAsyncioTestCase):
    async def test_shop_select_previews_item_then_confirmation_purchases_once(self):
        guild_id, author_id = 12, 14
        clock = patch("app.modules.rpg_market.time.time", return_value=_BEFORE_SHOP_REFRESH)
        clock.start()
        self.addCleanup(clock.stop)
        stock = daily_shop_goods(guild_id, shop_day())
        gear = ITEMS[stock[0]]
        player = new_player("Мира", "scout")
        player["equipment"][gear.slot] = stock[0]
        storage = SimpleNamespace(
            get=AsyncMock(side_effect=lambda *_: deepcopy(player)),
            mutate=AsyncMock(side_effect=lambda guild, user, operation: operation(player)),
        )
        inter = SimpleNamespace(
            id=16, guild_id=guild_id, author=SimpleNamespace(id=author_id), bot=SimpleNamespace(logger=Mock()),
            send=AsyncMock(), response=SimpleNamespace(defer=AsyncMock()), edit_original_response=AsyncMock(),
        )
        await open_shop(inter, storage)
        reply = inter.send.await_args.kwargs
        self.assertTrue(reply["ephemeral"])
        catalog = inter.send.await_args.args[0]
        goods = (*SHOP_BASICS, *stock)
        for key in goods:
            self.assertIn(f"**{ITEMS[key].name}**", catalog)
        self.assertIn(f"Сейчас: {gear.name} ({equipment_bonus_text(gear)})", catalog)
        self.assertIn(f"обновление <t:{int(_SHOP_REFRESH)}:R>", catalog)
        self.assertIn("характеристики не изменятся", catalog)
        self.assertLess(len(catalog), 2000)
        view = reply["view"]
        picker = next(item for item in view.children if isinstance(item, disnake.ui.StringSelect))
        self.assertEqual({option.label for option in picker.options}, {f"{ITEMS[key].name} · {ITEMS[key].value} мон." for key in goods})
        self.assertIn(equipment_bonus_text(gear), next(option.description for option in picker.options if option.value == stock[0]))
        inter.values = ["salve"]
        await picker.callback(inter)
        storage.mutate.assert_not_awaited()
        preview = inter.edit_original_response.await_args.kwargs
        self.assertIn("восстанавливает до 10 здоровья", preview["content"])
        buy = next(button for button in preview["view"].children if getattr(button, "label", None) == "Купить: Полевая мазь · 8 мон.")
        await buy.callback(inter)
        self.assertEqual(player["inventory"]["salve"], 2)
        self.assertIn("Монеты: **6**", inter.edit_original_response.await_args.kwargs["content"])
        await buy.callback(inter)
        storage.mutate.assert_awaited_once()
        fresh = inter.edit_original_response.await_args.kwargs["view"]
        retry = next(button for button in fresh.children if getattr(button, "label", None) == buy.label)
        await retry.callback(inter)
        self.assertEqual(player["inventory"]["salve"], 2)
        self.assertEqual(player["coins"], 6)
        self.assertIn("Для покупки нужно 8 монет", inter.edit_original_response.await_args.kwargs["content"])

    async def test_stale_buy_button_refreshes_daily_stock_without_spending_coins(self):
        guild_id, author_id = 12, 14
        player = new_player("Мира", "scout")
        player["coins"] = 100
        storage = SimpleNamespace(
            get=AsyncMock(side_effect=lambda *_: deepcopy(player)),
            mutate=AsyncMock(side_effect=lambda guild, user, operation: operation(player)),
        )
        key = daily_shop_goods(guild_id, shop_day(_BEFORE_SHOP_REFRESH))[0]
        inter = SimpleNamespace(
            id=16, guild_id=guild_id, author=SimpleNamespace(id=author_id), bot=SimpleNamespace(logger=Mock()),
            values=[key], send=AsyncMock(), response=SimpleNamespace(defer=AsyncMock()),
            edit_original_response=AsyncMock(),
        )
        with patch("app.modules.rpg_market.time.time", return_value=_BEFORE_SHOP_REFRESH):
            await open_shop(inter, storage)
            await inter.send.await_args.kwargs["view"].children[0].callback(inter)
        old_view = inter.edit_original_response.await_args.kwargs["view"]
        with patch("app.modules.rpg_market.time.time", return_value=_SHOP_REFRESH):
            await old_view.children[1].callback(inter)
        update = inter.edit_original_response.await_args.kwargs
        self.assertIn("Ассортимент обновился", update["content"])
        self.assertEqual(update["view"].daily_goods, daily_shop_goods(guild_id, shop_day(_SHOP_REFRESH)))
        self.assertIsNone(update["view"].selected)
        self.assertEqual(player["coins"], 100)
        self.assertNotIn(key, player["inventory"])

    async def test_public_offer_serves_each_buyer_privately_and_rejects_expired_clicks(self):
        guild_id, channel_id, message_id, ends_at = 12, 13, 14, 900
        players = {15: new_player("Мира", "scout"), 16: new_player("Игорь", "guardian")}
        for player in players.values():
            player["coins"] = 200
        cog = RpgCommands.__new__(RpgCommands)
        cog.storage = SimpleNamespace(
            get_channel=AsyncMock(return_value=channel_id),
            get_merchant_visit=AsyncMock(return_value=SimpleNamespace(
                ends_at=ends_at, channel_id=channel_id, message_id=message_id,
            )),
            mutate=AsyncMock(side_effect=lambda guild, user, operation: operation(players[user])),
        )
        content, buttons = merchant_offer(guild_id, ends_at)
        key = market_goods(guild_id, ends_at)[0]
        self.assertIn(f"**{ITEMS[key].name}** · {MARKET_PRICES[key]} мон.", content)
        self.assertIn(f"<t:{ends_at}:R>", content)

        async def click(user_id, timestamp, public_message_id=message_id):
            inter = SimpleNamespace(
                id=17, guild_id=guild_id, channel_id=channel_id, author=SimpleNamespace(id=user_id),
                message=SimpleNamespace(id=public_message_id),
                data=SimpleNamespace(custom_id=buttons.children[0].custom_id),
                bot=SimpleNamespace(logger=Mock()), response=SimpleNamespace(defer=AsyncMock()),
                edit_original_response=AsyncMock(),
            )
            with patch("app.modules.rpg_market.time.time", return_value=timestamp):
                await cog.on_button_click(inter)
            inter.response.defer.assert_awaited_once_with(with_message=True, ephemeral=True)
            return inter.edit_original_response.await_args.kwargs["content"]

        self.assertIn("торговец уже ушёл", await click(15, 300, public_message_id=99))
        cog.storage.mutate.assert_not_awaited()
        self.assertIn("Куплено", await click(15, 300))
        self.assertIn("Куплено", await click(16, 300))
        self.assertIn("уже купили", await click(15, 301))
        self.assertIn("торговец уже ушёл", await click(16, ends_at))
        self.assertEqual(cog.storage.mutate.await_count, 3)
        for player in players.values():
            self.assertEqual(player["coins"], 200 - MARKET_PRICES[key])

    async def test_expired_discord_interaction_does_not_attempt_purchase(self):
        cog = RpgCommands.__new__(RpgCommands)
        cog.storage = SimpleNamespace(get_channel=AsyncMock(return_value=None), get_merchant_visit=AsyncMock())
        error = disnake.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            {"code": 10062, "message": "Unknown interaction"},
        )
        inter = SimpleNamespace(
            id=16, guild_id=12, channel_id=13, data=SimpleNamespace(custom_id="rpgmerchant:900:reef_shield"),
            response=SimpleNamespace(defer=AsyncMock(side_effect=error)), bot=SimpleNamespace(logger=Mock()),
        )
        await cog.on_button_click(inter)
        cog.storage.get_merchant_visit.assert_not_awaited()
