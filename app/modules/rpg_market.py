"""Лавка и странствующий торговец для героев."""

import asyncio
import random
import time
from collections import Counter

import disnake

from app.modules.interaction_response import defer_interaction, send_interaction_response
from app.modules.rpg_channel import allow_component
from app.modules.rpg_game import (
    ATTRIBUTES, ITEMS, SHOP, RpgError, _add_item, act,
    armor_bonus, equipment_bonus_text, equipment_location, equipment_replaced_slots, item_attributes, item_rarity,
)


_ASSORTMENTS = (
    ("kelp_tonic", "reef_shield", "storm_harpoon"),
    ("glow_essence", "copper_spindle", "glass_bow"),
    ("rare_cache", "beacon_robe", "echo_staff"),
    ("sun_dew", "lucky_compass", "tideblade"),
    ("beacon_shard", "storm_mail", "glass_bow"),
    ("rare_cache", "reef_shield", "echo_staff"),
)
MARKET_PRICES = {
    key: (ITEMS[key].value * 13 + 9) // 10
    for assortment in _ASSORTMENTS for key in assortment
}
_NO_CHARACTER = "Сначала создайте персонажа командой `/rpg profile` → «Создать героя»."
_MERCHANT_GONE = "Странствующий торговец уже ушёл. Дождитесь следующего визита."


def market_goods(guild_id: int, ends_at: int) -> tuple[str, ...]:
    # Ассортимент текущего визита переживает перезапуск бота.
    return random.Random(guild_id ^ ends_at).choice(_ASSORTMENTS)


def buy_market_item(
    player: dict, guild_id: int, ends_at: int, item_key: str, *, now: float | None = None,
) -> str:
    """Проверяет предложение и проводит покупку под блокировкой персонажа."""
    now = time.time() if now is None else now
    if now >= ends_at:
        raise RpgError(_MERCHANT_GONE)
    if item_key not in market_goods(guild_id, ends_at):
        raise RpgError("Этого товара нет в текущем ассортименте.")
    purchases = player.get("market_purchases", {})
    purchased = set(purchases["items"]) if purchases.get("ends_at") == ends_at else set()
    if item_key in purchased:
        raise RpgError("Вы уже купили этот товар во время этого визита.")
    price = MARKET_PRICES[item_key]
    if player["coins"] < price:
        raise RpgError(f"Для покупки нужно {price} монет, у вас {player['coins']}.")

    player["coins"] -= price
    _add_item(player, item_key)
    player["market_purchases"] = {"ends_at": ends_at, "items": sorted(purchased | {item_key})}
    return f"Куплено: **{ITEMS[item_key].name}**. Потрачено монет: {price}."


class _PersonalMarketView(disnake.ui.View):
    def __init__(self, storage, guild_id: int, author_id: int, *, timeout: float = 180):
        super().__init__(timeout=timeout)
        self.storage = storage
        self.guild_id = guild_id
        self.author_id = author_id

    async def interaction_check(self, inter: disnake.MessageInteraction) -> bool:
        if (inter.guild_id, inter.author.id) == (self.guild_id, self.author_id):
            return await allow_component(inter, self.storage)
        await inter.response.send_message("Эта лавка открыта для другого игрока.", ephemeral=True)
        return False


def _equipment_comparison(player: dict | None, key: str) -> str:
    item = ITEMS[key]
    summary = f"{equipment_location(item)} · {equipment_bonus_text(item)}"
    if player is None:
        return summary
    equipment = player["equipment"]
    replaced = {slot: equipment[slot] for slot in equipment_replaced_slots(equipment, item) if slot in equipment}
    bonuses = Counter(item_attributes(item))
    for previous in replaced.values():
        bonuses.subtract(item_attributes(ITEMS[previous]))
    current = "; ".join(
        f"{ITEMS[previous].name} ({equipment_bonus_text(ITEMS[previous])})" for previous in replaced.values()
    ) or "пусто"
    changes = [f"{name} {bonuses[stat]:+d}" for stat, name in ATTRIBUTES.items() if bonuses[stat]]
    armor_change = armor_bonus({"equipment": {item.slot: key}}) - armor_bonus({"equipment": replaced})
    if armor_change:
        changes.insert(0, f"Защита {armor_change:+d}")
    delta = ", ".join(changes) or "характеристики не изменятся"
    return f"{summary}\n> Сейчас: {current}\n> Если надеть: {delta}"


class MarketLauncher(_PersonalMarketView):
    def __init__(self, storage, guild_id: int, author_id: int, player: dict | None, selected: str | None = None):
        super().__init__(storage, guild_id, author_id)
        self.lock = asyncio.Lock()
        self.selected = selected
        options = []
        for key in SHOP:
            item = ITEMS[key]
            summary = _equipment_comparison(None, key) if item.slot else f"Лечит до {item.heal} здоровья"
            hint = f"{item_rarity(key)} · {summary}"
            options.append(disnake.SelectOption(
                label=f"{item.name} · {item.value} мон.", value=key, default=key == selected, description=hint[:100],
            ))
        picker = disnake.ui.StringSelect(placeholder="Выберите товар", row=0, disabled=player is None, options=options)
        picker.callback = self._select_product
        self.add_item(picker)
        if selected is not None and player is not None:
            item = ITEMS[selected]
            button = disnake.ui.Button(
                label=f"Купить: {item.name} · {item.value} мон.",
                style=disnake.ButtonStyle.primary,
                row=1,
            )
            button.callback = self._purchase
            self.add_item(button)

    def description(self, player: dict | None, notice: str | None = None) -> str:
        status = _NO_CHARACTER if player is None else f"Монеты: **{player['coins']}**."
        lines = ["**Лавка**", status]
        if notice:
            lines.extend(("", notice))
        for key in SHOP:
            item = ITEMS[key]
            lines.extend(("", f"**{item.name}** · {item.value} мон. · {item_rarity(key)}"))
            if item.slot:
                lines.append(_equipment_comparison(player, key))
            else:
                lines.append(f"Расходник · восстанавливает до {item.heal} здоровья.")
        return "\n".join(lines)

    async def _refresh(self, inter, selected, notice=None):
        player = await self.storage.get(self.guild_id, self.author_id)
        view = MarketLauncher(self.storage, self.guild_id, self.author_id, player, selected)
        await inter.edit_original_response(content=view.description(player, notice), view=view)

    async def _select_product(self, inter: disnake.MessageInteraction) -> None:
        values = inter.values or []
        if len(values) != 1 or values[0] not in SHOP:
            await inter.response.send_message("Выберите товар из списка.", ephemeral=True)
            return
        if await defer_interaction(inter, inter.bot.logger, "выбора товара в лавке RPG", with_message=False):
            async with self.lock:
                if not self.is_finished():
                    self.stop()
                    await self._refresh(inter, values[0])

    async def _purchase(self, inter: disnake.MessageInteraction) -> None:
        if not await defer_interaction(inter, inter.bot.logger, "покупки в лавке RPG", with_message=False):
            return
        async with self.lock:
            if self.is_finished():
                return
            try:
                result = await self.storage.mutate(
                    self.guild_id, self.author_id, lambda player: act(player, "buy", self.selected),
                )
            except RpgError as error:
                result = str(error)
            # Закрываем подтверждение до повторного запроса баланса, чтобы старый клик не купил товар дважды.
            self.stop()
            await self._refresh(inter, self.selected, result)


async def open_shop(inter, storage) -> None:
    player = await storage.get(inter.guild_id, inter.author.id)
    view = MarketLauncher(storage, inter.guild_id, inter.author.id, player)
    await send_interaction_response(inter, view.description(player), view=view, ephemeral=True)


def merchant_offer(guild_id: int, ends_at: int) -> tuple[str, disnake.ui.ActionRow]:
    buttons = disnake.ui.ActionRow()
    lines = [
        "**Странствующий торговец**",
        f"Уйдёт <t:{ends_at}:R>. Каждый товар можно купить один раз за визит.",
    ]
    for key in market_goods(guild_id, ends_at):
        item = ITEMS[key]
        price = MARKET_PRICES[key]
        lines.extend(("", f"**{item.name}** · {price} мон. · {item_rarity(key)}"))
        if item.slot:
            lines.append(_equipment_comparison(None, key))
        elif item.heal:
            lines.append(f"Расходник · восстанавливает до {item.heal} здоровья.")
        buttons.append_item(disnake.ui.Button(
            label=f"Купить: {item.name} · {price} мон.",
            style=disnake.ButtonStyle.primary,
            custom_id=f"rpgmerchant:{ends_at}:{key}",
        ))
    return "\n".join(lines), buttons


async def buy_from_merchant(inter, storage, ends_at: int, key: str) -> None:
    if not await defer_interaction(
        inter, inter.bot.logger, "покупки у странствующего торговца", with_message=True, ephemeral=True
    ):
        return
    visit = await storage.get_merchant_visit(inter.guild_id)
    if (
        visit is None or visit.ends_at != ends_at or time.time() >= ends_at
        or visit.channel_id != inter.channel_id or visit.message_id != inter.message.id
    ):
        await inter.edit_original_response(content=_MERCHANT_GONE)
        return
    try:
        result = await storage.mutate(
            inter.guild_id, inter.author.id,
            lambda player: buy_market_item(player, inter.guild_id, ends_at, key),
        )
    except RpgError as error:
        result = str(error)
    await inter.edit_original_response(content=result or _NO_CHARACTER)
