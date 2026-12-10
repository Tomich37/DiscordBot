"""Личный перевод игровых монет между персонажами одного сервера."""

import asyncio
import logging

import disnake

from app.modules.interaction_response import defer_interaction, send_interaction_response
from app.modules.rpg_channel import allow_component
from app.modules.rpg_game import RpgError


MAX_COIN_TRANSFER = 100_000
_LOGGER = logging.getLogger(__name__)
_NO_MENTIONS = disnake.AllowedMentions.none()
_MISSING_PLAYER = "У обоих участников должны быть персонажи на этом сервере."


def _validate_amount(amount: int) -> None:
    if type(amount) is not int or not 1 <= amount <= MAX_COIN_TRANSFER:
        raise RpgError(f"За раз можно перевести от 1 до {MAX_COIN_TRANSFER} монет.")


def transfer_coins(players: dict[int, dict], sender_id: int, recipient_id: int, amount: int) -> str:
    """Проверяет оба кошелька и применяет перевод внутри транзакции хранилища."""
    _validate_amount(amount)
    if sender_id == recipient_id:
        raise RpgError("Выберите другого участника сервера.")
    if sender_id not in players or recipient_id not in players:
        raise RpgError(_MISSING_PLAYER)
    sender, recipient = players[sender_id], players[recipient_id]
    if sender["coins"] < amount:
        raise RpgError("В кошельке недостаточно монет для перевода.")
    sender["coins"] -= amount
    recipient["coins"] += amount
    return f"Перевод выполнен. Монет отправлено: {amount}."


class CoinTransferView(disnake.ui.View):
    def __init__(self, storage, guild_id: int, sender_id: int, recipient_id: int, amount: int):
        super().__init__(timeout=90)
        self.storage = storage
        self.guild_id = guild_id
        self.sender_id = sender_id
        self.recipient_id = recipient_id
        self.amount = amount
        self.lock = asyncio.Lock()

    async def interaction_check(self, inter: disnake.MessageInteraction) -> bool:
        if (inter.guild_id, inter.author.id) == (self.guild_id, self.sender_id):
            return await allow_component(inter, self.storage)
        await inter.response.send_message("Подтверждение доступно только отправителю.", ephemeral=True)
        return False

    @disnake.ui.button(label="Подтвердить перевод", style=disnake.ButtonStyle.primary)
    async def confirm(self, _button, inter: disnake.MessageInteraction):
        if not await defer_interaction(inter, _LOGGER, "кнопки перевода RPG", with_message=False):
            return
        async with self.lock:
            if self.is_finished():
                return
            # Одно подтверждение на панель. Хранилище блокирует оба кошелька до конца перевода.
            self.stop()
            try:
                status = await self.storage.mutate_party(
                    self.guild_id,
                    [self.sender_id, self.recipient_id],
                    lambda players: transfer_coins(players, self.sender_id, self.recipient_id, self.amount),
                )
            except RpgError as error:
                status = str(error)
            await inter.edit_original_response(content=status or _MISSING_PLAYER, view=None)

    @disnake.ui.button(label="Отмена", style=disnake.ButtonStyle.secondary)
    async def cancel(self, _button, inter: disnake.MessageInteraction):
        if not await defer_interaction(inter, _LOGGER, "отмены перевода RPG", with_message=False):
            return
        async with self.lock:
            if self.is_finished():
                return
            self.stop()
            await inter.edit_original_response(content="Перевод отменён.", view=None)


async def launch_coin_transfer(inter, storage, member, amount: int):
    async def reply(content, *, view=None):
        return await send_interaction_response(
            inter, content, view=view, ephemeral=True, allowed_mentions=_NO_MENTIONS
        )

    try:
        _validate_amount(amount)
    except RpgError as error:
        return await reply(str(error))
    if member.bot or member.id == inter.author.id:
        return await reply("Выберите другого участника сервера.")
    sender = await storage.get(inter.guild_id, inter.author.id)
    recipient = await storage.get(inter.guild_id, member.id)
    if sender is None or recipient is None:
        return await reply(_MISSING_PLAYER)
    if sender["coins"] < amount:
        return await reply("В кошельке недостаточно монет для перевода.")
    name = disnake.utils.escape_mentions(disnake.utils.escape_markdown(member.display_name))
    view = CoinTransferView(storage, inter.guild_id, inter.author.id, member.id, amount)
    return await reply(
        f"Получатель — **{name}**. Сумма перевода — **{amount}** монет.\n"
        "Проверьте данные и подтвердите перевод в течение 90 секунд.",
        view=view,
    )
