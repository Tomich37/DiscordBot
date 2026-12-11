import asyncio
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import disnake

from app.modules.rpg_game import new_player
from app.modules.rpg_rest_ui import RestController


class RestUiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.player = new_player("Мира", "scout")
        self.player["hp"] = 6
        self.bot = SimpleNamespace(logger=Mock())
        self.storage = SimpleNamespace(mutate=AsyncMock(side_effect=self._mutate))
        self.controller = RestController(self.bot, self.storage)

    def _mutate(self, guild_id, user_id, operation):
        self.assertEqual((guild_id, user_id), (1, 2))
        player = deepcopy(self.player)
        result = operation(player)
        self.player = player
        return result

    def interaction(self, custom_id=None, *, user_id=2):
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

    async def start_rest(self):
        inter = self.interaction()
        with patch("app.modules.rpg_game.time.time", return_value=1000):
            await self.controller.open(inter)
        payload = inter.send.await_args.kwargs
        self.assertTrue(payload["ephemeral"])
        return payload["components"][0].children

    async def test_buttons_resume_after_restart_and_complete_once(self):
        buttons = await self.start_rest()
        self.controller = RestController(self.bot, self.storage)
        refresh = self.interaction(buttons[0].custom_id)
        duplicate = self.interaction(buttons[0].custom_id)
        with patch("app.modules.rpg_game.time.time", return_value=self.player["rest"]["ends_at"]):
            await asyncio.gather(self.controller.on_button(refresh), self.controller.on_button(duplicate))

        self.assertEqual(self.player["hp"], self.player["max_hp"])
        self.assertFalse(self.player.get("rest"))
        for inter in (refresh, duplicate):
            inter.response.defer.assert_awaited_once_with(with_message=False)
            self.assertEqual(inter.edit_original_response.await_args.kwargs["components"], [])

    async def test_interruption_ack_and_owner_guard(self):
        buttons = await self.start_rest()
        interrupt_id = buttons[1].custom_id
        original = deepcopy(self.player)
        self.storage.mutate.reset_mock()
        outsider = self.interaction(interrupt_id, user_id=99)
        await self.controller.on_button(outsider)
        outsider.response.send_message.assert_awaited_once()

        expired = self.interaction(interrupt_id)
        expired.response.defer.side_effect = disnake.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            {"code": 10062, "message": "Unknown interaction"},
        )
        await self.controller.on_button(expired)
        self.storage.mutate.assert_not_awaited()
        self.assertEqual(self.player, original)

        midpoint = (original["rest"]["started_at"] + original["rest"]["ends_at"]) / 2
        with patch("app.modules.rpg_game.time.time", return_value=midpoint):
            await self.controller.on_button(self.interaction(interrupt_id))
        self.assertGreater(self.player["hp"], original["hp"])
        self.assertLess(self.player["hp"], self.player["max_hp"])
        self.assertFalse(self.player.get("rest"))
