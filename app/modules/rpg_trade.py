import asyncio
import logging
from dataclasses import dataclass

import disnake

from app.modules.interaction_response import send_interaction_response
from app.modules.rpg_game import ITEMS, RpgError


NO_MENTIONS = disnake.AllowedMentions.none()
logger = logging.getLogger(__name__)
ACTIVE_TRADES = {}


@dataclass(frozen=True)
class Trade:
    sender_id: int
    recipient_id: int
    offer: str
    request: str
    offer_quantity: int
    request_quantity: int

    def describe(self) -> str:
        return (
            f"<@{self.sender_id}> предлагает <@{self.recipient_id}> обмен\n"
            f"**Отдаёт:** {ITEMS[self.offer].name} × {self.offer_quantity}\n"
            f"**Просит:** {ITEMS[self.request].name} × {self.request_quantity}"
        )

    def exchange(self, players: dict[int, dict]) -> str:
        """Перемещает предметы только после проверки обеих сумок."""
        sender = players[self.sender_id]["inventory"]
        recipient = players[self.recipient_id]["inventory"]
        if sender.get(self.offer, 0) < self.offer_quantity:
            raise RpgError("У автора предложения уже нет нужного количества предметов.")
        if recipient.get(self.request, 0) < self.request_quantity:
            raise RpgError("У получателя нет нужного количества предметов.")

        for source, target, key, quantity in (
            (sender, recipient, self.offer, self.offer_quantity),
            (recipient, sender, self.request, self.request_quantity),
        ):
            source[key] -= quantity
            if source[key] == 0:
                del source[key]
            target[key] = target.get(key, 0) + quantity
        return f"{self.describe()}\n**Обмен завершён.**"


class TradeView(disnake.ui.View):
    def __init__(self, storage, guild_id, trade):
        super().__init__(timeout=120)
        self.storage = storage
        self.key = (guild_id, trade.sender_id)
        self.trade = trade
        self.lock = asyncio.Lock()
        self.message = None
        self.closed = False

    def finish(self):
        self.closed = True
        if ACTIVE_TRADES.get(self.key) is self:
            ACTIVE_TRADES.pop(self.key)
        self.stop()

    async def on_timeout(self):
        async with self.lock:
            if self.closed:
                return
            self.finish()
            if self.message is not None:
                try:
                    await self.message.edit(content="Время предложения обмена истекло.", view=None)
                except disnake.HTTPException:
                    logger.warning("Не удалось обновить сообщение об истечении обмена.")

    @disnake.ui.button(label="Принять обмен", style=disnake.ButtonStyle.success)
    async def accept(self, _button, inter):
        if inter.author.id != self.trade.recipient_id:
            return await inter.response.send_message("Принять обмен может только получатель.", ephemeral=True)
        await inter.response.defer(ephemeral=True, with_message=True)
        async with self.lock:
            if self.closed:
                return await inter.edit_original_response(content="Предложение уже закрыто.")
            try:
                result = await self.storage.mutate_party(
                    self.key[0], (self.trade.sender_id, self.trade.recipient_id), self.trade.exchange
                )
            except RpgError as error:
                return await inter.edit_original_response(content=str(error))
            if result is None:
                return await inter.edit_original_response(content="У одного из участников нет персонажа.")
            self.finish()
            try:
                await inter.message.edit(content=result, view=None, allowed_mentions=NO_MENTIONS)
            except disnake.HTTPException:
                logger.warning("Обмен сохранён, но сообщение с предложением недоступно.")
                return await inter.edit_original_response(content=result, allowed_mentions=NO_MENTIONS)
        await inter.edit_original_response(content="Предметы перемещены. Проверьте свою сумку.")

    @disnake.ui.button(label="Закрыть предложение", style=disnake.ButtonStyle.secondary)
    async def cancel(self, _button, inter):
        if inter.author.id not in (self.trade.sender_id, self.trade.recipient_id):
            return await inter.response.send_message("Закрыть предложение могут только участники.", ephemeral=True)
        await inter.response.defer(ephemeral=True, with_message=True)
        async with self.lock:
            if self.closed:
                return await inter.edit_original_response(content="Предложение уже закрыто.")
            self.finish()
            await inter.message.edit(content="Предложение обмена закрыто.", view=None)
        await inter.edit_original_response(content="Предложение закрыто.")


async def launch_trade(inter, storage, member, offer, request, offer_quantity, request_quantity):
    offer, request = offer.strip().lower(), request.strip().lower()
    error = None
    if member.bot or member.id == inter.author.id:
        error = "Выберите другого участника сервера."
    elif offer not in ITEMS or request not in ITEMS or offer == request:
        error = "Укажите два разных предмета. Коды предметов доступны в `/rpg inventory`."
    elif not (1 <= offer_quantity <= 99 and 1 <= request_quantity <= 99):
        error = "Количество каждого предмета должно быть от 1 до 99."
    if error:
        return await send_interaction_response(inter, error, ephemeral=True)

    trade = Trade(inter.author.id, member.id, offer, request, offer_quantity, request_quantity)
    view = TradeView(storage, inter.guild_id, trade)
    if view.key in ACTIVE_TRADES:
        return await send_interaction_response(inter, "У вас уже есть открытое предложение обмена.", ephemeral=True)

    ACTIVE_TRADES[view.key] = view
    try:
        sender = await storage.get(inter.guild_id, trade.sender_id)
        recipient = await storage.get(inter.guild_id, trade.recipient_id)
        if not sender or not recipient or sender["inventory"].get(offer, 0) < offer_quantity:
            view.finish()
            return await send_interaction_response(
                inter, "Обоим участникам нужны персонажи, а у вас должны быть предлагаемые предметы.", ephemeral=True
            )
        view.message = await send_interaction_response(
            inter, trade.describe(), view=view, allowed_mentions=NO_MENTIONS
        )
        if view.message is None:
            view.message = await inter.original_response()
    except (Exception, asyncio.CancelledError):
        view.finish()
        raise
