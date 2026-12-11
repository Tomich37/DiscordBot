import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import disnake

from app.modules.cogs.rpg_commands import RpgCommands
from app.modules.rpg_game import ITEMS, ROLES, equipment_bonus_text, equipment_location


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.player = None
        self.bot = SimpleNamespace(
            logger=Mock(), async_db=SimpleNamespace(session_factory=None), _deferred_interactions={},
        )
        self.cog = RpgCommands(self.bot)
        self.cog.storage = SimpleNamespace(
            get_channel=AsyncMock(return_value=None),
            get=AsyncMock(side_effect=lambda *_: self.player),
            leaderboard=AsyncMock(return_value=[]),
            create=AsyncMock(side_effect=self.create_player),
            mutate=AsyncMock(side_effect=lambda guild, user, action: action(self.player)),
        )
        self.cog.solo.storage = self.cog.storage
        self.cog.rest.storage = self.cog.storage

    def create_player(self, guild, user, player):
        if self.player is not None:
            return False
        self.player = player
        return True

    def interaction(self, user_id=20):
        return SimpleNamespace(
            id=1, guild_id=10, author=SimpleNamespace(id=user_id), bot=self.bot,
            channel_id=30,
            response=SimpleNamespace(defer=AsyncMock(), send_modal=AsyncMock(), send_message=AsyncMock()),
            channel=SimpleNamespace(id=30, send=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()),
            send=AsyncMock(), edit_original_response=AsyncMock(),
        )

    async def click(self, view, label):
        inter = self.interaction()
        button = next(button for button in view.children if getattr(button, "label", None) == label)
        await button.callback(inter)
        return inter

    async def select(self, view, placeholder, value):
        picker = next(item for item in view.children if getattr(item, "placeholder", None) == placeholder)
        inter = self.interaction()
        inter.values = [value]
        await picker.callback(inter)
        return inter

    async def create_from_profile(self):
        command = self.interaction()
        await RpgCommands.rpg_profile.callback(self.cog, command)
        self.assertTrue(command.send.await_args.kwargs["ephemeral"])
        view = command.send.await_args.kwargs["view"]
        self.assertEqual([button.label for button in view.children], ["Создать героя", "Как играть"])
        click = await self.click(view, "Создать героя")
        click.response.defer.assert_not_awaited()
        modal = click.response.send_modal.await_args.args[0]
        self.assertEqual({option.value for option in modal.components[1].component.options}, set(ROLES))
        submit = self.interaction()
        submit.values = {"name": "Мира", "role": ["scout"]}
        await modal.callback(submit)
        submit.response.defer.assert_awaited_once_with(with_message=True, ephemeral=True)
        return submit.edit_original_response.await_args.kwargs["view"]

    async def open_menu(self, command):
        inter = self.interaction()
        await command.callback(self.cog, inter)
        self.assertTrue(inter.send.await_args.kwargs["ephemeral"])
        return inter.send.await_args.kwargs["view"]

    async def test_player_menus_are_separated(self):
        home = await self.create_from_profile()
        world = await self.open_menu(RpgCommands.rpg_world)
        trade = await self.open_menu(RpgCommands.rpg_trade)
        self.assertEqual([item.label for item in home.children], ["Сумка", "Характеристики", "Таланты", "Спутник"])
        self.assertEqual([item.label for item in world.children if hasattr(item, "label")], [
            "В поход", "Экспедиция", "Квесты", "Отдохнуть",
        ])
        self.assertEqual([item.label for item in trade.children if hasattr(item, "label")], [
            "Лавка", "Перевести монеты", "Предложить обмен", "Предложить продажу",
        ])

    async def test_world_and_trade_direct_new_players_to_profile(self):
        for command in (RpgCommands.rpg_world, RpgCommands.rpg_trade):
            with self.subTest(command=command.name):
                inter = self.interaction()
                await command.callback(self.cog, inter)
                inter.send.assert_awaited_once_with("Сначала создайте героя через `/rpg profile`.", ephemeral=True)
        self.cog.storage.mutate.assert_not_awaited()

    async def test_world_opens_existing_rest_and_can_interrupt_it(self):
        await self.create_from_profile()
        self.player["hp"] = 16
        profile = await self.open_menu(RpgCommands.rpg_profile)
        self.assertNotIn("Отдохнуть", [button.label for button in profile.children])
        with patch("app.modules.rpg_game.time.time", return_value=1000):
            world = await self.open_menu(RpgCommands.rpg_world)
            await self.click(world, "Отдохнуть")
        original_rest = self.player["rest"].copy()
        with patch("app.modules.rpg_game.time.time", return_value=1015):
            reopened = await self.click(world, "Отдохнуть")
            self.assertEqual(self.player["rest"], original_rest)
            panel = reopened.edit_original_response.await_args.kwargs
            cancel = self.interaction()
            cancel.data = SimpleNamespace(custom_id=panel["components"][0][1].custom_id)
            await self.cog.rest.on_button(cancel)
        self.assertIn("Привал прерван", cancel.edit_original_response.await_args.kwargs["content"])
        self.assertNotIn("rest", self.player)
        self.assertGreater(self.player["hp"], 16)

    async def test_sell_inventory_item_directly_from_trade_menu(self):
        await self.create_from_profile()
        trade = await self.open_menu(RpgCommands.rpg_trade)
        sold = await self.select(trade, "Продать в лавку", "salve")
        panel = sold.edit_original_response.await_args.kwargs
        self.assertIn("Монеты: **18**", panel["content"])
        self.assertNotIn("salve", self.player["inventory"])

    async def test_full_catalog_fits_inventory_pages_and_trade_menus(self):
        home = await self.create_from_profile()
        self.player["inventory"] = dict.fromkeys(ITEMS, 1)
        pack = (await self.click(home, "Сумка")).edit_original_response.await_args.kwargs["view"]
        pages = [pack.text]
        while any(getattr(item, "label", None) == "Следующая →" for item in pack.children):
            pack = (await self.click(pack, "Следующая →")).edit_original_response.await_args.kwargs["view"]
            pages.append(pack.text)
        self.assertEqual(len(pages), 4)
        self.assertTrue(all(len(page) < 2000 for page in pages))
        self.assertTrue(all(f"{item.name} ×1" in "\n".join(pages) for item in ITEMS.values()))

        trade = await self.open_menu(RpgCommands.rpg_trade)
        sale_pickers = [item for item in trade.children if getattr(item, "placeholder", "").startswith("Продать в лавку")]
        self.assertTrue(all(len(item.options) <= 25 for item in sale_pickers))
        self.assertEqual({option.value for item in sale_pickers for option in item.options}, set(ITEMS))
        exchange = (await self.click(trade, "Предложить обмен")).edit_original_response.await_args.kwargs["view"]
        result = await self.select(exchange, "Категория предмета взамен", "gear")
        exchange = result.edit_original_response.await_args.kwargs["view"]
        form = (await self.click(exchange, "Выбрать предметы")).response.send_modal.await_args.args[0]
        self.assertIn("dawn_scepter", {option.value for option in form.components[3].component.options})

    async def test_adventure_returns_to_world_and_loot_opens_in_profile(self):
        await self.create_from_profile()
        world = await self.open_menu(RpgCommands.rpg_world)
        journey = (await self.click(world, "В поход")).edit_original_response.await_args.kwargs["view"]
        self.cog.storage.mutate.assert_not_awaited()
        with patch("app.modules.rpg_solo_game.random.choice", side_effect=lambda values: values[2]):
            result = await self.click(journey, "Начать поход")
        panel = result.edit_original_response.await_args.kwargs
        self.assertIn("Камышовый краб", panel["content"])
        self.assertNotIn("cache", self.player["inventory"])
        channel = result.channel
        channel.send.assert_not_awaited()
        with patch("app.modules.rpg_solo_game.random.randint", return_value=8):
            for turn in range(2):
                hit = self.interaction()
                hit.channel = channel
                hit.data = SimpleNamespace(custom_id=panel["components"][0][1].custom_id)
                await self.cog.solo.on_button(hit)
                panel = hit.edit_original_response.await_args.kwargs
                self.assertEqual(channel.send.await_count, turn)
        self.assertIn("Поход завершён", panel["content"])
        self.assertEqual(self.player["inventory"]["cache"], 1)
        report = channel.send.await_args
        for line in ("Итоги похода", "Лёгкая сложность", "<@20>", "Камышовый краб", "Опыт +", "`/rpg world` → «В поход»"):
            self.assertIn(line, report.args[0])
        self.assertNotIn("/rpg profile", report.args[0])
        self.assertEqual(report.kwargs["allowed_mentions"].to_dict(), {"parse": []})

        self.assertIn("Мир RPG", panel["content"])
        home = await self.open_menu(RpgCommands.rpg_profile)
        pack = (await self.click(home, "Сумка")).edit_original_response.await_args.kwargs["view"]
        opened = await self.click(pack, "Открыть ларец")
        self.assertIn("Печать", opened.edit_original_response.await_args.kwargs["content"])
        self.assertNotIn("cache", self.player["inventory"])
        self.assertEqual(self.cog.storage.mutate.await_count, 4)

        stale = self.interaction()
        stale.channel = channel
        stale.data = hit.data
        await self.cog.solo.on_button(stale)
        channel.send.assert_awaited_once()
        self.assertTrue(stale.followup.send.await_args.kwargs["ephemeral"])

    async def test_other_player_cannot_use_dashboard(self):
        home = await self.create_from_profile()
        stranger = self.interaction(user_id=99)
        self.assertFalse(await home.interaction_check(stranger))
        stranger.response.send_message.assert_awaited_once()
        self.cog.storage.mutate.assert_not_awaited()

    async def test_trade_shop_opens_product_list_in_private_reply(self):
        await self.create_from_profile()
        trade = await self.open_menu(RpgCommands.rpg_trade)
        interaction = await self.click(trade, "Лавка")
        interaction.response.defer.assert_awaited_once_with(with_message=True, ephemeral=True)
        shop = interaction.edit_original_response.await_args
        self.assertIn("Монеты: **14**", shop.args[0])
        self.assertIn("**Товары дня**", shop.args[0])
        view = shop.kwargs["view"]
        gear = ITEMS[view.daily_goods[0]]
        self.assertIn(
            f"**{gear.name}** · {gear.value} мон. · Обычный\n{equipment_location(gear)} · {equipment_bonus_text(gear)}",
            shop.args[0],
        )
        self.assertIn("Сейчас: пусто\n> Если надеть:", shop.args[0])
        picker = next(item for item in view.children if getattr(item, "placeholder", None) == "Выберите товар")
        self.assertIn("Полевая мазь · 8 мон.", {option.label for option in picker.options})
        self.assertNotIn(interaction.id, self.bot._deferred_interactions)

    async def test_tutorial_can_be_read_before_creating_a_hero(self):
        inter = self.interaction()
        await RpgCommands.rpg_profile.callback(self.cog, inter)
        home = inter.send.await_args.kwargs["view"]
        tutorial = (await self.click(home, "Как играть")).edit_original_response.await_args.kwargs["view"]
        self.assertIn("Создайте героя", tutorial.text)
        next_page = (await self.click(tutorial, "Дальше")).edit_original_response.await_args.kwargs["view"]
        self.assertIn("Сходите в поход", next_page.text)
        self.cog.storage.mutate.assert_not_awaited()

    async def test_class_change_uses_explicit_confirmation(self):
        home = await self.create_from_profile()
        details = (await self.click(home, "Характеристики")).edit_original_response.await_args.kwargs["view"]
        classes = (await self.click(details, "Сменить класс")).edit_original_response.await_args.kwargs["view"]
        selection = await self.select(classes, "Выбрать новый класс", "mystic")
        preview = selection.edit_original_response.await_args.kwargs["view"]
        self.assertEqual(self.player["role"], "scout")
        await self.click(preview, "Подтвердить смену")
        self.assertEqual(self.player["role"], "mystic")

    async def test_batch_chest_form_uses_inventory_and_runs_once(self):
        home = await self.create_from_profile()
        self.player["inventory"]["rare_cache"] = 4
        pack = (await self.click(home, "Сумка")).edit_original_response.await_args.kwargs["view"]
        form = (await self.click(pack, "Открыть ларцы")).response.send_modal.await_args.args[0]
        submit = self.interaction()
        submit.values = {"choice": ["rare"], "amount": "2"}
        await form.callback(submit)
        await form.callback(submit)
        self.assertEqual(self.player["inventory"]["rare_cache"], 2)
        self.cog.storage.mutate.assert_awaited_once()

    async def test_choose_quest_route_from_party_menu(self):
        await self.create_from_profile()
        world = await self.open_menu(RpgCommands.rpg_world)
        party = (await self.click(world, "Квесты")).edit_original_response.await_args.kwargs["view"]
        with patch.object(self.cog.quest, "open", new_callable=AsyncMock) as open_quest:
            inter = await self.select(party, "Маршрут нового квеста", "reef")
        open_quest.assert_awaited_once_with(inter, start_new=True, route="reef")

    async def test_trade_forms_route_to_existing_confirmations(self):
        await self.create_from_profile()
        deals = await self.open_menu(RpgCommands.rpg_trade)
        member = Mock(spec=disnake.Member, id=22, bot=False)
        scenarios = (
            ("Перевести монеты", {"amount": "5"}, "launch_coin_transfer", (member, 5), {}),
            ("Предложить продажу", {"offer": ["salve"], "offer_quantity": "1", "price": "5"},
             "launch_trade", (member, "salve", None, 1, 1), {"price": 5}),
            ("Предложить обмен", {"offer": ["salve"], "offer_quantity": "1", "request": ["copper"], "request_quantity": "2"},
             "launch_trade", (member, "salve", "copper", 1, 2), {"price": None}),
        )
        for label, values, function, args, kwargs in scenarios:
            with self.subTest(label=label), patch(f"app.modules.rpg_forms.{function}", new_callable=AsyncMock) as launch:
                opening = await self.click(deals, label)
                if label == "Предложить обмен":
                    setup = opening.edit_original_response.await_args.kwargs["view"]
                    opening = await self.click(setup, "Выбрать предметы")
                form = opening.response.send_modal.await_args.args[0]
                submit = self.interaction()
                submit.values = values
                submit.resolved_values = {"member": [member]}
                await form.callback(submit)
                launch.assert_awaited_once_with(submit, self.cog.storage, *args, **kwargs)
        self.cog.storage.mutate.assert_not_awaited()

    async def test_companion_adoption_and_departure_work_from_profile(self):
        home = await self.create_from_profile()
        house = (await self.click(home, "Спутник")).edit_original_response.await_args.kwargs["view"]
        adoption = await self.select(house, "Выбрать спутника", "otter")
        companion = adoption.edit_original_response.await_args.kwargs["view"]
        self.assertEqual(self.player["companion"]["kind"], "otter")
        await self.click(companion, "Отправить за припасами")
        self.assertIsNotNone(self.player["companion"]["returns_at"])

    async def test_open_dashboard_and_creation_form_respect_channel_change(self):
        command = self.interaction()
        await RpgCommands.rpg_profile.callback(self.cog, command)
        view = command.send.await_args.kwargs["view"]
        click = await self.click(view, "Создать героя")
        modal = click.response.send_modal.await_args.args[0]
        self.cog.storage.get_channel.return_value = 40

        self.assertFalse(await view.interaction_check(click))
        submit = self.interaction()
        submit.values = {"name": "Мира", "role": ["scout"]}
        await modal.callback(submit)
        self.assertIn("<#40>", submit.response.send_message.await_args.args[0])
        self.cog.storage.create.assert_not_awaited()

    async def test_talent_dashboard_shows_unlocked_effects_and_future_levels(self):
        home = await self.create_from_profile()
        self.player["level"] = 5
        view = (await self.click(home, "Таланты")).edit_original_response.await_args.kwargs["view"]
        self.assertIn("• **Ур. 15** — Путы · Активный\n• **Ур. 35** — Лёгкий шаг · Пассивный", view.text)
        self.assertIn("✓ **Острый взгляд** — Пассивно: +1", view.text)
        self.assertEqual([item.label for item in view.children], ["К герою", "Подготовить умение"])
        self.cog.storage.mutate.assert_not_awaited()

    async def test_train_attribute_directly_from_profile(self):
        home = await self.create_from_profile()
        self.player["skill_points"] = 1
        profile = (await self.click(home, "Характеристики")).edit_original_response.await_args.kwargs["view"]
        picker = next(item for item in profile.children if getattr(item, "placeholder", None) == "Куда вложить 1 очко?")
        selection = self.interaction()
        selection.values = ["endurance"]
        await picker.callback(selection)
        text = selection.edit_original_response.await_args.kwargs["content"]
        self.assertIn("Выносливость 1", text)
        self.assertIn("+2 к максимуму здоровья", text)
        self.assertEqual(self.player["max_hp"], 28)

    async def test_equipment_panel_labels_body_locations_and_reuses_equip_rules(self):
        home = await self.create_from_profile()
        self.player["inventory"].update(tideblade=1, tide_shield=1, coat=1)
        pack = (await self.click(home, "Сумка")).edit_original_response.await_args.kwargs["view"]
        gear = (await self.click(pack, "Снаряжение")).edit_original_response.await_args.kwargs["view"]
        self.assertIn("Корпус — пусто", gear.text)
        wear = next(child for child in gear.children if getattr(child, "placeholder", None) == "Надеть из сумки")
        self.assertEqual({option.value: option.description.split(" · ")[0] for option in wear.options}, {
            "tideblade": "Обе руки", "tide_shield": "Вторая рука", "coat": "Корпус",
        })

        shield = self.interaction()
        shield.values = ["tide_shield"]
        await wear.callback(shield)
        dressed = shield.edit_original_response.await_args.kwargs["view"]
        self.assertIn("Вторая рука — Щит берегового дозора", dressed.text)
        blade = self.interaction()
        blade.values = ["tideblade"]
        await next(child for child in dressed.children if getattr(child, "placeholder", None) == "Надеть из сумки").callback(blade)
        rearmed = blade.edit_original_response.await_args.kwargs["view"]
        self.assertIn("Вторая рука — занято двуручным оружием", rearmed.text)
        self.assertEqual(self.player["inventory"]["tide_shield"], 1)

        remove = self.interaction()
        remove.values = ["weapon"]
        await next(child for child in rearmed.children if getattr(child, "placeholder", None) == "Снять с героя").callback(remove)
        self.assertIn("Основная рука — пусто", remove.edit_original_response.await_args.kwargs["content"])
        self.assertEqual(self.player["inventory"]["tideblade"], 1)

    async def test_outdated_equipment_panel_does_not_remove_replacement(self):
        home = await self.create_from_profile()
        self.player["equipment"]["weapon"] = "spear"
        pack = (await self.click(home, "Сумка")).edit_original_response.await_args.kwargs["view"]
        gear = (await self.click(pack, "Снаряжение")).edit_original_response.await_args.kwargs["view"]
        self.player["equipment"]["weapon"] = "tideblade"

        interaction = self.interaction()
        interaction.values = ["weapon"]
        picker = next(child for child in gear.children if getattr(child, "placeholder", None) == "Снять с героя")
        await picker.callback(interaction)
        self.assertEqual(self.player["equipment"]["weapon"], "tideblade")
        self.assertIn("Экипировка уже изменилась", interaction.edit_original_response.await_args.kwargs["content"])

    async def test_player_can_change_difficulty_before_choosing_an_approach(self):
        await self.create_from_profile()
        world = await self.open_menu(RpgCommands.rpg_world)
        journey = (await self.click(world, "В поход")).edit_original_response.await_args.kwargs["view"]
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
        await self.create_from_profile()
        world = await self.open_menu(RpgCommands.rpg_world)
        journey = (await self.click(world, "Экспедиция")).edit_original_response.await_args.kwargs["view"]
        async def open_map(inter):
            self.assertTrue(self.bot._deferred_interactions[inter.id])
        journey.expedition = SimpleNamespace(open=AsyncMock(side_effect=open_map))
        interaction = await self.click(journey, "Открыть карту")
        journey.expedition.open.assert_awaited_once_with(interaction)
        interaction.response.defer.assert_awaited_once_with(with_message=True, ephemeral=True)
        self.assertEqual(self.bot._deferred_interactions, {})
