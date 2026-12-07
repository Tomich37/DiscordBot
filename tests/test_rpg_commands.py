import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.modules.cogs.rpg_commands import RpgCommands
from app.modules.interaction_response import acknowledge_slash_command
from app.modules.rpg_game import ROLES


class RpgCommandTests(unittest.IsolatedAsyncioTestCase):
    def test_choice_options_send_internal_keys(self):
        create = RpgCommands.rpg.children["create"]
        role_option = create.body.options[1]
        self.assertEqual(
            {choice.value: choice.name for choice in role_option.choices},
            ROLES,
        )
        for action, option in [
            ("equip", "item"),
            ("use", "item"),
            ("craft", "recipe"),
            ("buy", "item"),
            ("sell", "item"),
        ]:
            with self.subTest(action=action):
                command = RpgCommands.rpg.children[action]
                self.assertEqual(command.body.options[0].name, option)
                self.assertIn(option, command.autocompleters)

    async def test_real_cog_command_scopes_creation_and_handles_duplicate(self):
        cog = RpgCommands(SimpleNamespace(async_db=SimpleNamespace(session_factory=None)))
        cog.storage = SimpleNamespace(create=AsyncMock(return_value=False))
        interaction = SimpleNamespace(
            guild_id=101,
            author=SimpleNamespace(id=202),
            bot=SimpleNamespace(),
            id=303,
            send=AsyncMock(),
        )

        await RpgCommands.rpg_create.callback(cog, interaction, "Веста", "guardian")

        guild_id, user_id, player = cog.storage.create.await_args.args
        self.assertEqual((guild_id, user_id), (101, 202))
        self.assertEqual(player["name"], "Веста")
        self.assertIn("уже есть персонаж", interaction.send.await_args.args[0])
        self.assertTrue(interaction.send.await_args.kwargs["ephemeral"])

    async def test_only_shared_commands_are_acknowledged_publicly(self):
        bot = SimpleNamespace(_deferred_interactions={})
        paths = {
            f"{name} {subcommand}" if subcommand else name
            for name, command in RpgCommands.rpg.children.items()
            for subcommand in getattr(command, "children", {None: None})
        }
        for name in paths:
            with self.subTest(name=name):
                interaction = SimpleNamespace(
                    id=303,
                    response=SimpleNamespace(is_done=lambda: False, defer=AsyncMock()),
                )
                await acknowledge_slash_command(bot, interaction, f"rpg {name}")
                interaction.response.defer.assert_awaited_once_with(
                    ephemeral=name not in {"adventure", "group", "leaderboard", "trade"},
                )
