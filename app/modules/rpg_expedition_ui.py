"""Личная панель экспедиции с кнопками перемещения и сбора."""

import asyncio
import re
from weakref import WeakValueDictionary

import disnake

from app.modules.interaction_response import defer_interaction, send_interaction_response
from app.modules.rpg_expedition_game import expedition_action, expedition_panel
from app.modules.rpg_game import RpgError


_NO_CHARACTER = "Сначала создайте персонажа командой `/rpg profile` → «Создать героя»."
_NO_MENTIONS = disnake.AllowedMentions.none()
_BUTTON_ID = re.compile(r"rpgexp:(\d{1,20}):(\d{1,20}):([a-f0-9]{1,32}):([a-z]+)")
_BUTTONS = {
    "up": ("↑ Север", disnake.ButtonStyle.secondary),
    "down": ("↓ Юг", disnake.ButtonStyle.secondary),
    "left": ("← Запад", disnake.ButtonStyle.secondary),
    "right": ("→ Восток", disnake.ButtonStyle.secondary),
    "inspect": ("Осмотреть", disnake.ButtonStyle.secondary),
    "gather": ("Собрать", disnake.ButtonStyle.success),
    "return": ("Вернуться", disnake.ButtonStyle.primary),
}


def build_panel(guild_id: int, user_id: int, panel: dict | None) -> dict:
    if panel is None or panel["token"] is None:
        return {"embed": None, "components": []}

    embed = disnake.Embed(
        title=panel["title"],
        description=panel["description"],
        color=0x508EAD,
    )
    available = set(panel["actions"])
    rows = (("up", "down", "left", "right"), ("inspect", "gather", "return"))
    components = [
        disnake.ui.ActionRow(
            *(
                disnake.ui.Button(
                    label=_BUTTONS[action][0],
                    style=_BUTTONS[action][1],
                    disabled=action not in available,
                    custom_id=f"rpgexp:{guild_id}:{user_id}:{panel['token']}:{action}",
                )
                for action in row
            )
        )
        for row in rows
    ]
    return {"embed": embed, "components": components}


class ExpeditionController:
    def __init__(self, bot, storage):
        self.bot = bot
        self.storage = storage
        self._locks = WeakValueDictionary()

    def _lock_for(self, key: tuple[int, int]) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock

    async def open(self, inter, route: str | None = None):
        key = (inter.guild_id, inter.author.id)
        async with self._lock_for(key):
            payload = await self._payload(key, "open", route=route)
            await send_interaction_response(inter, **payload, ephemeral=True)

    async def on_button(self, inter):
        match = _BUTTON_ID.fullmatch(inter.data.custom_id or "")
        if match is None:
            return
        guild_id, user_id, token, action = match.groups()
        if action not in _BUTTONS:
            return
        key = (int(guild_id), int(user_id))
        if (inter.guild_id, inter.author.id) != key:
            await inter.response.send_message("Эта карта выдана другому игроку.", ephemeral=True)
            return

        # Подтверждение обновляет исходную личную панель и не создаёт новое сообщение.
        if not await defer_interaction(inter, self.bot.logger, "кнопки RPG-экспедиции", with_message=False):
            return
        async with self._lock_for(key):
            try:
                payload = await self._payload(key, action, expected_token=token)
                await inter.edit_original_response(**payload)
            except Exception:
                self.bot.logger.exception("Ошибка обновления панели RPG-экспедиции")
                await inter.followup.send("Откройте актуальную карту через `/rpg world` → «Экспедиция».", ephemeral=True)

    async def _payload(self, key: tuple[int, int], action: str, *, expected_token=None, route=None) -> dict:
        panel = None

        def mutate(player):
            nonlocal panel
            status = expedition_action(player, action, expected_token=expected_token, route=route)
            panel = expedition_panel(player)
            return status

        try:
            status = await self.storage.mutate(*key, mutate)
        except RpgError as error:
            status = str(error)
            if action != "open":
                # Устаревший клик не меняет героя, но старую панель можно обновить.
                player = await self.storage.get(*key)
                if player is not None:
                    panel = expedition_panel(player)

        return {
            "content": status if status is not None else _NO_CHARACTER,
            "allowed_mentions": _NO_MENTIONS,
            **build_panel(*key, panel),
        }
