import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker

from app.modules.alchemy_connect import RpgGuildSettings, RpgMerchantVisit, RpgPlayer
from app.modules.rpg_coin_transfer import transfer_coins
from app.modules.rpg_expedition_game import expedition_action, expedition_panel
from app.modules.rpg_game import RpgError, act, new_player, set_loot_filter
from app.modules.rpg_market import MARKET_PRICES, buy_market_item, market_goods
from app.modules.rpg_solo_game import JOURNEY_KEY, journey_action, open_journey
from app.modules.rpg_storage import RpgStorage
from app.modules.rpg_trade import Trade


class RpgStorageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Проверяем сохранение и откат на отдельной БД без драйвера aiosqlite.
        self.engine = create_engine("sqlite:///:memory:")
        RpgPlayer.__table__.create(self.engine)
        RpgGuildSettings.__table__.create(self.engine)
        RpgMerchantVisit.__table__.create(self.engine)
        self.session = sessionmaker(self.engine)
        self.storage = RpgStorage(SimpleNamespace(session_factory=self._session))
        self.addCleanup(self.engine.dispose)

    @asynccontextmanager
    async def _session(self):
        def as_async_context(factory):
            @asynccontextmanager
            async def begin():
                with factory():
                    yield

            return begin

        with self.session() as session:
            yield SimpleNamespace(
                add=session.add,
                begin=as_async_context(session.begin),
                begin_nested=as_async_context(session.begin_nested),
                flush=AsyncMock(side_effect=session.flush),
                get=AsyncMock(side_effect=session.get),
                merge=AsyncMock(side_effect=session.merge),
                scalars=AsyncMock(side_effect=session.scalars),
                execute=AsyncMock(side_effect=self._execute(session)),
            )

    def _execute(self, session):
        def execute(query):
            self.postgresql_query = str(query.compile(dialect=postgresql.dialect()))
            return session.execute(query)

        return execute

    async def test_creation_is_unique_per_guild_and_preserves_original(self):
        self.assertTrue(await self.storage.create(1, 2, {"coins": 1}))
        self.assertFalse(await self.storage.create(1, 2, {"coins": 9}))
        self.assertTrue(await self.storage.create(3, 2, {"coins": 2}))
        self.assertEqual(await self.storage.get(1, 2), {"coins": 1})
        self.assertEqual(await self.storage.get(3, 2), {"coins": 2})

    async def test_rpg_channel_saved_replaced_and_reset_per_guild(self):
        self.assertIsNone(await self.storage.get_channel(1))
        await self.storage.set_channel(1, 200)
        await self.storage.set_channel(2, 300)
        reopened = RpgStorage(SimpleNamespace(session_factory=self._session))
        self.assertEqual(await reopened.get_channel(1), 200)
        await reopened.set_channel(1, 201)
        self.assertEqual(await self.storage.get_channel(1), 201)
        await reopened.set_channel(1, None)
        self.assertIsNone(await self.storage.get_channel(1))
        self.assertEqual(await self.storage.get_channel(2), 300)

    async def test_solo_enemy_and_hero_persist_between_turns(self):
        rng = SimpleNamespace(choice=lambda routes: routes[2], randint=lambda *_: 8)
        await self.storage.create(1, 2, new_player("Мира", "scout"))
        await self.storage.mutate(1, 2, lambda hero: open_journey(hero, "easy", now=1000, rng=rng))
        token = (await self.storage.get(1, 2))[JOURNEY_KEY]["token"]
        await self.storage.mutate(1, 2, lambda hero: journey_action(hero, "wit", token, now=1001, rng=rng))

        reopened = RpgStorage(SimpleNamespace(session_factory=self._session))
        player = await reopened.get(1, 2)
        self.assertEqual(player[JOURNEY_KEY]["round"], 2)
        self.assertGreater(player[JOURNEY_KEY]["enemy_hp"], 0)
        self.assertNotEqual(player[JOURNEY_KEY]["token"], token)
        with self.assertRaises(RpgError):
            await reopened.mutate(1, 2, lambda hero: journey_action(hero, "wit", token, now=1002, rng=rng))
        self.assertEqual(await reopened.get(1, 2), player)

    async def test_nested_inventory_is_saved(self):
        await self.storage.create(1, 2, {"inventory": {"pod": 1}})

        def reward(player):
            player["inventory"]["pod"] += 1
            return "Предмет получен."

        self.assertEqual(await self.storage.mutate(1, 2, reward), "Предмет получен.")
        self.assertEqual(await self.storage.get(1, 2), {"inventory": {"pod": 2}})

    async def test_resumed_expedition_provides_material_for_crafting_once(self):
        await self.storage.create(1, 2, new_player("Мира", "scout"))

        async def use(storage, action, token=None):
            return await storage.mutate(
                1, 2, lambda player: expedition_action(player, action, expected_token=token, now=1000)
            )

        await use(self.storage, "open")
        for action in ("up", "gather"):
            token = expedition_panel(await self.storage.get(1, 2))["token"]
            await use(self.storage, action, token)

        # Новый экземпляр читает сохранённые клетку и добычу из той же базы.
        storage = RpgStorage(SimpleNamespace(session_factory=self._session))
        token = expedition_panel(await storage.get(1, 2))["token"]
        await use(storage, "open")
        self.assertEqual(expedition_panel(await storage.get(1, 2))["token"], token)
        self.assertNotIn("glowleaf", (await storage.get(1, 2))["inventory"])
        for action in ("right", "gather", "return"):
            token = expedition_panel(await storage.get(1, 2))["token"]
            await use(storage, action, token)

        with self.assertRaises(RpgError):
            await use(storage, "return", token)
        self.assertEqual((await storage.get(1, 2))["inventory"]["glowleaf"], 2)

        await storage.mutate(1, 2, lambda player: act(player, "craft", "salve"))
        inventory = (await storage.get(1, 2))["inventory"]
        self.assertNotIn("glowleaf", inventory)
        self.assertEqual(inventory["salve"], 2)

    async def test_batch_open_rejects_insufficient_chests_before_consuming_any(self):
        hero = new_player("Мира", "scout")
        hero["inventory"]["cache"] = 2
        await self.storage.create(1, 2, hero)

        with self.assertRaises(RpgError):
            await self.storage.mutate(1, 2, lambda player: act(player, "chest", "normal", quantity=3))
        self.assertEqual(await self.storage.get(1, 2), hero)

        await self.storage.mutate(1, 2, lambda player: act(player, "chest", "normal", quantity=2))
        after = await self.storage.get(1, 2)
        self.assertEqual(after["coins"], hero["coins"] + 14)
        self.assertNotIn("cache", after["inventory"])
        self.assertEqual(sum(after["inventory"].values()), 3)

    async def test_filter_sells_new_expedition_loot_but_keeps_existing_stack(self):
        hero = new_player("Мира", "scout")
        hero["inventory"]["glowleaf"] = 2
        await self.storage.create(1, 2, hero)
        await self.storage.mutate(1, 2, lambda player: set_loot_filter(player, ["glowleaf"]))

        for action in ("open", "up", "gather", "return"):
            result = await self.storage.mutate(
                1, 2, lambda player: expedition_action(
                    player, action, expected_token=expedition_panel(player)["token"], now=1000
                )
            )
        self.assertIn("автопрод", result.casefold())
        after = await self.storage.get(1, 2)
        self.assertEqual(after["coins"], hero["coins"] + 2)
        self.assertEqual(after["xp"], hero["xp"] + 2)
        self.assertEqual(after["inventory"]["glowleaf"], 2)

    async def test_paid_sales_debit_the_same_buyer_and_keep_items_despite_filter(self):
        for user_id in (2, 3):
            seller = new_player(f"Торговец {user_id}", "guardian")
            seller["inventory"]["copper"] = 2
            await self.storage.create(1, user_id, seller)
        buyer = new_player("Мира", "scout")
        set_loot_filter(buyer, ["copper"])
        await self.storage.create(1, 4, buyer)

        first = Trade(2, 4, "copper", None, 2, 1, price=10)
        await self.storage.mutate_party(1, [2, 4], first.exchange)
        buyer_after = await self.storage.get(1, 4)
        self.assertEqual(buyer_after["coins"], 4)
        self.assertEqual(buyer_after["inventory"]["copper"], 2)
        self.assertEqual((await self.storage.get(1, 2))["coins"], 24)

        seller_before = await self.storage.get(1, 3)
        second = Trade(3, 4, "copper", None, 2, 1, price=10)
        with self.assertRaises(RpgError):
            await self.storage.mutate_party(1, [3, 4], second.exchange)
        self.assertEqual(await self.storage.get(1, 4), buyer_after)
        self.assertEqual(await self.storage.get(1, 3), seller_before)

    async def test_transferred_coins_can_fund_only_one_purchase_per_merchant_visit(self):
        sender = new_player("Олег", "guardian")
        sender["coins"] = 140
        receiver = new_player("Мира", "scout")
        receiver["coins"] = 0
        ends_at = 900
        item = min(market_goods(1, ends_at), key=MARKET_PRICES.__getitem__)
        price = MARKET_PRICES[item]
        await self.storage.create(1, 2, sender)
        await self.storage.create(1, 3, receiver)
        await self.storage.mutate_party(1, [2, 3], lambda players: transfer_coins(players, 2, 3, 120))

        await self.storage.mutate(1, 3, lambda player: buy_market_item(player, 1, ends_at, item, now=0))
        after = await self.storage.get(1, 3)
        self.assertEqual(after["coins"], 120 - price)
        self.assertEqual(after["inventory"][item], 1)
        self.assertEqual((await self.storage.get(1, 2))["coins"], 20)
        for timestamp in (1, ends_at):
            with self.assertRaises(RpgError):
                await self.storage.mutate(
                    1, 3, lambda player: buy_market_item(player, 1, ends_at, item, now=timestamp)
                )
        self.assertEqual(await self.storage.get(1, 3), after)

    async def test_merchant_schedule_is_saved_and_limited_to_rpg_guilds(self):
        await self.storage.set_channel(1, 200)
        await self.storage.create(2, 20, new_player("Мира", "scout"))
        visit = RpgMerchantVisit(guild_id=3, next_at=3600, ends_at=600, channel_id=300, message_id=301)
        await self.storage.save_merchant_visit(visit)
        reopened = RpgStorage(SimpleNamespace(session_factory=self._session))
        self.assertEqual(set(await reopened.merchant_guilds([1, 2, 3, 4])), {1, 2, 3})
        restored = await reopened.get_merchant_visit(3)
        self.assertEqual((restored.next_at, restored.ends_at, restored.channel_id, restored.message_id), (3600, 600, 300, 301))
        restored.message_id = None
        await reopened.save_merchant_visit(restored)
        self.assertIsNone((await self.storage.get_merchant_visit(3)).message_id)

    async def test_party_reward_requires_all_players_and_rolls_back_on_error(self):
        await self.storage.create(1, 2, {"coins": 1})
        await self.storage.create(1, 3, {"coins": 2})

        def reward(players):
            for player in players.values():
                player["coins"] += 3
            return "Награда получена."

        def fail(players):
            reward(players)
            raise ValueError("Групповой поход отменён.")

        self.assertIsNone(await self.storage.mutate_party(1, [2, 4], reward))
        with self.assertRaises(ValueError):
            await self.storage.mutate_party(1, [2, 3], fail)
        self.assertEqual(await self.storage.get(1, 2), {"coins": 1})
        self.assertEqual(await self.storage.get(1, 3), {"coins": 2})
        self.assertEqual(await self.storage.mutate_party(1, [3, 2, 2], reward), "Награда получена.")
        self.assertEqual(await self.storage.get(1, 2), {"coins": 4})
        self.assertEqual(await self.storage.get(1, 3), {"coins": 5})

    async def test_leaderboard_selects_top_players_within_guild(self):
        characters = [(1, 1, 2, 20), (1, 5, 10, 9), (1, 4, 10, 12), (1, 3, 10, 12), (2, 2, 20, 40)]
        for guild, user, level, xp in characters:
            await self.storage.create(guild, user, {"name": f"Герой {user}", "level": level, "xp": xp})

        self.assertEqual(await self.storage.leaderboard(1, limit=3), [
            {"user_id": 3, "name": "Герой 3", "level": 10, "xp": 12},
            {"user_id": 4, "name": "Герой 4", "level": 10, "xp": 12},
            {"user_id": 5, "name": "Герой 5", "level": 10, "xp": 9},
        ])
        self.assertEqual(await self.storage.leaderboard(3), [])
        self.assertEqual(self.postgresql_query.count(" AS INTEGER)"), 2)
        self.assertIn("ORDER BY level DESC, xp DESC, rpg_players.user_id", self.postgresql_query)
