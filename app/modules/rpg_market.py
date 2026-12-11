"""Лавка и странствующий торговец для героев."""

import asyncio
import time
from collections import Counter

import disnake

from app.modules.interaction_response import defer_interaction, send_interaction_response
from app.modules.rpg_channel import allow_component
from app.modules.rpg_game import (
    ATTRIBUTES, ITEMS, SHOP, RpgError, _add_item, act,
    armor_bonus, equipment_bonus_text, equipment_location, equipment_replaced_slots, item_attributes, item_rarity,
)


ROTATION_SECONDS = 4 * 60 * 60
MARKET_PRICES = {
    "ward_tonic": 16,
    "field_balm": 16,
    "glow_essence": 9,
    "beacon_shard": 21,
    "tide_shield": 27,
    "lantern": 38,
    "tideblade": 75,
    "rare_cache": 32,
    **{key: ITEMS[key].value for key in ("kelp_tonic", "reef_shield", "copper_spindle", "storm_mail", "lucky_compass")},
}
_ASSORTMENTS = (
    ("ward_tonic", "beacon_shard", "tide_shield"),
    ("field_balm", "glow_essence", "rare_cache"),
    ("ward_tonic", "lantern", "rare_cache"),
    ("field_balm", "beacon_shard", "tideblade"),
    ("kelp_tonic", "reef_shield", "lucky_compass"),
    ("glow_essence", "copper_spindle", "storm_mail"),
)
_NO_CHARACTER = "Сначала создайте персонажа командой `/rpg profile` → «Создать героя»."


def market_rotation(now: float) -> int:
    return int(now // ROTATION_SECONDS)


def market_goods(guild_id: int, rotation: int) -> tuple[str, ...]:
    # Сервер получает один и тот же ассортимент после перезапуска.
    offset = guild_id ^ (guild_id >> 22)
    return _ASSORTMENTS[(rotation + offset) % len(_ASSORTMENTS)]


def purchased_goods(player: dict, rotation: int) -> set[str]:
    purchases = player.get("market_purchases", {})
    return set(purchases["items"]) if purchases.get("rotation") == rotation else set()


def buy_market_item(
    player: dict, guild_id: int, rotation: int, item_key: str, *, now: float | None = None,
) -> str:
    """Проверяет предложение и проводит покупку под блокировкой персонажа."""
    now = time.time() if now is None else now
    if rotation != market_rotation(now):
        raise RpgError("Ассортимент уже сменился. Откройте торговца заново через `/rpg trade` → «Лавка».")
    if item_key not in market_goods(guild_id, rotation):
        raise RpgError("Этого товара нет в текущем ассортименте.")
    purchased = purchased_goods(player, rotation)
    if item_key in purchased:
        raise RpgError("Вы уже купили этот товар в текущей ротации.")
    price = MARKET_PRICES[item_key]
    if player["coins"] < price:
        raise RpgError(f"Для покупки нужно {price} монет, у вас {player['coins']}.")

    player["coins"] -= price
    _add_item(player, item_key)
    player["market_purchases"] = {"rotation": rotation, "items": sorted(purchased | {item_key})}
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

    @disnake.ui.button(label="Странствующий торговец", style=disnake.ButtonStyle.secondary, row=1)
    async def show_market(self, button: disnake.ui.Button, inter: disnake.MessageInteraction) -> None:
        if not await defer_interaction(
            inter, inter.bot.logger, "открытия странствующего торговца", with_message=True, ephemeral=True
        ):
            return
        player = await self.storage.get(self.guild_id, self.author_id)
        if player is None:
            await inter.edit_original_response(content=_NO_CHARACTER)
            return
        rotation = market_rotation(time.time())
        view = MarketView(self.storage, self.guild_id, self.author_id, rotation, purchased_goods(player, rotation))
        await inter.edit_original_response(content=view.description(), view=view)


async def open_shop(inter, storage) -> None:
    player = await storage.get(inter.guild_id, inter.author.id)
    view = MarketLauncher(storage, inter.guild_id, inter.author.id, player)
    await send_interaction_response(inter, view.description(player), view=view, ephemeral=True)


class MarketView(_PersonalMarketView):
    def __init__(self, storage, guild_id: int, author_id: int, rotation: int, purchased: set[str]):
        super().__init__(storage, guild_id, author_id)
        self.rotation = rotation
        self.purchased = purchased
        self.lock = asyncio.Lock()
        for item_key in market_goods(guild_id, rotation):
            button = disnake.ui.Button(
                label=f"{ITEMS[item_key].name} · {MARKET_PRICES[item_key]} мон.",
                style=disnake.ButtonStyle.primary,
                disabled=item_key in purchased,
            )
            button.callback = self._purchase_callback(item_key, button)
            self.add_item(button)

    def description(self) -> str:
        ends_at = (self.rotation + 1) * ROTATION_SECONDS
        goods = []
        for key in market_goods(self.guild_id, self.rotation):
            item = ITEMS[key]
            summary = f" · {equipment_bonus_text(item)}" if item.slot else ""
            goods.append(f"• **{item.name}** · {item_rarity(key)}{summary}")
        return (
            "**Странствующий торговец**\n"
            f"Ассортимент сменится <t:{ends_at}:R>. Можно купить по одному экземпляру каждого товара. "
            "Чтобы купить, нажмите кнопку с названием и ценой.\n\n" + "\n".join(goods)
        )

    def _purchase_callback(self, item_key: str, button: disnake.ui.Button):
        async def purchase(inter: disnake.MessageInteraction) -> None:
            if not await defer_interaction(
                inter, inter.bot.logger, "покупки у странствующего торговца", with_message=False
            ):
                return
            async with self.lock:
                try:
                    result = await self.storage.mutate(
                        self.guild_id, self.author_id,
                        lambda player: buy_market_item(player, self.guild_id, self.rotation, item_key),
                    )
                except RpgError as error:
                    if market_rotation(time.time()) != self.rotation:
                        self.stop()
                        await inter.edit_original_response(content=str(error), view=None)
                    else:
                        await inter.edit_original_response(content=f"{self.description()}\n\n{error}", view=self)
                    return

                if result is None:
                    self.stop()
                    await inter.edit_original_response(content=_NO_CHARACTER, view=None)
                    return

                self.purchased.add(item_key)
                button.disabled = True
                await inter.edit_original_response(content=f"{self.description()}\n\n{result}", view=self)

        return purchase
