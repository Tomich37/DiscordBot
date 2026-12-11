import asyncio
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import disnake

from app.modules.rpg_game import new_player
from app.modules.rpg_quest_game import apply_action, new_quest
from app.modules.rpg_quest_ui import QuestController, build_panel


class QuestStorageDouble:
    """Моделирует фиксацию состояния только после успешного обработчика."""

    def __init__(self, state, players):
        self.state = state
        self.players = players

    async def get(self, guild_id, channel_id):
        return deepcopy(self.state)

    async def create(self, guild_id, channel_id, state):
        if self.state is not None and self.state["phase"] in {"lobby", "combat"}:
            return False
        self.state = deepcopy(state)
        return True

    async def due(self, now):
        if self.state["deadline"] is not None and self.state["deadline"] <= now:
            return [(1, 2, self.state["quest_id"])]
        return []

    async def mutate(self, guild_id, channel_id, quest_id, operation, *, extra_user_ids=()):
        state, players = deepcopy((self.state, self.players))
        if state["quest_id"] != quest_id:
            return None
        status = operation(state, players)
        self.state, self.players = state, players
        return deepcopy(state), status


class QuestUiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        player_storage = SimpleNamespace(session_factory=None, get_channel=AsyncMock(return_value=None))
        self.message = SimpleNamespace(id=30, edit=AsyncMock())
        self.bot = SimpleNamespace(
            async_db=player_storage,
            logger=Mock(),
            get_partial_messageable=Mock(return_value=SimpleNamespace(get_partial_message=Mock(return_value=self.message))),
        )
        self.controller = QuestController(self.bot, player_storage)
        state = new_quest(11, 0)
        state["message_id"] = self.message.id
        players = {11: new_player("Ян", "guardian"), 12: new_player("Яна", "mystic")}
        apply_action(state, players, 12, "join", 1, expected_round=0)
        apply_action(state, players, 11, "start", 2, expected_round=0)
        self.storage = QuestStorageDouble(state, players)
        self.controller.quests = self.storage

    def interaction(self, user_id, message=None):
        return SimpleNamespace(
            id=90,
            guild_id=1,
            channel_id=2,
            author=SimpleNamespace(id=user_id),
            message=self.message if message is None else message,
            response=SimpleNamespace(defer=AsyncMock()),
            edit_original_response=AsyncMock(),
        )

    async def test_buttons_work_on_recreated_controller_and_reject_duplicate_round(self):
        self.controller = QuestController(self.bot, None)
        self.controller.quests = self.storage
        attack = build_panel(self.storage.state)["components"][0][0]
        one, two = self.interaction(11), self.interaction(12)
        one.data = two.data = SimpleNamespace(custom_id=attack.custom_id)
        with patch("app.modules.rpg_quest_ui.time.time", return_value=3):
            await asyncio.gather(self.controller.on_button(one), self.controller.on_button(two))
            self.assertEqual(self.storage.state["round"], 2)
            await self.controller.on_button(one)

        one.response.defer.assert_called_with(with_message=True, ephemeral=True)
        self.assertIn("Раунд уже завершился", one.edit_original_response.await_args.kwargs["content"])
        self.assertEqual(self.storage.state["votes"], {})

    async def test_supply_buttons_in_separate_row_spend_at_most_one_per_turn(self):
        self.storage.players[11]["inventory"]["ward_tonic"] = 2
        panel = build_panel(self.storage.state)
        standard, supplies = panel["components"]
        self.assertEqual([button.label for button in standard], ["Атака", "Защита", "Помощь", "Умения", "Отступить"])
        self.assertEqual([button.label for button in supplies], ["Соляной оберег", "Походный бальзам"])
        first, replay = self.interaction(11), self.interaction(11)
        first.data = replay.data = SimpleNamespace(custom_id=supplies[0].custom_id)
        with patch("app.modules.rpg_quest_ui.time.time", return_value=3):
            await asyncio.gather(self.controller.on_button(first), self.controller.on_button(replay))
        self.assertEqual(self.storage.state["votes"], {"11": "ward"})
        self.assertEqual(self.storage.players[11]["inventory"]["ward_tonic"], 1)

    async def test_spell_picker_heals_selected_ally_and_updates_public_panel(self):
        self.storage.state["fighters"]["11"]["hp"] = 20
        self.storage.state["fighters"]["12"]["hp"] = 12
        row = build_panel(self.storage.state)["components"][0]
        menu = self.interaction(12)
        menu.data = SimpleNamespace(custom_id=next(button.custom_id for button in row if button.label == "Умения"))
        select = self.interaction(12, SimpleNamespace(id=31, edit=AsyncMock()))
        guard = self.interaction(11)
        guard.data = SimpleNamespace(custom_id=next(button.custom_id for button in row if button.label == "Защита"))
        with patch("app.modules.rpg_quest_ui.time.time", return_value=3):
            await self.controller.on_button(menu)
            picker = menu.edit_original_response.await_args.kwargs["view"].children[0]
            select.values = [next(option.value for option in picker.options if option.label.endswith("→ Ян"))]
            await picker.callback(select)
            self.assertEqual(self.storage.state["votes"], {"12": "spell:mending:11"})
            await self.controller.on_button(guard)

        self.assertEqual(self.storage.state["fighters"]["11"]["hp"], 26)
        self.assertEqual(self.storage.state["fighters"]["12"]["hp"], 12)
        self.assertIn("Исцеляющий свет", self.message.edit.await_args.kwargs["embed"].description)
        select.message.edit.assert_not_awaited()

    async def test_copy_of_active_panel_cannot_submit_vote(self):
        copy = SimpleNamespace(id=31, edit=AsyncMock())
        inter = self.interaction(11, copy)
        attack = build_panel(self.storage.state)["components"][0][0]
        inter.data = SimpleNamespace(custom_id=attack.custom_id)
        with patch("app.modules.rpg_quest_ui.time.time", return_value=3):
            await self.controller.on_button(inter)
        self.assertIn("панель устарела", inter.edit_original_response.await_args.kwargs["content"])
        self.assertEqual(self.storage.state["votes"], {})
        copy.edit.assert_not_awaited()

    async def test_expired_interaction_cannot_record_a_quest_vote(self):
        inter = self.interaction(11)
        attack = build_panel(self.storage.state)["components"][0][0]
        inter.data = SimpleNamespace(custom_id=attack.custom_id)
        inter.response.defer.side_effect = disnake.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            {"code": 10062, "message": "Unknown interaction"},
        )
        await self.controller.on_button(inter)
        self.assertEqual(self.storage.state["votes"], {})
        self.message.edit.assert_not_awaited()
        inter.edit_original_response.assert_not_awaited()

    async def test_expired_round_resolves_in_background_and_clears_buttons(self):
        with patch("app.modules.rpg_quest_ui.time.time", return_value=self.storage.state["deadline"]):
            await self.controller.check_deadlines()

        self.assertEqual(self.storage.state["phase"], "failed")
        self.assertIsNone(self.storage.state["deadline"])
        self.assertEqual(self.message.edit.await_args.kwargs["components"], [])

    async def test_deleted_panel_can_be_republished_with_saved_result(self):
        terminal_time = self.storage.state["deadline"]
        missing = disnake.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")
        self.message.edit.side_effect = missing
        replacement = SimpleNamespace(id=32, edit=AsyncMock())
        inter = self.interaction(11)
        inter.channel = SimpleNamespace(send=AsyncMock(return_value=replacement))

        with patch("app.modules.rpg_quest_ui.time.time", return_value=terminal_time):
            status = await self.controller._open_panel(inter, False)

        self.assertIn("Итоги прошлого квеста", status)
        self.assertIn("/1/2/32", status)
        self.assertEqual(self.storage.state["message_id"], 32)
        self.assertEqual(self.storage.state["phase"], "failed")
        self.assertEqual(replacement.edit.await_args.kwargs["components"], [])

    async def test_route_changes_only_when_new_quest_is_created(self):
        inter = self.interaction(11)
        replacement = SimpleNamespace(id=32, edit=AsyncMock())
        inter.channel = SimpleNamespace(send=AsyncMock(return_value=replacement))
        self.controller.players = SimpleNamespace(get=AsyncMock(return_value=self.storage.players[11]))

        with patch("app.modules.rpg_quest_ui.time.time", return_value=3):
            status = await self.controller._open_panel(inter, True, "reef")
        self.assertIn("при создании следующего сбора", status)
        self.assertEqual(self.storage.state.get("route", "strait"), "strait")
        inter.channel.send.assert_not_awaited()

        with patch("app.modules.rpg_quest_ui.time.time", return_value=self.storage.state["deadline"]):
            status = await self.controller._open_panel(inter, True, "reef")
        self.assertIn("/1/2/32", status)
        self.assertEqual(self.storage.state["route"], "reef")
        self.assertIn("Риф стеклянных фонарей", replacement.edit.await_args.kwargs["embed"].description)
