import asyncio
import logging
from dataclasses import dataclass

import disnake

from app.modules.interaction_response import defer_interaction, send_interaction_response
from app.modules.rpg_channel import allow_component
from app.modules.rpg_game import ITEMS, RpgError


NO_MENTIONS = disnake.AllowedMentions.none()
logger = logging.getLogger(__name__)
ACTIVE_TRADES = {}
MAX_TRADE_PRICE = 100_000


@dataclass(frozen=True)
class Trade:
    sender_id: int
    recipient_id: int
    offer: str
    request: str | None
    offer_quantity: int
    request_quantity: int
    price: int | None = None

    def __post_init__(self):
        if self.sender_id == self.recipient_id:
            raise RpgError("Выберите другого участника сервера.")
        if self.offer not in ITEMS:
            raise RpgError("Выберите предмет, который хотите отдать. Коды предметов доступны в «Сумка» в профиле.")
        if not (1 <= self.offer_quantity <= 99 and 1 <= self.request_quantity <= 99):
            raise RpgError("Количество каждого предмета должно быть от 1 до 99.")
        if (self.request is None) == (self.price is None):
            raise RpgError("Укажите либо встречный предмет, либо цену в монетах за всю партию.")
        if self.price is not None:
            if type(self.price) is not int or not 1 <= self.price <= MAX_TRADE_PRICE:
                raise RpgError(f"Цена за всю партию должна быть от 1 до {MAX_TRADE_PRICE} монет.")
            if self.request_quantity != 1:
                raise RpgError("Количество запрашиваемого предмета задаётся только для бартера.")
        elif self.request not in ITEMS or self.offer == self.request:
            raise RpgError("Укажите два разных предмета. Коды предметов доступны в «Сумка» в профиле.")

    def describe(self) -> str:
        if self.price is not None:
            return (
                f"<@{self.sender_id}> предлагает <@{self.recipient_id}> покупку\n"
                f"**Предметы:** {ITEMS[self.offer].name} × {self.offer_quantity}\n"
                f"**Цена за всю партию:** {self.price} монет"
            )
        return (
            f"<@{self.sender_id}> предлагает <@{self.recipient_id}> обмен\n"
            f"**Отдаёт:** {ITEMS[self.offer].name} × {self.offer_quantity}\n"
            f"**Просит:** {ITEMS[self.request].name} × {self.request_quantity}"
        )

    def exchange(self, players: dict[int, dict]) -> str:
        """Перемещает предметы и оплату только после повторной проверки сделки."""
        sender_player = players[self.sender_id]
        recipient_player = players[self.recipient_id]
        sender = sender_player["inventory"]
        recipient = recipient_player["inventory"]
        if sender.get(self.offer, 0) < self.offer_quantity:
            raise RpgError("У автора предложения уже нет нужного количества предметов.")
        if self.price is not None:
            if recipient_player["coins"] < self.price:
                raise RpgError("У покупателя недостаточно монет для оплаты всей партии.")
            self._move_items(sender, recipient, self.offer, self.offer_quantity)
            recipient_player["coins"] -= self.price
            sender_player["coins"] += self.price
            return f"{self.describe()}\n**Продажа завершена.**"
        if recipient.get(self.request, 0) < self.request_quantity:
            raise RpgError("У получателя нет нужного количества предметов.")

        self._move_items(sender, recipient, self.offer, self.offer_quantity)
        self._move_items(recipient, sender, self.request, self.request_quantity)
        return f"{self.describe()}\n**Обмен завершён.**"

    @staticmethod
    def _move_items(source, target, key, quantity):
        # Сделки только перемещают предметы, поэтому фильтр добычи не применяется.
        source[key] -= quantity
        if source[key] == 0:
            del source[key]
        target[key] = target.get(key, 0) + quantity


class TradeView(disnake.ui.View):
    def __init__(self, storage, guild_id, trade):
        super().__init__(timeout=120)
        self.storage = storage
        self.key = (guild_id, trade.sender_id)
        self.trade = trade
        self.lock = asyncio.Lock()
        self.message = None
        self.closed = False
        if trade.price is not None:
            self.accept.label = "Подтвердить покупку"

    async def interaction_check(self, inter):
        return await allow_component(inter, self.storage)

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
                    await self.message.edit(content="Время предложения сделки истекло.", view=None)
                except disnake.HTTPException:
                    logger.warning("Не удалось обновить сообщение об истечении сделки.")

    @disnake.ui.button(label="Принять обмен", style=disnake.ButtonStyle.success)
    async def accept(self, _button, inter):
        if inter.author.id != self.trade.recipient_id:
            return await inter.response.send_message("Принять сделку может только получатель.", ephemeral=True)
        if not await defer_interaction(inter, logger, "принятия RPG-сделки", ephemeral=True, with_message=True):
            return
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
                logger.warning("Сделка сохранена, но сообщение с предложением недоступно.")
                return await inter.edit_original_response(content=result, allowed_mentions=NO_MENTIONS)
        confirmation = "Покупка завершена. Предметы в вашей сумке." if self.trade.price is not None else (
            "Предметы перемещены. Проверьте свою сумку."
        )
        await inter.edit_original_response(content=confirmation)

    @disnake.ui.button(label="Закрыть предложение", style=disnake.ButtonStyle.secondary)
    async def cancel(self, _button, inter):
        if inter.author.id not in (self.trade.sender_id, self.trade.recipient_id):
            return await inter.response.send_message("Закрыть предложение могут только участники.", ephemeral=True)
        if not await defer_interaction(inter, logger, "закрытия RPG-сделки", ephemeral=True, with_message=True):
            return
        async with self.lock:
            if self.closed:
                return await inter.edit_original_response(content="Предложение уже закрыто.")
            self.finish()
            await inter.message.edit(content="Предложение сделки закрыто.", view=None)
        await inter.edit_original_response(content="Предложение закрыто.")


async def launch_trade(inter, storage, member, offer, request, offer_quantity, request_quantity, price=None):
    if member.bot:
        return await send_interaction_response(inter, "Выберите другого участника сервера.", ephemeral=True)
    offer = offer.strip().lower()
    request = request.strip().lower() if request is not None else None
    try:
        trade = Trade(inter.author.id, member.id, offer, request, offer_quantity, request_quantity, price)
    except RpgError as error:
        return await send_interaction_response(inter, str(error), ephemeral=True)

    key = (inter.guild_id, trade.sender_id)
    if key in ACTIVE_TRADES:
        return await send_interaction_response(inter, "У вас уже есть открытое предложение сделки.", ephemeral=True)

    view = TradeView(storage, inter.guild_id, trade)
    ACTIVE_TRADES[key] = view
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
