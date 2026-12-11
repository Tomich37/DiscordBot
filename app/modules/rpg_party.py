import asyncio
import logging
from datetime import datetime, timedelta, timezone
from random import choice

import disnake

from app.modules.interaction_response import send_interaction_response
from app.modules.rpg_channel import allow_component
from app.modules.rpg_game import (
    PARTY_COOLDOWN_SECONDS, RpgError, adventure_reward, award, ensure_no_solo_journey, ensure_rest_finished, hurt,
)


PARTY_LIMIT = 5
PARTY_COOLDOWN = timedelta(seconds=PARTY_COOLDOWN_SECONDS)
NO_MENTIONS = disnake.AllowedMentions.none()
ROUTES = {
    "survey": "Разведать путь",
    "shelter": "Укрыть отряд",
    "signal": "Подать сигнал",
}
SITUATIONS = (
    ("Туман у затопленного маяка", "signal"),
    ("Камнепад на перевале", "shelter"),
    ("Развилка в приливных пещерах", "survey"),
)
ACTIVE_PARTIES = {}
logger = logging.getLogger(__name__)


def resolve_party(players, routes, situation, now):
    """Рассчитывает итоги вылазки внутри одной транзакции для всего отряда."""
    for user_id, player in players.items():
        if player.get("active_quest_id"):
            raise RpgError(f"<@{user_id}> уже участвует в квесте с боссом.")
        ready_at = player.get("party_ready_at")
        ready_time = datetime.fromisoformat(ready_at) if ready_at else now
        if ready_time > now:
            timestamp = int(ready_time.timestamp())
            raise RpgError(f"<@{user_id}> сможет выйти в вылазку <t:{timestamp}:R>.")
        try:
            ensure_no_solo_journey(player)
            ensure_rest_finished(player, now.timestamp())
        except RpgError as error:
            raise RpgError(f"<@{user_id}> · {error}") from error
        if player["hp"] <= 0:
            raise RpgError(f"<@{user_id}> нужно восстановить здоровье через `/rpg world` → «Отдохнуть».")

    title, vital_route = situation
    distinct_routes = set(routes.values())
    success = vital_route in distinct_routes and len(distinct_routes) >= 2
    lines = [f"**{title}**"]
    if success:
        lines.append("Отряд добрался до тайника и благополучно вернулся.")
    else:
        lines.append("Отряду пришлось отступить. Участники получили опыт, но ушли без добычи.")

    for user_id, player in players.items():
        player["party_ready_at"] = (now + PARTY_COOLDOWN).isoformat()
        reward = adventure_reward(player, 24, 14, "copper") if success else award(player, 6, 0)
        damage = hurt(player, 3) if not success else 0
        damage_text = f" Потеря здоровья: {damage}." if damage else ""
        lines.append(f"<@{user_id}> — {reward}{damage_text}")
    return "\n".join(lines)


class PartyView(disnake.ui.View):
    def __init__(self, storage, guild_id, channel_id, owner_id):
        super().__init__(timeout=120)
        self.storage = storage
        self.key = (guild_id, channel_id)
        self.owner_id = owner_id
        self.routes = {owner_id: "survey"}
        self.situation = choice(SITUATIONS)
        self.lock = asyncio.Lock()
        self.message = None
        self.closed = False

    async def interaction_check(self, inter):
        return await allow_component(inter, self.storage)

    def describe(self):
        title, vital_route = self.situation
        members = "\n".join(f"<@{user_id}> — {ROUTES[route]}" for user_id, route in self.routes.items())
        return (
            f"**Групповая вылазка: {title}**\n"
            f"Ведущий: <@{self.owner_id}>. Участников: {len(self.routes)}/{PARTY_LIMIT}.\n"
            f"Выберите задачу кнопкой. Для успеха нужны разные задачи, включая «{ROUTES[vital_route]}».\n"
            f"{members}"
        )

    def finish(self):
        self.closed = True
        if ACTIVE_PARTIES.get(self.key) is self:
            ACTIVE_PARTIES.pop(self.key)
        self.stop()

    async def on_timeout(self):
        async with self.lock:
            if self.closed:
                return
            self.finish()
            if self.message is not None:
                try:
                    await self.message.edit(content="Время сбора отряда истекло.", view=None)
                except disnake.HTTPException:
                    logger.warning("Не удалось обновить сообщение о завершении сбора отряда.")

    async def select_route(self, inter, route):
        await inter.response.defer(ephemeral=True, with_message=True)
        user_id = inter.author.id
        async with self.lock:
            if self.closed:
                return await inter.edit_original_response(content="Сбор уже завершён.")
            if user_id not in self.routes and len(self.routes) >= PARTY_LIMIT:
                return await inter.edit_original_response(content="В отряде больше нет мест.")
            if await self.storage.get(self.key[0], user_id) is None:
                return await inter.edit_original_response(content="Сначала создайте персонажа командой `/rpg profile` → «Создать героя».")
            self.routes[user_id] = route
            await inter.message.edit(content=self.describe(), allowed_mentions=NO_MENTIONS)
        await inter.edit_original_response(content=f"Ваша задача: {ROUTES[route]}.")

    @disnake.ui.button(label="Разведать путь", style=disnake.ButtonStyle.secondary, row=0)
    async def survey(self, _button, inter):
        await self.select_route(inter, "survey")

    @disnake.ui.button(label="Укрыть отряд", style=disnake.ButtonStyle.secondary, row=0)
    async def shelter(self, _button, inter):
        await self.select_route(inter, "shelter")

    @disnake.ui.button(label="Подать сигнал", style=disnake.ButtonStyle.secondary, row=0)
    async def signal(self, _button, inter):
        await self.select_route(inter, "signal")

    @disnake.ui.button(label="Покинуть отряд", style=disnake.ButtonStyle.secondary, row=1)
    async def leave(self, _button, inter):
        await inter.response.defer(ephemeral=True, with_message=True)
        async with self.lock:
            if self.closed:
                return await inter.edit_original_response(content="Сбор уже завершён.")
            if inter.author.id == self.owner_id:
                return await inter.edit_original_response(content="Ведущий может отменить сбор кнопкой «Отменить».")
            if self.routes.pop(inter.author.id, None) is None:
                return await inter.edit_original_response(content="Вы ещё не вступили в отряд.")
            await inter.message.edit(content=self.describe(), allowed_mentions=NO_MENTIONS)
        await inter.edit_original_response(content="Вы покинули отряд.")

    @disnake.ui.button(label="Отправиться", style=disnake.ButtonStyle.success, row=1)
    async def start(self, _button, inter):
        if inter.author.id != self.owner_id:
            return await inter.response.send_message("Начать вылазку может только ведущий.", ephemeral=True)
        await inter.response.defer(ephemeral=True, with_message=True)
        async with self.lock:
            if self.closed:
                return await inter.edit_original_response(content="Сбор уже завершён.")
            if len(self.routes) < 2:
                return await inter.edit_original_response(content="Для вылазки нужны хотя бы два участника.")
            try:
                summary = await self.storage.mutate_party(
                    self.key[0], list(self.routes),
                    lambda players: resolve_party(players, self.routes, self.situation, datetime.now(timezone.utc)),
                )
            except RpgError as error:
                return await inter.edit_original_response(content=str(error), allowed_mentions=NO_MENTIONS)
            if summary is None:
                return await inter.edit_original_response(content="У одного из участников нет персонажа.")
            self.finish()
            try:
                await inter.message.edit(content=summary, view=None, allowed_mentions=NO_MENTIONS)
            except disnake.HTTPException:
                logger.warning("Итог RPG-вылазки сохранён, но сообщение отряда недоступно.")
                return await inter.edit_original_response(content=summary, allowed_mentions=NO_MENTIONS)
        await inter.edit_original_response(content="Вылазка завершена. Итог опубликован в канале.")

    @disnake.ui.button(label="Отменить", style=disnake.ButtonStyle.danger, row=1)
    async def cancel(self, _button, inter):
        if inter.author.id != self.owner_id:
            return await inter.response.send_message("Отменить сбор может только ведущий.", ephemeral=True)
        await inter.response.defer(ephemeral=True, with_message=True)
        async with self.lock:
            if self.closed:
                return await inter.edit_original_response(content="Сбор уже завершён.")
            self.finish()
            await inter.message.edit(content="Ведущий отменил сбор отряда.", view=None)
        await inter.edit_original_response(content="Сбор отменён.")


async def launch_party(inter, storage):
    key = (inter.guild_id, inter.channel_id)
    if key in ACTIVE_PARTIES:
        return await send_interaction_response(inter, "В этом канале уже собирается отряд.", ephemeral=True)
    view = PartyView(storage, *key, inter.author.id)
    ACTIVE_PARTIES[key] = view
    try:
        view.message = await send_interaction_response(inter, view.describe(), view=view, allowed_mentions=NO_MENTIONS)
        if view.message is None:
            view.message = await inter.original_response()
    except (Exception, asyncio.CancelledError):
        view.finish()
        raise
