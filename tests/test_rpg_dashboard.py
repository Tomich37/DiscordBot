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
            get_channel=AsyncMock(return_value=None),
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
        for line in ("Итоги похода", "Лёгкая сложность", "<@20>", "Камышовый краб", "Опыт +", "/rpg profile"):
            self.assertIn(line, report.args[0])
        self.assertEqual(report.kwargs["allowed_mentions"].to_dict(), {"parse": []})

        pack = (await self.click(panel["view"], "Сумка")).edit_original_response.await_args.kwargs["view"]
        opened = await self.click(pack, "Открыть: Опечатанный ларец")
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

    async def test_profile_shop_opens_product_list_in_private_reply(self):
        home = await self.create_from_profile()
        more = (await self.click(home, "Ещё")).edit_original_response.await_args.kwargs["view"]
        interaction = await self.click(more, "Лавка")
        interaction.response.defer.assert_awaited_once_with(with_message=True, ephemeral=True)
        shop = interaction.edit_original_response.await_args
        self.assertIn("Монеты: **14**", shop.args[0])
        self.assertIn("**Штормовой плащ** · 28 мон.\nКорпус · Защита +2, Выносливость +3", shop.args[0])
        self.assertIn("Сейчас: пусто\n> Если надеть: Защита +2, Выносливость +3", shop.args[0])
        picker = next(item for item in shop.kwargs["view"].children if getattr(item, "placeholder", None) == "Выберите товар")
        self.assertIn("Полевая мазь · 8 мон.", {option.label for option in picker.options})
        self.assertNotIn(interaction.id, self.bot._deferred_interactions)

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
        more = (await self.click(home, "Ещё")).edit_original_response.await_args.kwargs["view"]
        view = (await self.click(more, "Таланты")).edit_original_response.await_args.kwargs["view"]
        self.assertIn("• **Ур. 15** — Путы · Активный\n• **Ур. 35** — Лёгкий шаг · Пассивный", view.text)
        self.assertIn("✓ **Острый взгляд** — Пассивно: +1", view.text)
        self.assertEqual([item.label for item in view.children], ["К герою"])
        self.cog.storage.mutate.assert_not_awaited()

    async def test_train_attribute_directly_from_profile(self):
        home = await self.create_from_profile()
        self.player["skill_points"] = 1
        more = (await self.click(home, "Ещё")).edit_original_response.await_args.kwargs["view"]
        profile = (await self.click(more, "Характеристики")).edit_original_response.await_args.kwargs["view"]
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
