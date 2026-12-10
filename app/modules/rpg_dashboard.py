"""Личный экран RPG и быстрые действия для первого похода."""

import asyncio
import time

import disnake

from app.modules import rpg_game
from app.modules.interaction_response import defer_interaction, send_interaction_response
from app.modules.rpg_market import MarketLauncher


_NO_MENTIONS = disnake.AllowedMentions.none()
_NEW_HERO = "Создайте героя, чтобы отправиться в первый поход."
_ROLE_HINTS = {
    "guardian": "Крепкий герой, прикрывает отряд",
    "scout": "Находит слабые места противника",
    "mystic": "Помогает раненым союзникам",
}
_DIFFICULTY_HINTS = {
    "easy": "Меньше риска и скромнее награда",
    "normal": "Обычный риск и награда",
    "hard": "Больше риска, выше награда, шанс редкого ларца",
}
_CHESTS = (("cache", "normal"), ("rare_cache", "rare"), ("epic_cache", "epic"))


async def open_dashboard(inter, storage, expedition, quest, rest):
    player = await storage.get(inter.guild_id, inter.author.id)
    view = Dashboard(storage, expedition, quest, rest, inter.guild_id, inter.author.id, player)
    await send_interaction_response(inter, view.text, view=view, ephemeral=True, allowed_mentions=_NO_MENTIONS)


class Dashboard(disnake.ui.View):
    def __init__(self, storage, expedition, quest, rest, guild_id, author_id, player, *, page="home", notice=None, difficulty="easy"):
        super().__init__(timeout=300)
        self.storage = storage
        self.expedition = expedition
        self.quest = quest
        self.rest = rest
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

        bag = player["inventory"]
        if page == "journey":
            strong_approach = rpg_game.ROLE_APPROACH[player["role"]]
            for key, label in rpg_game.APPROACHES.items():
                self._button(label, f"adventure:{key}", primary=key == strong_approach)
            self._button("Карта", "expedition")
            self._button("К герою", "home")
            self._difficulty_picker()
            return (
                f"**В поход** · сложность: **{rpg_game.DIFFICULTIES[self.difficulty]}**\n"
                f"Выберите подход. У вашего класса бонус к подходу «{rpg_game.APPROACHES[strong_approach]}»."
            )
        if page == "pack":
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
        if page == "party":
            self._button("Открыть квест", "quest", primary=True)
            self._button("К герою", "home")
            return "**Отряд**\nОткройте сбор в канале и дождитесь хотя бы ещё одного игрока с героем."
        if page == "more":
            self._button("Лавка", "shop")
            self._button("Спутник", "companion")
            self._button("Характеристики", "details")
            self._button("К герою", "home")
            return "**Другие действия**\nДля сделок с игроками используйте `/rpg trade`."
        if page == "companion":
            self._button("К герою", "home")
            if player.get("companion"):
                return rpg_game.companion_status(player) + "\n\nОтправить спутника или забрать находки можно через `/rpg companion`."
            return "Спутника можно выбрать через `/rpg companion adopt`. Он будет приносить материалы."
        if page == "details":
            self._button("К герою", "home")
            return rpg_game.profile(player)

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

    def _next(self, player, page, notice=None, difficulty=None):
        return Dashboard(
            self.storage, self.expedition, self.quest, self.rest, *self.key,
            player, page=page, notice=notice, difficulty=difficulty or self.difficulty,
        )

    async def interaction_check(self, inter):
        if (inter.guild_id, inter.author.id) == self.key:
            return True
        await inter.response.send_message("Этот экран открыт для другого игрока.", ephemeral=True)
        return False

    async def _handle(self, inter, action):
        if self.is_finished():
            return
        if action == "create":
            await inter.response.send_modal(CreateHero(self))
            return

        new_message = action in {"expedition", "quest", "rest", "shop"}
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
                if action == "expedition":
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
            if action.startswith("difficulty:"):
                page, difficulty = "journey", action.split(":", 1)[1]
            elif action.startswith("adventure:"):
                page = "home"
                approach = action.split(":", 1)[1]
                notice = await self._play(
                    lambda player: rpg_game.act(player, "adventure", approach, difficulty=self.difficulty)
                )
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
