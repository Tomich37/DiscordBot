import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import disnake
from disnake.ext import commands

from app.modules.cogs.help_commands import COMMANDS_INFO, Help
from app.modules.cogs.rpg_commands import RpgCommands
from app.modules.interaction_response import acknowledge_slash_command
from app.modules.rpg_channel import RpgChannelRestricted


class RpgCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_admin_sets_checks_and_resets_rpg_channel(self):
        cog = RpgCommands(SimpleNamespace(async_db=SimpleNamespace(session_factory=None)))
        cog.storage = SimpleNamespace(get_channel=AsyncMock(return_value=200), set_channel=AsyncMock())
        inter = SimpleNamespace(id=1, guild_id=10, channel_id=100, bot=SimpleNamespace(), send=AsyncMock())
        admin = RpgCommands.rpg_admin
        self.assertTrue(admin.default_member_permissions.administrator)
        self.assertTrue(COMMANDS_INFO["rpg_admin"]["admin_only"])

        inter.guild = SimpleNamespace(id=10)
        inter.author = Mock(spec=disnake.Member, guild_permissions=disnake.Permissions(manage_guild=True))
        with self.assertRaises(commands.MissingPermissions):
            await disnake.utils.maybe_coroutine(admin.checks[0], inter)
        inter.author.guild_permissions = disnake.Permissions(administrator=True)
        self.assertTrue(await disnake.utils.maybe_coroutine(admin.checks[0], inter))

        inter.author.id = 20
        inter.permissions = disnake.Permissions(administrator=True)
        inter.bot.logger = Mock()
        inter.response = SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock())
        inter.edit_original_response = AsyncMock()
        await admin.callback(cog, inter)
        self.assertEqual(inter.send.await_args.args[0], "Игровой канал: <#200>.")
        self.assertTrue(inter.send.await_args.kwargs["ephemeral"])
        view = inter.send.await_args.kwargs["view"]
        view.select_channel._selected_values = [SimpleNamespace(id=200)]
        self.assertTrue(await view.interaction_check(inter))
        await view.select_channel.callback(inter)
        cog.storage.set_channel.assert_awaited_once_with(10, 200)
        await view.reset.callback(inter)
        cog.storage.set_channel.assert_awaited_with(10, None)

    async def test_rpg_group_stops_before_subcommand_and_denies_privately(self):
        bot = SimpleNamespace(async_db=SimpleNamespace(session_factory=None), _deferred_interactions={1: True})
        cog = RpgCommands(bot)
        cog.storage = SimpleNamespace(get_channel=AsyncMock(return_value=200))
        inter = SimpleNamespace(id=1, guild_id=10, channel_id=100, bot=bot, edit_original_response=AsyncMock())
        root = cog.rpg
        with patch.object(root, "cog", cog), patch.object(root, "prepare", new_callable=AsyncMock), \
             patch.object(root, "invoke_children", new_callable=AsyncMock) as subcommands, \
             patch.object(root, "call_after_hooks", new_callable=AsyncMock):
            with self.assertRaises(RpgChannelRestricted) as error:
                await root.invoke(inter)
            subcommands.assert_not_awaited()
            self.assertTrue(await cog.cog_slash_command_error(inter, error.exception))
            self.assertIn("<#200>", inter.edit_original_response.await_args.args[0])
            self.assertNotIn(inter.id, bot._deferred_interactions)
            inter.channel_id = 200
            await root.invoke(inter)
            subcommands.assert_awaited_once_with(inter)

    async def test_existing_battle_button_cannot_play_after_channel_changes(self):
        cog = RpgCommands(SimpleNamespace(async_db=SimpleNamespace(session_factory=None)))
        cog.storage = SimpleNamespace(get_channel=AsyncMock(return_value=200))
        cog.solo.on_button = AsyncMock()
        inter = SimpleNamespace(
            guild_id=10, channel_id=100, data=SimpleNamespace(custom_id="rpgsolo:10:20:abcdef1234567890:wit"),
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        await cog.on_button_click(inter)
        cog.solo.on_button.assert_not_awaited()
        self.assertIn("<#200>", inter.response.send_message.await_args.args[0])
        self.assertTrue(inter.response.send_message.await_args.kwargs["ephemeral"])
        inter.channel_id = 200
        await cog.on_button_click(inter)
        cog.solo.on_button.assert_awaited_once_with(inter)

    def test_help_covers_every_executable_rpg_command_and_its_parameters(self):
        self.assertEqual(set(RpgCommands.rpg.children), {"profile", "world", "trade"})
        self.assertEqual(RpgCommands.rpg_admin.body.options, [])
        executable = {}
        for name, command in RpgCommands.rpg.children.items():
            children = getattr(command, "children", {})
            if children:
                executable.update({f"rpg {name} {child}": sub for child, sub in children.items()})
            else:
                executable[f"rpg {name}"] = command

        suggestions = {key for _, key in Help._get_help_command_matches(" /RPG ")}
        self.assertLessEqual(len(suggestions), 25)
        self.assertTrue(suggestions <= executable.keys())
        for key, command in executable.items():
            with self.subTest(key=key):
                self.assertIn(key, {match for _, match in Help._get_help_command_matches(f"/{key}")})
                entry = COMMANDS_INFO[key]
                self.assertEqual([param for param, _ in entry["params"]], [option.name for option in command.body.options])
                self.assertIsNotNone(entry["example"])
        for page in Help(None, None)._build_help_pages():
            self.assertTrue(all(len(field.value) <= 1024 for field in page.fields))

    async def test_help_opens_typed_command_with_example(self):
        interaction = SimpleNamespace(id=1, bot=SimpleNamespace(), send=AsyncMock())
        await Help.help_command.callback(Help(None, None), interaction, " /RPG   profile ")
        embed = interaction.send.await_args.kwargs["embed"]
        self.assertEqual(embed.title, "/rpg profile")
        self.assertIn("Как играть", next(field.value for field in embed.fields if field.name == "Подробности"))
        self.assertEqual(next(field.value for field in embed.fields if field.name == "Пример"), "`/rpg profile`")

    def test_general_help_lists_three_player_menus(self):
        pages = Help(None, None)._build_help_pages()
        rpg_sections = "\n".join(field.value for page in pages for field in page.fields if field.name == "РПГ")
        self.assertIn("/rpg profile", rpg_sections)
        self.assertIn("/rpg world", rpg_sections)
        self.assertIn("/rpg trade", rpg_sections)
        self.assertNotIn("/rpg adventure", rpg_sections)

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
                    ephemeral=True,
                )
