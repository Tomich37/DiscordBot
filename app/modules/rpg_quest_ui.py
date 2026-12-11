"""Панель квеста Discord и обработка сохранённых раундов."""

import asyncio
import re
import time
from weakref import WeakValueDictionary

import disnake
from disnake.ext import tasks

from app.modules.interaction_response import defer_interaction, send_interaction_response
from app.modules.rpg_channel import allow_component
from app.modules.rpg_game import RpgError
from app.modules.rpg_quest_game import apply_action, describe, new_quest, spell_choices
from app.modules.rpg_quest_storage import RpgQuestStorage


_ACTIVE_PHASES = {"lobby", "combat"}
_BASIC = disnake.ButtonStyle.secondary
_PRIMARY = disnake.ButtonStyle.primary
_DANGER = disnake.ButtonStyle.danger
_LOBBY_BUTTONS = (
    ("join", "Вступить", disnake.ButtonStyle.success),
    ("leave", "Выйти", _BASIC),
    ("start", "Начать", _PRIMARY),
    ("cancel", "Отменить", _DANGER),
)
_COMBAT_BUTTONS = (
    ("attack", "Атака", _DANGER),
    ("guard", "Защита", _PRIMARY),
    ("support", "Помощь", disnake.ButtonStyle.success),
    ("spells", "Умения", _PRIMARY),
    ("retreat", "Отступить", _BASIC),
)
_SUPPLY_BUTTONS = (
    ("ward", "Соляной оберег", _PRIMARY),
    ("balm", "Походный бальзам", disnake.ButtonStyle.success),
)
_BUTTON_ACTIONS = {action for action, _, _ in (*_LOBBY_BUTTONS, *_COMBAT_BUTTONS, *_SUPPLY_BUTTONS)}
_BUTTON_ID = re.compile(r"rpgq:([0-9a-f]{32}):(\d{1,8}):([a-z]+)")
_NO_MENTIONS = disnake.AllowedMentions.none()
_STALE_PANEL = "Эта панель устарела. Откройте актуальный квест через `/rpg world` → «Квесты»."


def build_panel(state: dict) -> dict:
    """Собирает панель со стабильными идентификаторами кнопок."""
    phase = state["phase"]
    title = {"lobby": "Сбор отряда", "combat": "Групповой квест"}.get(phase, "Итоги квеста")
    embed = disnake.Embed(title=title, description=describe(state), color=0x508EAD)
    if state.get("route") == "reef" and phase in _ACTIVE_PHASES:
        embed.add_field(
            name="Дополнительная награда",
            value="Победите Хрустальную скатницу и завершите квест всем отрядом в строю. Каждый получит эпический ларец.",
            inline=False,
        )
    if phase == "combat":
        embed.add_field(
            name="Действия отряда",
            value=(
                "**Атака** наносит урон, **Защита** прикрывает отряд, **Помощь** лечит самого раненого союзника. "
                "**Умения** открывают заклинания класса. **Отступить** позволяет выйти из боя.\n"
                "Следопыт отмечает цель атакой. Хранитель дольше держит прикрытие, Мистик сильнее лечит."
            ),
            inline=False,
        )
        embed.add_field(
            name="Припасы из сумки",
            value=(
                "**Соляной оберег** прикрывает отряд в этом раунде. "
                "**Походный бальзам** лечит самого раненого активного бойца. "
                "Припас расходуется при выборе и занимает ход."
            ),
            inline=False,
        )
    button_rows = {"lobby": (_LOBBY_BUTTONS,), "combat": (_COMBAT_BUTTONS, _SUPPLY_BUTTONS)}.get(phase, ())
    components = [
        disnake.ui.ActionRow(
            *(
                disnake.ui.Button(
                    label=label, style=style, custom_id=f"rpgq:{state['quest_id']}:{state['round']}:{action}"
                )
                for action, label, style in buttons
            )
        )
        for buttons in button_rows
    ]
    return {"embed": embed, "components": components, "allowed_mentions": _NO_MENTIONS}


class QuestController:
    def __init__(self, bot, player_storage):
        self.bot = bot
        self.players = player_storage
        self.quests = RpgQuestStorage(bot.async_db)
        self._channel_locks = WeakValueDictionary()

    def _lock_for(self, guild_id, channel_id):
        key = (guild_id, channel_id)
        lock = self._channel_locks.get(key)
        if lock is None:
            lock = self._channel_locks[key] = asyncio.Lock()
        return lock

    def start_polling(self):
        if not self.check_deadlines.is_running():
            self.check_deadlines.start()

    def stop_polling(self):
        self.check_deadlines.cancel()

    @staticmethod
    def _message_url(guild_id, channel_id, message_id):
        return f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"

    def _partial_message(self, channel_id, message_id):
        return self.bot.get_partial_messageable(channel_id).get_partial_message(message_id)

    async def _tick(self, guild_id, channel_id, state):
        deadline = state.get("deadline")
        if deadline is None or deadline > time.time():
            return state

        def finish_expired(current, players):
            now = time.time()
            deadline = current.get("deadline")
            if deadline is None or deadline > now:
                return ""
            return apply_action(current, players, 0, "tick", now)

        result = await self.quests.mutate(guild_id, channel_id, state["quest_id"], finish_expired)
        return result[0] if result is not None else await self.quests.get(guild_id, channel_id)

    async def open(self, inter, start_new, route=None):
        try:
            status = await self._open_panel(inter, start_new, route)
        except RpgError as error:
            status = str(error)
        except (disnake.Forbidden, disnake.NotFound):
            status = "Не удалось опубликовать панель. Проверьте, может ли бот отправлять сообщения и вставлять ссылки в этом канале."
        await send_interaction_response(inter, status, ephemeral=True, allowed_mentions=_NO_MENTIONS)

    async def _open_panel(self, inter, start_new, route=None):
        guild_id, channel_id = inter.guild_id, inter.channel_id
        async with self._lock_for(guild_id, channel_id):
            state = await self.quests.get(guild_id, channel_id)
            if state is not None:
                state = await self._tick(guild_id, channel_id, state)
            if state is None or (start_new and state["phase"] not in _ACTIVE_PHASES):
                if await self.players.get(guild_id, inter.author.id) is None:
                    raise RpgError("Для начала квеста создайте персонажа командой `/rpg profile` → «Создать героя».")
                state = new_quest(inter.author.id, time.time(), route=route if route is not None else "strait")
                if not await self.quests.create(guild_id, channel_id, state):
                    state = await self.quests.get(guild_id, channel_id)

            message_id = state.get("message_id")
            if message_id:
                try:
                    await self._partial_message(channel_id, message_id).edit(**build_panel(state))
                except disnake.NotFound:
                    message_id = None
            if message_id is None:
                message_id = await self._publish_panel(inter.channel, guild_id, channel_id, state)
            url = self._message_url(guild_id, channel_id, message_id)
            if state["phase"] not in _ACTIVE_PHASES:
                return f"[Итоги прошлого квеста]({url}). Чтобы начать следующий, выберите маршрут в меню «Квесты»."
            if route is not None and route != state.get("route", "strait"):
                return f"[Открыть панель квеста]({url}). Маршрут можно выбрать при создании следующего сбора."
            return f"[Открыть панель квеста]({url})"

    async def _publish_panel(self, channel, guild_id, channel_id, state):
        # Кнопки появляются только после привязки сообщения к квесту в БД.
        panel = build_panel(state)
        message = await channel.send(embed=panel["embed"], allowed_mentions=_NO_MENTIONS)

        expected_message = state.get("message_id")

        def bind_message(current, _players):
            if current.get("message_id") == expected_message:
                current["message_id"] = message.id
            return ""

        result = await self.quests.mutate(guild_id, channel_id, state["quest_id"], bind_message)
        if result is None:
            await message.edit(content="Квест обновился. Откройте панель через `/rpg world` → «Квесты».", embed=None)
            raise RpgError(_STALE_PANEL)
        current = result[0]
        if current["message_id"] == message.id:
            await message.edit(**build_panel(current))
        else:
            url = self._message_url(guild_id, channel_id, current["message_id"])
            await message.edit(content=f"[Актуальная панель квеста]({url}).", embed=None)
        return current["message_id"]

    async def on_button(self, inter):
        match = _BUTTON_ID.fullmatch(inter.data.custom_id or "")
        if match is None or inter.guild_id is None or inter.message is None:
            return
        quest_id, round_text, action = match.groups()
        if action not in _BUTTON_ACTIONS:
            return
        if not await defer_interaction(
            inter, self.bot.logger, "кнопки RPG-квеста", with_message=True, ephemeral=True
        ):
            return
        if action == "spells":
            try:
                await self._spell_picker(inter, quest_id, int(round_text))
            except RpgError as error:
                await inter.edit_original_response(content=str(error), allowed_mentions=_NO_MENTIONS)
            return
        result = await self._run_action(inter, quest_id, int(round_text), action)
        await inter.edit_original_response(content=result, allowed_mentions=_NO_MENTIONS)

    async def _run_action(self, inter, quest_id, expected_round, action, *, panel_message=None):
        try:
            return await self._perform_action(inter, quest_id, expected_round, action, panel_message=panel_message)
        except Exception:
            self.bot.logger.exception("Ошибка обработки кнопки RPG-квеста")
            return "Не удалось обработать действие. Проверьте актуальную панель через `/rpg world` → «Квесты»."

    async def _spell_picker(self, inter, quest_id, expected_round):
        state = await self.quests.get(inter.guild_id, inter.channel_id)
        panel_message = inter.message
        actor_id = inter.author.id
        if not self._matches_panel(state, quest_id, panel_message.id):
            raise RpgError(_STALE_PANEL)
        if state["round"] != expected_round or state.get("deadline") is None or state["deadline"] <= time.time():
            raise RpgError("Раунд уже завершился. Проверьте актуальные кнопки.")
        choices = spell_choices(state, actor_id)
        if not choices:
            await inter.edit_original_response(content="Сейчас нет готового умения с подходящей целью. Выберите другое действие.")
            return
        offered = {value for value, _, _ in choices}
        view = disnake.ui.View(timeout=45)
        picker = disnake.ui.StringSelect(
            placeholder="Выберите умение и цель",
            options=[disnake.SelectOption(label=label, value=value, description=hint[:100]) for value, label, hint in choices],
        )

        async def cast(click):
            if (click.guild_id, click.channel_id, click.author.id) != (inter.guild_id, inter.channel_id, actor_id):
                await click.response.send_message("Это меню открыто для другого игрока.", ephemeral=True)
                return
            if len(click.values) != 1 or click.values[0] not in offered:
                await click.response.send_message("Выберите умение и цель из списка.", ephemeral=True)
                return
            if not await allow_component(click, self.players):
                return
            if not await defer_interaction(click, self.bot.logger, "выбора умения в RPG-квесте", with_message=False):
                return
            result = await self._run_action(click, quest_id, expected_round, click.values[0], panel_message=panel_message)
            await click.edit_original_response(content=result, view=None, allowed_mentions=_NO_MENTIONS)
            view.stop()

        picker.callback = cast
        view.add_item(picker)
        await inter.edit_original_response(content="Умение занимает ход в этом раунде.", view=view)

    async def _perform_action(self, inter, quest_id, expected_round, action, *, panel_message=None):
        guild_id, channel_id = inter.guild_id, inter.channel_id
        message = inter.message if panel_message is None else panel_message
        message_id, actor_id = message.id, inter.author.id
        async with self._lock_for(guild_id, channel_id):
            state = await self.quests.get(guild_id, channel_id)
            if not self._matches_panel(state, quest_id, message_id):
                return _STALE_PANEL
            before_tick = state
            state = await self._tick(guild_id, channel_id, state)
            if not self._matches_panel(state, quest_id, message_id):
                return _STALE_PANEL

            def choose(current, players):
                if not self._matches_panel(current, quest_id, message_id):
                    raise RpgError(_STALE_PANEL)
                now = time.time()
                deadline = current.get("deadline")
                if deadline is not None and deadline <= now:
                    apply_action(current, players, 0, "tick", now)
                    return "Время выбора закончилось. Панель обновлена."
                if current["phase"] not in _ACTIVE_PHASES or current["round"] != expected_round:
                    raise RpgError("Раунд уже завершился. Проверьте актуальные кнопки.")
                return apply_action(current, players, actor_id, action, now, expected_round=expected_round)

            try:
                result = await self.quests.mutate(
                    guild_id, channel_id, quest_id, choose,
                    extra_user_ids=(actor_id,) if action == "join" else (),
                )
            except RpgError as error:
                if state == before_tick and state["phase"] in _ACTIVE_PHASES and state["round"] == expected_round:
                    return str(error)
                state = await self.quests.get(guild_id, channel_id)
                if not self._matches_panel(state, quest_id, message_id):
                    return _STALE_PANEL
                result = (state, str(error))
            if result is None:
                return _STALE_PANEL
            state, status = result
            try:
                await message.edit(**build_panel(state))
            except disnake.HTTPException:
                self.bot.logger.warning("Не удалось обновить панель RPG-квеста в канале %s", channel_id)
                return f"{status}\nЧтобы обновить панель, снова нажмите «Открыть квест» в меню «Квесты»."
            return status

    @staticmethod
    def _matches_panel(state, quest_id, message_id):
        return state is not None and state["quest_id"] == quest_id and state.get("message_id") == message_id

    @tasks.loop(seconds=5)
    async def check_deadlines(self):
        try:
            due_quests = await self.quests.due(time.time())
        except Exception:
            self.bot.logger.exception("Не удалось получить просроченные RPG-квесты")
            return
        for guild_id, channel_id, quest_id in due_quests:
            try:
                async with self._lock_for(guild_id, channel_id):
                    state = await self.quests.get(guild_id, channel_id)
                    if state is None or state["quest_id"] != quest_id:
                        continue
                    updated = await self._tick(guild_id, channel_id, state)
                    if updated is not None and updated.get("message_id") and updated != state:
                        message = self._partial_message(channel_id, updated["message_id"])
                        await message.edit(**build_panel(updated))
            except (disnake.Forbidden, disnake.NotFound):
                self.bot.logger.info("Панель RPG-квеста в канале %s недоступна", channel_id)
            except Exception:
                self.bot.logger.exception("Ошибка обработки срока RPG-квеста в канале %s", channel_id)
