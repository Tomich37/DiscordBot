"""Странствующий торговец с ограниченными предложениями для героев."""

import asyncio
import time

import disnake

from app.modules.interaction_response import defer_interaction
from app.modules.rpg_channel import allow_component
from app.modules.rpg_game import ITEMS, RpgError, _add_item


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
}
_ASSORTMENTS = (
    ("ward_tonic", "beacon_shard", "tide_shield"),
    ("field_balm", "glow_essence", "rare_cache"),
    ("ward_tonic", "lantern", "rare_cache"),
    ("field_balm", "beacon_shard", "tideblade"),
)
_NO_CHARACTER = "Сначала создайте персонажа командой `/rpg create`."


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
        raise RpgError("Ассортимент уже сменился. Откройте торговца заново через `/rpg shop`.")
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


class MarketLauncher(_PersonalMarketView):
    @disnake.ui.button(label="Странствующий торговец", style=disnake.ButtonStyle.secondary)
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
        return (
            "**Странствующий торговец**\n"
            f"Ассортимент сменится <t:{ends_at}:R>. Можно купить по одному экземпляру каждого товара. "
            "Чтобы купить, нажмите кнопку с названием и ценой."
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
