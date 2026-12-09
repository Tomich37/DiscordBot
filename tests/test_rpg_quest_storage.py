import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker

from app.modules.alchemy_connect import RpgPlayer, RpgQuest
from app.modules.rpg_expedition_game import expedition_action, expedition_panel
from app.modules.rpg_game import RpgError, act as player_action, new_player, rest_action
from app.modules.rpg_quest_game import MAX_ROUNDS, apply_action, new_quest
from app.modules.rpg_quest_storage import RpgQuestStorage
from app.modules.rpg_storage import RpgStorage


class RpgQuestStorageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        RpgPlayer.__table__.create(self.engine)
        RpgQuest.__table__.create(self.engine)
        self.session = sessionmaker(self.engine)
        self.async_db = SimpleNamespace(session_factory=self._session)
        self.storage = RpgQuestStorage(self.async_db)
        self.players = RpgStorage(self.async_db)
        self.lock_queries = []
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
            def scalars(query):
                self.lock_queries.append(str(query.compile(dialect=postgresql.dialect())))
                return session.scalars(query)

            yield SimpleNamespace(
                add=session.add,
                begin=as_async_context(session.begin),
                begin_nested=as_async_context(session.begin_nested),
                flush=AsyncMock(side_effect=session.flush),
                get=AsyncMock(side_effect=session.get),
                scalars=AsyncMock(side_effect=scalars),
                execute=AsyncMock(side_effect=session.execute),
            )

    @staticmethod
    def _quest(quest_id="first", deadline=100):
        return {"quest_id": quest_id, "phase": "lobby", "deadline": deadline, "member_ids": [2]}

    async def test_one_active_quest_per_channel_and_old_panel_rejected(self):
        self.assertTrue(await self.storage.create(1, 10, self._quest()))
        self.assertFalse(await self.storage.create(1, 10, self._quest("second")))
        self.assertTrue(await self.storage.create(1, 11, self._quest("parallel")))
        self.assertIsNone(await self.storage.get(3, 10))

        def finish(quest, _players):
            quest["phase"] = "complete"
            return "Вылазка завершена."

        await self.storage.mutate(1, 10, "first", finish)
        self.assertTrue(await self.storage.create(1, 10, self._quest("second")))
        self.assertIsNone(await self.storage.mutate(1, 10, "first", finish))
        recovered = RpgQuestStorage(self.async_db)
        self.assertEqual(await recovered.get(1, 10), self._quest("second"))

    async def test_expired_deadlines_updated_with_state_and_terminal_ignored(self):
        await self.storage.create(1, 10, self._quest())
        await self.storage.create(1, 11, self._quest("another", deadline=99))
        self.assertEqual(await self.storage.due(98), [])
        self.assertEqual(await self.storage.due(100, limit=1), [(1, 11, "another")])

        def advance(quest, _players):
            quest["phase"] = "combat"
            quest["deadline"] = 130
            return "Начался новый раунд."

        await self.storage.mutate(1, 11, "another", advance)
        self.assertEqual(await self.storage.due(100), [(1, 10, "first")])

        def finish(quest, _players):
            quest["phase"] = "complete"
            return "Вылазка завершена."

        await self.storage.mutate(1, 10, "first", finish)
        self.assertEqual(await self.storage.due(130), [(1, 11, "another")])

    async def test_create_handles_row_appearing_after_first_lookup(self):
        await self.storage.create(1, 10, self._quest())
        lock_quest = self.storage._lock_quest
        lookups = 0

        async def pretend_concurrent_insert(*args):
            nonlocal lookups
            lookups += 1
            if lookups == 1:
                # Первая транзакция ещё не увидела подтверждённую запись второй.
                return None
            return await lock_quest(*args)

        with patch.object(self.storage, "_lock_quest", side_effect=pretend_concurrent_insert):
            self.assertFalse(await self.storage.create(1, 10, self._quest("another")))
        self.assertEqual(lookups, 2)
        self.assertEqual(await self.storage.get(1, 10), self._quest())

    async def test_quest_and_character_rewards_commit_together(self):
        await self.players.create(1, 2, {"inventory": {"copper": 1}})
        await self.players.create(1, 3, {"inventory": {"copper": 1}})
        await self.players.create(4, 3, {"inventory": {"copper": 2}})
        await self.storage.create(1, 10, self._quest())

        def reward(quest, players):
            self.assertEqual(set(players), {2, 3})
            quest["phase"] = "complete"
            for player in players.values():
                player["inventory"]["copper"] += 1
            return "Отряд получил награду."

        def fail(quest, players):
            reward(quest, players)
            raise ValueError("Квест прерван.")

        with self.assertRaises(ValueError):
            await self.storage.mutate(1, 10, "first", fail, extra_user_ids=[3, 4])
        self.assertEqual(await self.storage.get(1, 10), self._quest())
        self.assertEqual(await self.players.get(1, 2), {"inventory": {"copper": 1}})
        self.assertEqual(await self.players.get(1, 3), {"inventory": {"copper": 1}})
        state, message = await self.storage.mutate(1, 10, "first", reward, extra_user_ids=[3])
        self.assertEqual(state["phase"], "complete")
        self.assertEqual(message, "Отряд получил награду.")
        self.assertEqual(await self.players.get(1, 2), {"inventory": {"copper": 2}})
        self.assertEqual(await self.players.get(1, 3), {"inventory": {"copper": 2}})
        self.assertEqual(await self.players.get(4, 3), {"inventory": {"copper": 2}})
        self.assertIn("FOR UPDATE", self.lock_queries[-2])
        self.assertIn("ORDER BY rpg_players.user_id FOR UPDATE", self.lock_queries[-1])

    async def test_expedition_resumes_with_saved_vote_and_rewards_once(self):
        guild_id, channel_id = 1, 10
        await self.players.create(guild_id, 2, new_player("Мира", "guardian"))
        await self.players.create(guild_id, 3, new_player("Олег", "scout"))
        quest = new_quest(2, 1_000)
        await self.storage.create(guild_id, channel_id, quest)
        quest_id = quest["quest_id"]

        async def act(storage, user_id, action, round_number, *, timestamp=1_001):
            return await storage.mutate(
                guild_id,
                channel_id,
                quest_id,
                lambda state, players: apply_action(
                    state, players, user_id, action, timestamp, expected_round=round_number
                ),
                extra_user_ids=(user_id,),
            )

        await act(self.storage, 3, "join", 0)
        await act(self.storage, 2, "start", 0)
        await act(self.storage, 2, "attack", 1)

        recovered = RpgQuestStorage(self.async_db)
        state = await recovered.get(guild_id, channel_id)
        self.assertEqual(state["round"], 1)
        self.assertEqual(state["votes"], {"2": "attack"})
        self.assertEqual((await self.players.get(guild_id, 2))["active_quest_id"], quest_id)

        state, _ = await act(recovered, 3, "attack", 1)
        for round_number in range(2, MAX_ROUNDS + 1):
            if state["phase"] != "combat":
                break
            await act(recovered, 2, "attack", round_number)
            state, _ = await act(recovered, 3, "attack", round_number)
        self.assertEqual(state["phase"], "complete")
        for user_id in (2, 3):
            player = await self.players.get(guild_id, user_id)
            self.assertEqual(player["coins"], 42)
            self.assertEqual(player["inventory"]["cache"], 1)
            self.assertNotIn("active_quest_id", player)

        with self.assertRaises(RpgError):
            await act(recovered, 3, "attack", state["round"])
        self.assertEqual((await self.players.get(guild_id, 3))["inventory"]["cache"], 1)

    async def test_map_materials_become_a_persisted_combat_supply(self):
        hero = new_player("Мира", "guardian")
        await self.players.create(1, 2, hero)
        await self.players.create(1, 3, new_player("Олег", "scout"))

        # Один маршрут за двумя светолистами и двумя медными осколками.
        route = (
            "open", "up", "gather", "left", "up", "gather", "down", "right",
            "right", "gather", "down", "down", "right", "gather", "return",
        )
        for action in route:
            await self.players.mutate(
                1, 2, lambda player: expedition_action(
                    player, action, expected_token=expedition_panel(player)["token"], now=1000
                )
            )
        for recipe in ("glow_essence", "study_ward_tonic", "ward_tonic"):
            await self.players.mutate(1, 2, lambda player: player_action(player, "craft", recipe))
        after_craft = await self.players.get(1, 2)
        self.assertEqual(after_craft["inventory"], {"salve": 1, "ward_tonic": 1})

        quest = new_quest(2, 1000)
        await self.storage.create(1, 10, quest)

        async def vote(storage, actor, action, number):
            return await storage.mutate(
                1, 10, quest["quest_id"],
                lambda state, players: apply_action(state, players, actor, action, 1001, expected_round=number),
                extra_user_ids=(actor,) if action == "join" else (),
            )

        await vote(self.storage, 3, "join", 0)
        await vote(self.storage, 2, "start", 0)
        await vote(self.storage, 2, "ward", 1)

        recovered = RpgQuestStorage(self.async_db)
        self.assertEqual((await recovered.get(1, 10))["votes"], {"2": "ward"})
        with self.assertRaises(RpgError):
            await vote(recovered, 2, "ward", 1)
        state, _ = await vote(recovered, 3, "attack", 1)
        self.assertEqual(state["round"], 2)
        self.assertEqual(state["fighters"]["2"]["hp"], hero["max_hp"])
        self.assertNotIn("ward_tonic", (await self.players.get(1, 2))["inventory"])

    async def test_boss_quest_waits_for_rest_and_uses_recovered_health(self):
        hero = new_player("Мира", "guardian")
        hero["hp"] = 0
        await self.players.create(1, 2, hero)
        await self.players.create(1, 3, new_player("Олег", "scout"))
        await self.players.mutate(1, 2, lambda player: rest_action(player, "open", now=1000))
        ends_at = (await self.players.get(1, 2))["rest"]["ends_at"]

        # Отряд может собраться заранее, но бой начнётся только после привала.
        quest = new_quest(2, ends_at - 10)
        await self.storage.create(1, 10, quest)

        async def action(actor, verb, now):
            return await self.storage.mutate(
                1, 10, quest["quest_id"],
                lambda state, players: apply_action(state, players, actor, verb, now, expected_round=0),
                extra_user_ids=(actor,) if verb == "join" else (),
            )

        await action(3, "join", ends_at - 5)
        with self.assertRaises(RpgError):
            await action(2, "start", ends_at - 1)
        self.assertEqual((await self.storage.get(1, 10))["phase"], "lobby")
        self.assertEqual((await self.players.get(1, 2))["hp"], 0)

        started, _ = await action(2, "start", ends_at)
        self.assertEqual(started["fighters"]["2"]["hp"], hero["max_hp"])
        self.assertNotIn("rest", await self.players.get(1, 2))
