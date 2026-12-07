import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker

from app.modules.alchemy_connect import RpgPlayer
from app.modules.rpg_storage import RpgStorage


class RpgStorageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Проверяем сохранение и откат на отдельной БД без драйвера aiosqlite.
        self.engine = create_engine("sqlite:///:memory:")
        RpgPlayer.__table__.create(self.engine)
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

    async def test_nested_inventory_is_saved(self):
        await self.storage.create(1, 2, {"inventory": {"pod": 1}})

        def reward(player):
            player["inventory"]["pod"] += 1
            return "Предмет получен."

        self.assertEqual(await self.storage.mutate(1, 2, reward), "Предмет получен.")
        self.assertEqual(await self.storage.get(1, 2), {"inventory": {"pod": 2}})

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
