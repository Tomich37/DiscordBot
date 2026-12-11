"""Личный экран RPG и быстрые действия для первого похода."""

import asyncio
import time

import disnake

from app.modules import rpg_game
from app.modules.interaction_response import defer_interaction, send_interaction_response
from app.modules.rpg_channel import allow_component
from app.modules.rpg_expedition_game import EXPEDITION_ROUTES
from app.modules.rpg_forms import ActionForm
from app.modules.rpg_help import TUTORIAL_PAGES
from app.modules.rpg_loot_filter_ui import open_loot_filter
from app.modules.rpg_market import open_shop
from app.modules.rpg_party import launch_party
from app.modules.rpg_quest_game import QUEST_ROUTES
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
_DEAL_GROUPS = {"gear": "Снаряжение", "other": "Другие предметы"}


async def open_dashboard(inter, storage, expedition, quest, rest, solo, *, page="home"):
    player = await storage.get(inter.guild_id, inter.author.id)
    if player is None and page != "home":
        await send_interaction_response(inter, "Сначала создайте героя через `/rpg profile`.", ephemeral=True)
        return
    view = Dashboard(storage, expedition, quest, rest, solo, inter.guild_id, inter.author.id, player, page=page)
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
        self.player = player
        self.lock = asyncio.Lock()
        self.text = self._prepare(player, page)
        if notice:
            self.text = f"{notice}\n\n{self.text}"

    def _button(self, label, action, *, primary=False, row=None):
        style = disnake.ButtonStyle.primary if primary else disnake.ButtonStyle.secondary
        button = disnake.ui.Button(label=label, style=style, row=row)

        async def click(inter):
            await self._handle(inter, action)

        button.callback = click
        self.add_item(button)

    def _prepare(self, player, page):
        if page.startswith("tutorial:"):
            index = int(page.split(":")[1])
            title, text = TUTORIAL_PAGES[index]
            if index:
                self._button("Назад", f"tutorial:{index - 1}")
            if index < len(TUTORIAL_PAGES) - 1:
                self._button("Дальше", f"tutorial:{index + 1}", primary=True)
            self._button("К герою", "home")
            return f"**{title}**\n{text}"
        if player is None:
            self._button("Создать героя", "create", primary=True)
            self._button("Как играть", "tutorial:0")
            return _NEW_HERO

        rpg_game.sync_health(player)
        bag = player["inventory"]
        if page == "world":
            self._button("В поход", "journey", primary=True)
            self._button("Экспедиция", "expeditions")
            self._button("Квесты", "party")
            self._button("Отдохнуть", "rest")
            self._picker("Поиск материалов", rpg_game.LOCATIONS, "explore", row=1, game_action=True, page=page)
            return "**Мир RPG**"
        if page == "journey":
            current = player.get(JOURNEY_KEY)
            self._button("Продолжить поход" if current else "Начать поход", "solo", primary=True)
            self._button("К миру", "world")
            if current:
                return "**В поход**\nУ вас уже есть поход. Откройте его, чтобы сделать следующий ход или отступить."
            self._difficulty_picker()
            return (
                f"**В поход** · сложность: **{rpg_game.DIFFICULTIES[self.difficulty]}**\n"
                "Сначала вы увидите противника или находку, затем выберете действие."
            )
        if page == "expeditions":
            self._button("Открыть карту", "expedition", primary=True)
            self._button("К миру", "world")
            self._picker("Маршрут экспедиции", EXPEDITION_ROUTES, "expedition", row=1)
            return "**Экспедиция**\nОткройте сохранённую карту или выберите маршрут новой вылазки."
        if page == "pack" or page.startswith("pack:"):
            count = rpg_game.inventory_page_count(player)
            current = min(int(page.split(":")[1]) if ":" in page else 0, count - 1)
            self._button("Снаряжение", "gear")
            self._button("Рецепты", "recipes")
            self._button("Фильтр добычи", "filter")
            chests = {rarity: bag[key] for rarity, key in rpg_game.CHEST_ITEMS.items() if bag.get(key)}
            if sum(chests.values()) == 1:
                self._button("Открыть ларец", f"chest:{next(iter(chests))}", primary=True)
            elif chests:
                self._button("Открыть ларцы", "form:chest", primary=True)
            self._button("К герою", "home")
            self._picker("Использовать расходник", rpg_game.action_choices(player, "use"), "use", row=1, game_action=True, page=page)
            if current > 0:
                self._button("← Предыдущая", f"pack:{current - 1}", row=2)
            if current + 1 < count:
                self._button("Следующая →", f"pack:{current + 1}", row=2)
            return rpg_game.inventory(player, current)
        if page == "recipes":
            self._button("К сумке", "pack")
            self._picker("Изготовить или изучить рецепт", rpg_game.action_choices(player, "craft"), "craft", row=1, game_action=True, page=page)
            return rpg_game.recipes(player)
        if page == "gear":
            return self._gear_page(player)
        if page == "party":
            self._button("Открыть квест", "quest", primary=True)
            self._button("Совместная вылазка", "group")
            self._button("К миру", "world")
            self._picker("Маршрут нового квеста", QUEST_ROUTES, "quest", row=1)
            return "**Отряд**\nОткройте текущий квест или выберите маршрут для нового сбора. Для старта нужны хотя бы два героя."
        if page == "trade":
            self._button("Лавка", "shop", primary=True)
            self._button("Перевести монеты", "form:transfer")
            sale_items = rpg_game.action_choices(player, "sell")
            if sale_items:
                self._button("Предложить обмен", "exchange:all:other")
                if len(sale_items) <= 25:
                    self._button("Предложить продажу", "form:sale")
                    self._picker("Продать в лавку", sale_items, "sell", row=1, game_action=True, page=page)
                else:
                    self._button("Предложить продажу", "sale_groups")
                    for row, (group, label) in enumerate(_DEAL_GROUPS.items(), start=1):
                        options = {key: text for key, text in sale_items.items() if rpg_game.item_group(key) == group}
                        self._picker(f"Продать в лавку · {label.lower()}", options, "sell", row=row, game_action=True, page=page)
            return f"**Торговля**\nМонеты: **{player['coins']}**."
        if page == "sale_groups":
            self._button("К торговле", "trade")
            for group, label in _DEAL_GROUPS.items():
                self._button(label, f"form:sale:{group}")
            return "**Продажа игроку**\nВыберите категорию товара."
        if page.startswith("exchange:"):
            _, offer, request = page.split(":")
            offers = rpg_game.action_choices(player, "sell")
            self._button("К торговле", "trade")
            if not offers:
                return "**Обмен**\nВ сумке пока нет предметов для обмена."
            if len(offers) > 25:
                offer = "gear" if offer == "all" else offer
                self._picker("Категория предмета из сумки", _DEAL_GROUPS, f"exchange_offer:{request}", row=1)
            self._picker("Категория предмета взамен", _DEAL_GROUPS, f"exchange_request:{offer}", row=2)
            self._button("Выбрать предметы", f"form:exchange:{offer}:{request}", primary=True)
            return f"**Обмен**\nОтдаёте · {_DEAL_GROUPS.get(offer, 'Из сумки')}\nПолучаете · {_DEAL_GROUPS[request]}"
        if page == "talents":
            return self._talent_page(player)
        if page == "companion":
            self._button("К герою", "home")
            if player.get("companion"):
                returns = player["companion"].get("returns_at")
                if returns is None:
                    self._button("Отправить за припасами", "companion_send")
                elif returns <= time.time():
                    self._button("Забрать припасы", "companion_collect")
                else:
                    self._button("Обновить", "companion")
                return rpg_game.companion_status(player)
            self._picker("Выбрать спутника", rpg_game.choices("companion_adopt"), "companion_adopt", row=1, game_action=True, page=page)
            return "**Спутник**\nСпутник приносит материалы и помогает в отряде."
        if page == "classes":
            self._button("Назад", "details")
            self._picker("Выбрать новый класс", {key: name for key, name in rpg_game.ROLES.items() if key != player["role"]}, "class_preview", row=1)
            return f"**Смена класса**\nСейчас — {rpg_game.ROLES[player['role']]}. Уровень и предметы сохранятся."
        if page.startswith("class_preview:"):
            role = page.split(":")[1]
            self._button("Подтвердить смену", f"class_change:{role}:{player['role']}", primary=True)
            self._button("Отмена", "classes")
            return f"Сменить класс с «{rpg_game.ROLES[player['role']]}» на «{rpg_game.ROLES[role]}»? Менять класс можно раз в час."
        if page == "details":
            return self._attributes_page(player)

        self._button("Сумка", "pack", primary=True)
        self._button("Характеристики", "details")
        self._button("Таланты", "talents")
        self._button("Спутник", "companion")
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
        self._button("Подготовить умение", "ability")
        return "\n".join(lines)

    def _attributes_page(self, player):
        self._button("К герою", "home")
        self._button("Сменить класс", "classes")
        self._button("Рейтинг", "ranking")
        self._button("Как играть", "tutorial:0")
        text = rpg_game.profile(player)
        if not player["skill_points"]:
            return text
        if player.get(JOURNEY_KEY) or player.get("active_quest_id"):
            return f"{text}\nРаспределить очки можно после возвращения."
        if player["skill_points"] > 1:
            self._button("Вложить несколько очков", "form:train")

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

    def _picker(self, placeholder, labels, action, *, row, game_action=False, page=None):
        if not labels:
            return
        picker = disnake.ui.StringSelect(placeholder=placeholder, row=row, options=[
            disnake.SelectOption(label=label[:100], value=key) for key, label in labels.items()
        ])

        async def change(inter):
            values = inter.values or []
            if len(values) != 1 or values[0] not in labels:
                await inter.response.send_message("Выберите вариант из списка.", ephemeral=True)
                return
            if game_action:
                await self._handle(inter, page, operation=lambda player: rpg_game.act(player, action, values[0]))
            else:
                await self._handle(inter, f"{action}:{values[0]}")

        picker.callback = change
        self.add_item(picker)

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
                label=item.name, value=key,
                description=f"{location} · {rpg_game.equipment_bonus_text(item)} · {rpg_game.item_rarity(key)}"[:100],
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
        if action.startswith("form:"):
            _, form, *groups = action.split(":")
            await inter.response.send_modal(ActionForm(self, form, self.player, *groups))
            return

        launch, _, route = action.partition(":")
        new_message = launch in {"solo", "expedition", "quest", "rest", "shop", "group", "filter"}
        if not await defer_interaction(
            inter, inter.bot.logger, "кнопки главного экрана RPG",
            with_message=new_message, **({"ephemeral": True} if new_message else {}),
        ):
            return
        if new_message:
            # Контроллеры отвечают через общий помощник и редактируют личный отложенный ответ.
            inter.bot._deferred_interactions[inter.id] = True
            try:
                if action == "solo":
                    await self.solo.open(inter, self.difficulty)
                elif launch == "expedition":
                    await self.expedition.open(inter, **({"route": route} if route else {}))
                elif launch == "quest":
                    await self.quest.open(inter, start_new=bool(route), route=route or None)
                elif action == "shop":
                    await open_shop(inter, self.storage)
                elif action == "group":
                    await launch_party(inter, self.storage)
                elif action == "filter":
                    await open_loot_filter(inter, self.storage)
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
            elif action.startswith("chest:"):
                rarity = action.split(":", 1)[1]
                page, notice = "pack", await self._play(lambda player: rpg_game.act(player, "chest", rarity))
            elif launch == "exchange_offer":
                request, offer = route.split(":")
                page = f"exchange:{offer}:{request}"
            elif launch == "exchange_request":
                offer, request = route.split(":")
                page = f"exchange:{offer}:{request}"
            elif action in {"companion_send", "companion_collect", "ability"}:
                page = "talents" if action == "ability" else "companion"
                notice = await self._play(lambda player: rpg_game.act(player, action))
            elif action.startswith("class_change:"):
                _, role, old_role = action.split(":")

                def change_class(player):
                    if player["role"] != old_role:
                        raise rpg_game.RpgError("Класс уже изменился. Выберите его заново.")
                    return rpg_game.act(player, "class", role)

                page, notice = "details", await self._play(change_class)
            elif action == "ranking":
                page = "details"
                leaders = await self.storage.leaderboard(self.key[0])
                rows = [f"{index}. **{p['name']}** — уровень {p['level']}, опыт {p['xp']}" for index, p in enumerate(leaders, 1)]
                notice = "\n".join(["**Рейтинг героев**", *(rows or ["На сервере ещё нет персонажей."])])
            await self._show(inter, page, notice, difficulty)
            self.stop()

    async def _show(self, inter, page, notice=None, difficulty=None):
        player = await self.storage.get(*self.key)
        view = self._next(player, page, notice, difficulty)
        await inter.edit_original_response(content=view.text, view=view, allowed_mentions=_NO_MENTIONS)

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
            notice = "Герой готов. Откройте `/rpg world` для первого похода." if created else "У вас уже есть герой на этом сервере."
            view = dashboard._next(player, "home", notice)
        await inter.edit_original_response(content=view.text, view=view, allowed_mentions=_NO_MENTIONS)
