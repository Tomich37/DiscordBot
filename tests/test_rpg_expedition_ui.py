import asyncio
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import disnake

from app.modules.rpg_expedition_game import expedition_panel
from app.modules.rpg_expedition_ui import ExpeditionController
from app.modules.rpg_game import new_player


class ExpeditionUiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.state = new_player("Мира", "scout")
        self.bot = SimpleNamespace(logger=Mock())
        self.storage = SimpleNamespace(
            get=AsyncMock(side_effect=lambda *_args: deepcopy(self.state)),
            mutate=AsyncMock(side_effect=self._mutate),
        )
        self.controller = ExpeditionController(self.bot, self.storage)

    def _mutate(self, guild_id, user_id, operation):
        self.assertEqual((guild_id, user_id), (1, 2))
        snapshot = deepcopy(self.state)
        result = operation(snapshot)
        self.state = snapshot
        return result

    def interaction(self, *, user_id=2, custom_id=None):
        return SimpleNamespace(
            id=3,
            guild_id=1,
            author=SimpleNamespace(id=user_id),
            bot=self.bot,
            data=SimpleNamespace(custom_id=custom_id),
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
            edit_original_response=AsyncMock(),
            followup=SimpleNamespace(send=AsyncMock()),
            send=AsyncMock(),
        )

    async def open_map(self, route=None):
        inter = self.interaction()
        await self.controller.open(inter, route)
        payload = inter.send.await_args.kwargs
        self.assertTrue(payload["ephemeral"])
        self.assertIsInstance(payload["embed"], disnake.Embed)
        return payload

    async def test_route_is_chosen_only_when_starting_new_expedition(self):
        first = await self.open_map("shoal")
        self.assertIn("Мель Зеркальных раковин", first["embed"].title)
        resumed = await self.open_map("lowland")
        self.assertEqual(resumed["embed"].title, first["embed"].title)
        self.assertEqual(
            resumed["components"][0].children[0].custom_id,
            first["components"][0].children[0].custom_id,
        )

    async def test_old_buttons_do_not_move_twice_and_resume_in_new_controller(self):
        initial = await self.open_map()
        move = next(button for button in initial["components"][0].children if not button.disabled)
        first = self.interaction(custom_id=move.custom_id)
        second = self.interaction(custom_id=move.custom_id)
        await asyncio.gather(self.controller.on_button(first), self.controller.on_button(second))

        payloads = [inter.edit_original_response.await_args.kwargs for inter in (first, second)]
        token = expedition_panel(self.state)["token"]
        self.assertNotEqual(token, move.custom_id.split(":")[3])
        self.assertTrue(all(payload["components"][0].children[0].custom_id.split(":")[3] == token for payload in payloads))
        self.storage.get.assert_awaited_once_with(1, 2)

        self.controller = ExpeditionController(self.bot, self.storage)
        resumed = await self.open_map()
        self.assertIn(f":{token}:", resumed["components"][0].children[0].custom_id)

    async def test_other_player_and_expired_ack_cannot_change_map(self):
        initial = await self.open_map()
        self.storage.mutate.reset_mock()
        move = next(button for button in initial["components"][0].children if not button.disabled)

        outsider = self.interaction(user_id=99, custom_id=move.custom_id)
        await self.controller.on_button(outsider)
        outsider.response.send_message.assert_awaited_once()

        expired = self.interaction(custom_id=move.custom_id)
        expired.response.defer.side_effect = disnake.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            {"code": 10062, "message": "Unknown interaction"},
        )
        await self.controller.on_button(expired)
        self.storage.mutate.assert_not_awaited()
        expired.edit_original_response.assert_not_awaited()

    async def test_return_deposits_loot_once_and_clears_the_panel(self):
        async def click(payload, action):
            button = next(
                button for row in payload["components"] for button in row.children
                if button.custom_id.endswith(f":{action}")
            )
            self.assertFalse(button.disabled)
            inter = self.interaction(custom_id=button.custom_id)
            await self.controller.on_button(inter)
            return inter

        panel = await self.open_map()
        moved = await click(panel, "up")
        gathered = await click(moved.edit_original_response.await_args.kwargs, "gather")
        self.assertNotIn("glowleaf", self.state["inventory"])
        returned = await click(gathered.edit_original_response.await_args.kwargs, "return")
        payload = returned.edit_original_response.await_args.kwargs
        self.assertIsNone(payload["embed"])
        self.assertEqual(payload["components"], [])
        self.assertIsNone(expedition_panel(self.state)["token"])
        self.assertEqual(self.state["inventory"]["glowleaf"], 1)

        await self.controller.on_button(returned)
        self.assertEqual(self.state["inventory"]["glowleaf"], 1)
