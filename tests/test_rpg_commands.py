import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import disnake
from disnake.ext import commands

from app.modules.cogs.help_commands import COMMANDS_INFO, Help
from app.modules.cogs.rpg_commands import RpgCommands
from app.modules.interaction_response import acknowledge_slash_command
from app.modules.rpg_channel import RpgChannelRestricted
from app.modules.rpg_game import CHEST_BATCH_LIMIT, CHEST_TYPES, DIFFICULTIES, ROLES, new_player
from app.modules.rpg_trade import MAX_TRADE_PRICE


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

        channel = SimpleNamespace(id=200, mention="<#200>")
        await admin.callback(cog, inter, channel=channel, reset=False)
        cog.storage.set_channel.assert_awaited_once_with(10, 200)
        await admin.callback(cog, inter, channel=None, reset=False)
        self.assertEqual(inter.send.await_args.args[0], "Игровой канал: <#200>.")
        self.assertTrue(inter.send.await_args.kwargs["ephemeral"])
        await admin.callback(cog, inter, channel=None, reset=True)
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
        await Help.help_command.callback(Help(None, None), interaction, " /RPG   companion send ")
        embed = interaction.send.await_args.kwargs["embed"]
        self.assertEqual(embed.title, "/rpg companion send")
        self.assertIn("10 минут", next(field.value for field in embed.fields if field.name == "Подробности"))
        self.assertEqual(next(field.value for field in embed.fields if field.name == "Пример"), "`/rpg companion send`")

    def test_general_help_points_rpg_players_to_one_command(self):
        pages = Help(None, None)._build_help_pages()
        rpg_sections = [field.value for page in pages for field in page.fields if field.name == "РПГ"]
        self.assertEqual(len(rpg_sections), 1)
        self.assertIn("/rpg profile", rpg_sections[0])
        self.assertNotIn("/rpg adventure", rpg_sections[0])

    async def test_tutorial_is_available_without_character_and_pages_forward(self):
        cog = RpgCommands(SimpleNamespace(async_db=SimpleNamespace(session_factory=None)))
        interaction = SimpleNamespace(id=1, author=SimpleNamespace(id=2), bot=SimpleNamespace(), send=AsyncMock())
        await RpgCommands.rpg_tutorial.callback(cog, interaction)
        reply = interaction.send.await_args.kwargs
        self.assertTrue(reply["ephemeral"])
        self.assertIn("/rpg profile", reply["embed"].description)
        view = reply["view"]
        with self.subTest("Первая страница"):
            self.assertTrue(view.previous_page.disabled)
        click = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))
        await view.next_page.callback(click)
        self.assertIn("выберите", click.response.edit_message.await_args.kwargs["embed"].description)
        self.assertFalse(view.previous_page.disabled)
        view.stop()

    def test_choice_options_send_internal_keys(self):
        create = RpgCommands.rpg.children["create"]
        role_option = create.body.options[1]
        self.assertEqual(
            {choice.value: choice.name for choice in role_option.choices},
            ROLES,
        )
        adventure = RpgCommands.rpg.children["adventure"]
        difficulty_option = adventure.body.options[1]
        self.assertFalse(difficulty_option.required)
        self.assertEqual({choice.value: choice.name for choice in difficulty_option.choices}, DIFFICULTIES)
        chest_rarity, chest_quantity = RpgCommands.rpg.children["chest"].body.options
        self.assertFalse(chest_rarity.required)
        self.assertEqual({choice.value: choice.name for choice in chest_rarity.choices}, CHEST_TYPES)
        self.assertFalse(chest_quantity.required)
        self.assertEqual((chest_quantity.min_value, chest_quantity.max_value), (1, CHEST_BATCH_LIMIT))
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

    async def test_chest_batch_uses_character_inventory_and_private_reply(self):
        hero = new_player("Веста", "guardian")
        hero["inventory"]["rare_cache"] = 3
        bot = SimpleNamespace(async_db=SimpleNamespace(session_factory=None))
        cog = RpgCommands(bot)
        cog.storage = SimpleNamespace(mutate=AsyncMock(side_effect=lambda guild, user, action: action(hero)))
        interaction = SimpleNamespace(
            id=1, guild_id=101, author=SimpleNamespace(id=202), bot=bot, send=AsyncMock(),
        )

        await RpgCommands.rpg_chest.callback(cog, interaction, "rare", 2)

        cog.storage.mutate.assert_awaited_once()
        self.assertEqual(cog.storage.mutate.await_args.args[:2], (101, 202))
        self.assertEqual(hero["inventory"]["rare_cache"], 1)
        self.assertTrue(interaction.send.await_args.kwargs["ephemeral"])

    async def test_trade_options_support_barter_or_total_sale_price(self):
        trade_command = RpgCommands.rpg.children["trade"]
        options = {option.name: option for option in trade_command.body.options}
        self.assertEqual([option.name for option in options.values() if option.required], ["member"])
        self.assertIn("request", trade_command.autocompleters)
        self.assertEqual((options["price"].min_value, options["price"].max_value), (1, MAX_TRADE_PRICE))

        cog = RpgCommands(SimpleNamespace(async_db=SimpleNamespace(session_factory=None)))
        interaction = SimpleNamespace(guild_id=101)
        buyer = SimpleNamespace(id=202)
        with patch("app.modules.cogs.rpg_commands.launch_trade", new_callable=AsyncMock) as launch:
            await trade_command.callback(cog, interaction, buyer, "copper", None, 2, 1, 25, None)
            launch.assert_awaited_once_with(interaction, cog.storage, buyer, "copper", None, 2, 1, price=25)
            launch.reset_mock()
            await trade_command.callback(cog, interaction, buyer, "copper", "salve", 2, 3, None, None)
            launch.assert_awaited_once_with(interaction, cog.storage, buyer, "copper", "salve", 2, 3, price=None)

    async def test_trade_passes_only_pure_coin_transfer_to_confirmation(self):
        bot = SimpleNamespace(async_db=SimpleNamespace(session_factory=None))
        cog = RpgCommands(bot)
        interaction = SimpleNamespace(id=1, guild_id=101, bot=bot, send=AsyncMock())
        recipient = SimpleNamespace(id=202)
        with patch("app.modules.cogs.rpg_commands.launch_coin_transfer", new_callable=AsyncMock) as transfer:
            await RpgCommands.rpg_trade.callback(cog, interaction, recipient, None, None, 1, 1, None, 5)
            transfer.assert_awaited_once_with(interaction, cog.storage, recipient, 5)
            await RpgCommands.rpg_trade.callback(cog, interaction, recipient, "copper", None, 1, 1, None, 5)
        transfer.assert_awaited_once()
        self.assertIn("только", interaction.send.await_args.args[0])

    async def test_adventure_stake_routes_to_duel_otherwise_opens_solo_panel(self):
        bot = SimpleNamespace(async_db=SimpleNamespace(session_factory=None))
        cog = RpgCommands(bot)
        interaction = SimpleNamespace(id=1, guild_id=101, bot=bot, send=AsyncMock())
        with patch.object(cog, "_action", new_callable=AsyncMock) as action, patch.object(
            cog.solo, "open", new_callable=AsyncMock
        ) as open_solo:
            await RpgCommands.rpg_adventure.callback(cog, interaction, "force", "normal", 10)
            action.assert_awaited_once_with(interaction, "duel", "force", stake=10)
            action.reset_mock()
            await RpgCommands.rpg_adventure.callback(cog, interaction, None, "hard", None)
            open_solo.assert_awaited_once_with(interaction, "hard")
            await RpgCommands.rpg_adventure.callback(cog, interaction, "force", "hard", 10)
        action.assert_not_awaited()
        self.assertIn("Уберите параметр сложности", interaction.send.await_args.args[0])

    async def test_recipes_and_craft_suggestions_reflect_players_research(self):
        hero = new_player("Веста", "guardian")
        bot = SimpleNamespace(async_db=SimpleNamespace(session_factory=None))
        cog = RpgCommands(bot)
        cog.storage = SimpleNamespace(get=AsyncMock(return_value=hero))
        interaction = SimpleNamespace(
            id=1, guild_id=101, author=SimpleNamespace(id=202), bot=bot, send=AsyncMock(),
            data=SimpleNamespace(name="rpg", options=[SimpleNamespace(name="craft", options=[])]),
        )
        await RpgCommands.rpg_recipes.callback(cog, interaction)
        self.assertIn("Открытие рецептов", interaction.send.await_args.args[0])
        self.assertTrue(interaction.send.await_args.kwargs["ephemeral"])

        before = await cog.autocomplete_choice(interaction, "оберег")
        self.assertEqual(list(before.values()), ["study_ward_tonic"])
        hero["known_recipes"] = ["ward_tonic"]
        after = await cog.autocomplete_choice(interaction, "оберег")
        self.assertEqual(list(after.values()), ["ward_tonic"])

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

    async def test_class_change_waits_for_confirmation_and_runs_once(self):
        hero = new_player("Веста", "guardian")
        bot = SimpleNamespace(async_db=SimpleNamespace(session_factory=None), logger=Mock())
        cog = RpgCommands(bot)
        cog.storage = SimpleNamespace(
            get=AsyncMock(return_value=hero),
            mutate=AsyncMock(side_effect=lambda guild, user, action: action(hero)),
        )
        interaction = SimpleNamespace(id=1, guild_id=101, author=SimpleNamespace(id=202), bot=bot, send=AsyncMock())
        await RpgCommands.rpg_class.callback(cog, interaction, "mystic")
        cog.storage.mutate.assert_not_awaited()
        self.assertTrue(interaction.send.await_args.kwargs["ephemeral"])
        view = interaction.send.await_args.kwargs["view"]

        clicks = [
            SimpleNamespace(
                id=number, bot=bot, guild_id=101, author=interaction.author,
                response=SimpleNamespace(defer=AsyncMock()), edit_original_response=AsyncMock(),
            )
            for number in (2, 3)
        ]
        await asyncio.gather(*(view.confirm.callback(click) for click in clicks))
        cog.storage.mutate.assert_awaited_once()
        self.assertEqual(cog.storage.mutate.await_args.args[:2], (101, 202))
        self.assertEqual(hero["role"], "mystic")
        self.assertEqual(sum(click.edit_original_response.await_count for click in clicks), 1)

    async def test_class_change_rejects_stale_confirmation(self):
        hero = new_player("Веста", "guardian")
        bot = SimpleNamespace(async_db=SimpleNamespace(session_factory=None), logger=Mock())
        cog = RpgCommands(bot)
        cog.storage = SimpleNamespace(
            get=AsyncMock(return_value=hero),
            mutate=AsyncMock(side_effect=lambda guild, user, action: action(hero)),
        )
        interaction = SimpleNamespace(id=1, guild_id=101, author=SimpleNamespace(id=202), bot=bot, send=AsyncMock())
        await RpgCommands.rpg_class.callback(cog, interaction, "mystic")
        view = interaction.send.await_args.kwargs["view"]
        hero["role"] = "scout"
        interaction.response = SimpleNamespace(defer=AsyncMock())
        interaction.edit_original_response = AsyncMock()
        await view.confirm.callback(interaction)
        self.assertEqual(hero["role"], "scout")
        self.assertIn("Класс уже изменился", interaction.edit_original_response.await_args.kwargs["content"])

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
