import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.modules.cogs.rpg_commands import RpgCommands
from app.modules.rpg_game import ROLES


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.player = None
        self.bot = SimpleNamespace(
            logger=Mock(), async_db=SimpleNamespace(session_factory=None), _deferred_interactions={},
        )
        self.cog = RpgCommands(self.bot)
        self.cog.storage = SimpleNamespace(
            get=AsyncMock(side_effect=lambda *_: self.player),
            create=AsyncMock(side_effect=self.create_player),
            mutate=AsyncMock(side_effect=lambda guild, user, action: action(self.player)),
        )
        self.cog.solo.storage = self.cog.storage

    def create_player(self, guild, user, player):
        if self.player is not None:
            return False
        self.player = player
        return True

    def interaction(self, user_id=20):
        return SimpleNamespace(
            id=1, guild_id=10, author=SimpleNamespace(id=user_id), bot=self.bot,
            response=SimpleNamespace(defer=AsyncMock(), send_modal=AsyncMock(), send_message=AsyncMock()),
            send=AsyncMock(), edit_original_response=AsyncMock(),
        )

    async def click(self, view, label):
        inter = self.interaction()
        button = next(button for button in view.children if getattr(button, "label", None) == label)
        await button.callback(inter)
        return inter

    async def create_from_profile(self):
        command = self.interaction()
        await RpgCommands.rpg_profile.callback(self.cog, command)
        self.assertTrue(command.send.await_args.kwargs["ephemeral"])
        view = command.send.await_args.kwargs["view"]
        self.assertEqual([button.label for button in view.children], ["Создать героя"])
        click = await self.click(view, "Создать героя")
        click.response.defer.assert_not_awaited()
        modal = click.response.send_modal.await_args.args[0]
        self.assertEqual({option.value for option in modal.components[1].component.options}, set(ROLES))
        submit = self.interaction()
        submit.values = {"name": "Мира", "role": ["scout"]}
        await modal.callback(submit)
        submit.response.defer.assert_awaited_once_with(with_message=True, ephemeral=True)
        return submit.edit_original_response.await_args.kwargs["view"]

    async def test_one_command_covers_creation_adventure_and_opening_loot(self):
        home = await self.create_from_profile()
        self.assertEqual([button.label for button in home.children], ["В поход", "Сумка", "Отряд", "Ещё"])
        journey = (await self.click(home, "В поход")).edit_original_response.await_args.kwargs["view"]
        self.cog.storage.mutate.assert_not_awaited()
        with patch("app.modules.rpg_solo_game.random.choice", side_effect=lambda values: values[2]):
            result = await self.click(journey, "Начать поход")
        panel = result.edit_original_response.await_args.kwargs
        self.assertIn("Камышовый краб", panel["content"])
        self.assertNotIn("cache", self.player["inventory"])
        with patch("app.modules.rpg_solo_game.random.randint", return_value=8):
            for _ in range(2):
                hit = self.interaction()
                hit.data = SimpleNamespace(custom_id=panel["components"][0][1].custom_id)
                await self.cog.solo.on_button(hit)
                panel = hit.edit_original_response.await_args.kwargs
        self.assertIn("Поход завершён", panel["content"])
        self.assertEqual(self.player["inventory"]["cache"], 1)

        pack = (await self.click(panel["view"], "Сумка")).edit_original_response.await_args.kwargs["view"]
        opened = await self.click(pack, "Открыть: Опечатанный ларец")
        self.assertIn("Печать", opened.edit_original_response.await_args.kwargs["content"])
        self.assertNotIn("cache", self.player["inventory"])
        self.assertEqual(self.cog.storage.mutate.await_count, 4)

    async def test_other_player_cannot_use_dashboard(self):
        home = await self.create_from_profile()
        stranger = self.interaction(user_id=99)
        self.assertFalse(await home.interaction_check(stranger))
        stranger.response.send_message.assert_awaited_once()
        self.cog.storage.mutate.assert_not_awaited()

    async def test_player_can_change_difficulty_before_choosing_an_approach(self):
        home = await self.create_from_profile()
        journey = (await self.click(home, "В поход")).edit_original_response.await_args.kwargs["view"]
        pick = self.interaction()
        pick.values = ["hard"]
        await journey.children[-1].callback(pick)
        refreshed = pick.edit_original_response.await_args.kwargs["view"]
        self.assertIn("сложность: **Сложная**", refreshed.text)
        self.cog.storage.mutate.assert_not_awaited()

        with patch.object(self.cog.solo, "open", new_callable=AsyncMock) as open_solo:
            interaction = await self.click(refreshed, "Начать поход")
        open_solo.assert_awaited_once_with(interaction, "hard")

    async def test_map_button_starts_existing_controller_and_clears_ack_tracking(self):
        home = await self.create_from_profile()
        journey = (await self.click(home, "В поход")).edit_original_response.await_args.kwargs["view"]
        async def open_map(inter):
            self.assertTrue(self.bot._deferred_interactions[inter.id])
        journey.expedition = SimpleNamespace(open=AsyncMock(side_effect=open_map))
        interaction = await self.click(journey, "Карта")
        journey.expedition.open.assert_awaited_once_with(interaction)
        interaction.response.defer.assert_awaited_once_with(with_message=True, ephemeral=True)
        self.assertEqual(self.bot._deferred_interactions, {})
