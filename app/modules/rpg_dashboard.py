"""Личный экран RPG и быстрые действия для первого похода."""

import asyncio
import time

import disnake

from app.modules import rpg_game
from app.modules.interaction_response import defer_interaction, send_interaction_response
from app.modules.rpg_channel import allow_component
from app.modules.rpg_market import MarketLauncher
from app.modules.rpg_solo_game import JOURNEY_KEY
from app.modules.rpg_talents import TREES, known_talents


_NO_MENTIONS = disnake.AllowedMentions.none()
_NEW_HERO = "Создайте героя, чтобы отправиться в первый поход."
_ROLE_HINTS = {
    "guardian": "Сила · прикрывает отряд",
    "scout": "Смекалка · бьёт по слабым местам",
    "mystic": "Оберег · лечит раненых союзников",
}
_DIFFICULTY_HINTS = {
    "easy": "Меньше риска и скромнее награда",
    "normal": "Обычный риск и награда",
    "hard": "Больше риска, выше награда, шанс редкого ларца",
}
_CHESTS = (("cache", "normal"), ("rare_cache", "rare"), ("epic_cache", "epic"))


async def open_dashboard(inter, storage, expedition, quest, rest, solo):
    player = await storage.get(inter.guild_id, inter.author.id)
    view = Dashboard(storage, expedition, quest, rest, solo, inter.guild_id, inter.author.id, player)
    await send_interaction_response(inter, view.text, view=view, ephemeral=True, allowed_mentions=_NO_MENTIONS)


class Dashboard(disnake.ui.View):
    def __init__(self, storage, expedition, quest, rest, solo, guild_id, author_id, player, *, page="home", notice=None, difficulty="easy"):
        super().__init__(timeout=300)
        self.storage = storage
        self.expedition = expedition
        self.quest = quest
        self.rest = rest
        self.solo = solo
        self.key = (guild_id, author_id)
        self.difficulty = difficulty
        self.lock = asyncio.Lock()
        self.text = self._prepare(player, page)
        if notice:
            self.text = f"{notice}\n\n{self.text}"

    def _button(self, label, action, *, primary=False):
        style = disnake.ButtonStyle.primary if primary else disnake.ButtonStyle.secondary
        button = disnake.ui.Button(label=label, style=style)

        async def click(inter):
            await self._handle(inter, action)

        button.callback = click
        self.add_item(button)

    def _prepare(self, player, page):
        if player is None:
            self._button("Создать героя", "create", primary=True)
            return _NEW_HERO

        rpg_game.sync_health(player)
        bag = player["inventory"]
        if page == "journey":
            current = player.get(JOURNEY_KEY)
            self._button("Продолжить поход" if current else "Начать поход", "solo", primary=True)
            self._button("Карта", "expedition")
            self._button("К герою", "home")
            if current:
                return "**В поход**\nУ вас уже есть поход. Откройте его, чтобы сделать следующий ход или отступить."
            self._difficulty_picker()
            return (
                f"**В поход** · сложность: **{rpg_game.DIFFICULTIES[self.difficulty]}**\n"
                "Сначала вы увидите противника или находку, затем выберете действие."
            )
        if page == "pack":
            self._button("Снаряжение", "gear")
            for key, rarity in _CHESTS:
                if bag.get(key):
                    self._button(f"Открыть: {rpg_game.ITEMS[key].name}", f"chest:{rarity}", primary=True)
            if bag.get("glowleaf", 0) >= 2:
                self._button("Сделать мазь", "craft", primary=True)
            if bag.get("salve") and rpg_game.health_status(player, time.time())[0] < player["max_hp"]:
                self._button("Применить мазь", "use")
            self._button("К герою", "home")
            hint = "\n\nИз двух светолистов можно сделать полевую мазь." if bag.get("glowleaf", 0) >= 2 else ""
            return rpg_game.inventory(player) + hint
        if page == "gear":
            return self._gear_page(player)
        if page == "party":
            self._button("Открыть квест", "quest", primary=True)
            self._button("К герою", "home")
            return "**Отряд**\nОткройте сбор в канале и дождитесь хотя бы ещё одного игрока с героем."
        if page == "more":
            self._button("Лавка", "shop")
            self._button("Спутник", "companion")
            self._button("Характеристики", "details")
            self._button("Таланты", "talents", primary=True)
            self._button("К герою", "home")
            return "**Другие действия**\nДля сделок с игроками используйте `/rpg trade`."
        if page == "talents":
            return self._talent_page(player)
        if page == "companion":
            self._button("К герою", "home")
            if player.get("companion"):
                return rpg_game.companion_status(player) + "\n\nОтправить спутника или забрать находки можно через `/rpg companion`."
            return "Спутника можно выбрать через `/rpg companion adopt`. Он будет приносить материалы."
        if page == "details":
            return self._attributes_page(player)

        self._button("В поход", "journey", primary=True)
        self._button("Сумка", "pack")
        self._button("Отряд", "party")
        if player["hp"] < player["max_hp"] or player.get("rest"):
            self._button("Отдохнуть", "rest")
        self._button("Ещё", "more")
        hp, _ = rpg_game.health_status(player, time.time())
        return (
            f"**{player['name']}** — {rpg_game.ROLES[player['role']]} · уровень {player['level']}\n"
            f"Здоровье {hp}/{player['max_hp']} · Монеты {player['coins']}"
        )

    def _talent_page(self, player):
        role = player["role"]
        known = known_talents(player)
        tree = TREES[role]
        lines = [f"**Таланты · {rpg_game.ROLES[role]}** · ур. **{player['level']}**"]
        power = rpg_game.talent_attribute_power(player)
        lines.extend(
            f"✓ **{tree[key].name}** — {tree[key].description(player['level'], known, attribute_power=power)}"
            for key in known
        )
        upcoming = [
            f"• **Ур. {talent.level}** — {talent.name} · {'Активный' if talent.cooldown else 'Пассивный'}"
            for talent in tree.values() if talent.level > player["level"]
        ]
        if upcoming:
            lines.extend(("", "**Откроются позже**", *upcoming))
        main = rpg_game.ATTRIBUTES[rpg_game.ROLE_APPROACH[role]]
        lines.extend(("", f"Уровень открывает таланты. {main} усиливает активные умения класса."))
        self._button("К герою", "home")
        return "\n".join(lines)

    def _attributes_page(self, player):
        self._button("К герою", "home")
        text = rpg_game.profile(player)
        if not player["skill_points"]:
            return text
        if player.get(JOURNEY_KEY) or player.get("active_quest_id"):
            return f"{text}\nРаспределить очки можно после возвращения."

        picker = disnake.ui.StringSelect(
            placeholder="Куда вложить 1 очко?", row=1,
            options=[
                disnake.SelectOption(label=label, value=key, description=rpg_game.ATTRIBUTE_HINTS[key])
                for key, label in rpg_game.ATTRIBUTES.items()
            ],
        )

        async def train(inter):
            values = inter.values or []
            if len(values) != 1 or values[0] not in rpg_game.ATTRIBUTES:
                await inter.response.send_message("Выберите характеристику из списка.", ephemeral=True)
                return
            await self._handle(inter, "details", operation=lambda current: rpg_game.act(current, "train", values[0]))

        picker.callback = train
        self.add_item(picker)
        return text

    def _difficulty_picker(self):
        select = disnake.ui.StringSelect(
            placeholder="Изменить сложность", row=1,
            options=[
                disnake.SelectOption(
                    label=label, value=key, description=_DIFFICULTY_HINTS[key], default=self.difficulty == key,
                )
                for key, label in rpg_game.DIFFICULTIES.items()
            ],
        )

        async def change(inter):
            values = inter.values or []
            if len(values) != 1 or values[0] not in rpg_game.DIFFICULTIES:
                await inter.response.send_message("Выберите сложность из списка.", ephemeral=True)
                return
            await self._handle(inter, f"difficulty:{values[0]}")

        select.callback = change
        self.add_item(select)

    def _gear_page(self, player):
        self._button("К сумке", "pack")
        lines = ["**Снаряжение**", *rpg_game.equipment_lines(player, by_location=True)]
        if player.get(JOURNEY_KEY) or player.get("active_quest_id"):
            return "\n".join([*lines, "", "Экипировку можно поменять после возвращения."])
        equipped = player["equipment"].copy()
        wear = []
        for key in rpg_game.action_choices(player, "equip"):
            item = rpg_game.ITEMS[key]
            location = rpg_game.equipment_location(item)
            wear.append(disnake.SelectOption(
                label=item.name, value=key, description=f"{location} · {rpg_game.equipment_bonus_text(item)}",
            ))
        remove = [
            disnake.SelectOption(
                label=rpg_game.ITEMS[key].name, value=slot,
                description=rpg_game.equipment_location(rpg_game.ITEMS[key]),
            )
            for slot, key in equipped.items()
        ]
        if wear:
            self._gear_picker("Надеть из сумки", "equip", wear, equipped, row=1)
        if remove:
            self._gear_picker("Снять с героя", "unequip", remove, equipped, row=2)
        if not wear and not remove:
            lines.extend(("", "Здесь появятся варианты, когда найдёте оружие или защиту."))
        return "\n".join(lines)

    def _gear_picker(self, placeholder, action, options, equipped, *, row):
        select = disnake.ui.StringSelect(placeholder=placeholder, options=options, row=row)
        allowed = {option.value for option in options}

        async def change(inter):
            values = inter.values or []
            if len(values) != 1 or values[0] not in allowed:
                await inter.response.send_message("Выберите предмет из списка.", ephemeral=True)
                return

            def change_equipment(player):
                if player["equipment"] != equipped:
                    raise rpg_game.RpgError("Экипировка уже изменилась. Выберите предмет в обновлённом списке.")
                return rpg_game.act(player, action, values[0])

            await self._handle(inter, "gear", operation=change_equipment)

        select.callback = change
        self.add_item(select)

    def _next(self, player, page, notice=None, difficulty=None):
        return Dashboard(
            self.storage, self.expedition, self.quest, self.rest, self.solo, *self.key,
            player, page=page, notice=notice, difficulty=difficulty or self.difficulty,
        )

    async def interaction_check(self, inter):
        if (inter.guild_id, inter.author.id) == self.key:
            return await allow_component(inter, self.storage)
        await inter.response.send_message("Этот экран открыт для другого игрока.", ephemeral=True)
        return False

    async def _handle(self, inter, action, *, operation=None):
        if self.is_finished():
            return
        if action == "create":
            await inter.response.send_modal(CreateHero(self))
            return

        new_message = action in {"solo", "expedition", "quest", "rest", "shop"}
        if not await defer_interaction(
            inter, inter.bot.logger, "кнопки главного экрана RPG",
            with_message=new_message, **({"ephemeral": True} if new_message else {}),
        ):
            return
        if new_message:
            if action == "shop":
                view = MarketLauncher(self.storage, *self.key)
                await inter.edit_original_response(content=rpg_game.shop(), view=view)
                return
            # Контроллеры отвечают через общий помощник и редактируют личный отложенный ответ.
            inter.bot._deferred_interactions[inter.id] = True
            try:
                if action == "solo":
                    await self.solo.open(inter, self.difficulty)
                elif action == "expedition":
                    await self.expedition.open(inter)
                elif action == "quest":
                    await self.quest.open(inter, start_new=True)
                else:
                    await self.rest.open(inter)
            finally:
                inter.bot._deferred_interactions.pop(inter.id, None)
            return

        async with self.lock:
            if self.is_finished():
                return
            page, notice, difficulty = action, None, None
            if operation is not None:
                notice = await self._play(operation)
            elif action.startswith("difficulty:"):
                page, difficulty = "journey", action.split(":", 1)[1]
            elif action == "craft":
                page, notice = "pack", await self._play(lambda player: rpg_game.act(player, "craft", "salve"))
            elif action == "use":
                page, notice = "pack", await self._play(lambda player: rpg_game.act(player, "use", "salve"))
            elif action.startswith("chest:"):
                rarity = action.split(":", 1)[1]
                page, notice = "pack", await self._play(lambda player: rpg_game.act(player, "chest", rarity))
            player = await self.storage.get(*self.key)
            view = self._next(player, page, notice, difficulty)
            await inter.edit_original_response(content=view.text, view=view, allowed_mentions=_NO_MENTIONS)
            self.stop()

    async def _play(self, operation):
        try:
            return await self.storage.mutate(*self.key, operation)
        except rpg_game.RpgError as error:
            return str(error)


class CreateHero(disnake.ui.Modal):
    def __init__(self, dashboard):
        self.dashboard = dashboard
        super().__init__(
            title="Создать героя",
            components=[
                disnake.ui.Label("Имя героя", disnake.ui.TextInput(custom_id="name", min_length=2, max_length=24)),
                disnake.ui.Label("Класс", disnake.ui.StringSelect(
                    custom_id="role",
                    options=[
                        disnake.SelectOption(label=label, value=key, description=_ROLE_HINTS[key])
                        for key, label in rpg_game.ROLES.items()
                    ],
                )),
            ],
        )

    async def callback(self, inter):
        dashboard = self.dashboard
        if (inter.guild_id, inter.author.id) != dashboard.key:
            await inter.response.send_message("Эта форма открыта для другого игрока.", ephemeral=True)
            return
        if not await allow_component(inter, dashboard.storage):
            return
        if not await defer_interaction(inter, inter.bot.logger, "создания героя RPG", with_message=True, ephemeral=True):
            return
        values = inter.values
        roles = values.get("role") or []
        try:
            player = rpg_game.new_player(values.get("name", ""), roles[0] if roles else "")
        except rpg_game.RpgError as error:
            view = dashboard._next(None, "home", str(error))
        else:
            created = await dashboard.storage.create(*dashboard.key, player)
            if not created:
                player = await dashboard.storage.get(*dashboard.key)
            notice = "Герой готов. Нажмите «В поход»." if created else "У вас уже есть герой на этом сервере."
            view = dashboard._next(player, "home", notice)
        await inter.edit_original_response(content=view.text, view=view, allowed_mentions=_NO_MENTIONS)
