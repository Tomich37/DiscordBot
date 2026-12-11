"""Личная панель привала, которую можно открыть снова после перезапуска."""

import asyncio
import re
from weakref import WeakValueDictionary

import disnake

from app.modules.interaction_response import defer_interaction, send_interaction_response
from app.modules.rpg_game import RpgError, rest_action


_BUTTON_ID = re.compile(r"rpgrest:(\d{1,20}):(\d{1,20}):([a-f0-9]{16}):(refresh|interrupt)")
_NO_MENTIONS = disnake.AllowedMentions.none()
_NO_CHARACTER = "Сначала создайте персонажа командой `/rpg profile` → «Создать героя»."


class RestController:
    def __init__(self, bot, storage):
        self.bot = bot
        self.storage = storage
        self._locks = WeakValueDictionary()

    def _lock_for(self, key: tuple[int, int]) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock

    async def open(self, inter):
        key = (inter.guild_id, inter.author.id)
        async with self._lock_for(key):
            payload = await self._payload(key, "open")
            await send_interaction_response(inter, **payload, ephemeral=True)

    async def on_button(self, inter):
        match = _BUTTON_ID.fullmatch(inter.data.custom_id or "")
        if match is None:
            return
        guild_id, user_id, rest_id, action = match.groups()
        key = (int(guild_id), int(user_id))
        if (inter.guild_id, inter.author.id) != key:
            await inter.response.send_message("Этот привал открыт для другого игрока.", ephemeral=True)
            return

        # Подтверждаем клик до изменения здоровья и редактируем исходную панель.
        if not await defer_interaction(inter, self.bot.logger, "кнопки RPG-привала", with_message=False):
            return
        async with self._lock_for(key):
            payload = await self._payload(key, action, expected_id=rest_id)
            try:
                await inter.edit_original_response(**payload)
            except disnake.NotFound:
                await inter.followup.send("Откройте актуальный привал через `/rpg world` → «Отдохнуть».", ephemeral=True)

    async def _payload(self, key: tuple[int, int], action: str, *, expected_id: str | None = None) -> dict:
        rest_id = None

        def mutate(player):
            nonlocal rest_id
            status = rest_action(player, action, expected_id=expected_id)
            rest_id = (player.get("rest") or {}).get("id")
            return status

        try:
            status = await self.storage.mutate(*key, mutate)
        except RpgError as error:
            status = str(error)

        components = []
        if rest_id is not None:
            prefix = f"rpgrest:{key[0]}:{key[1]}:{rest_id}"
            components.append(disnake.ui.ActionRow(
                disnake.ui.Button(
                    label="Обновить",
                    style=disnake.ButtonStyle.secondary,
                    custom_id=f"{prefix}:refresh",
                ),
                disnake.ui.Button(
                    label="Прервать привал",
                    style=disnake.ButtonStyle.danger,
                    custom_id=f"{prefix}:interrupt",
                ),
            ))
        return {
            "content": status if status is not None else _NO_CHARACTER,
            "allowed_mentions": _NO_MENTIONS,
            "components": components,
        }
