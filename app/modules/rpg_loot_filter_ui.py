import asyncio

import disnake

from app.modules import rpg_game
from app.modules.interaction_response import defer_interaction, send_interaction_response
from app.modules.rpg_channel import allow_component


_NO_CHARACTER = "Сначала создайте персонажа командой `/rpg profile` → «Создать героя»."


class _PlayerView(disnake.ui.View):
    def __init__(self, storage, guild_id: int, author_id: int):
        super().__init__(timeout=180)
        self.storage = storage
        self.guild_id = guild_id
        self.author_id = author_id

    async def interaction_check(self, inter: disnake.MessageInteraction) -> bool:
        if (inter.guild_id, inter.author.id) == (self.guild_id, self.author_id):
            return await allow_component(inter, self.storage)
        await inter.response.send_message("Этот фильтр доступен только владельцу сумки.", ephemeral=True)
        return False


async def open_loot_filter(inter, storage):
    player = await storage.get(inter.guild_id, inter.author.id)
    if player is None:
        await send_interaction_response(inter, _NO_CHARACTER, ephemeral=True)
        return
    view = LootFilterView(storage, inter.guild_id, inter.author.id, player.get("loot_filter", []))
    await send_interaction_response(inter, view.description(), view=view, ephemeral=True)


class LootFilterView(_PlayerView):
    def __init__(self, storage, guild_id: int, author_id: int, current: list[str]):
        super().__init__(storage, guild_id, author_id)
        self.current = frozenset(current)
        self.selected = set(current)
        self.lock = asyncio.Lock()
        self._sync_options()

    def _sync_options(self) -> None:
        for group, picker in (("gear", self.gear_picker), ("other", self.picker)):
            picker.options = [
                disnake.SelectOption(
                    label=item.name, value=key,
                    description=f"{rpg_game.item_rarity(key)} · {rpg_game.sell_price(key)} мон.",
                    default=key in self.selected,
                )
                for key, item in sorted(rpg_game.ITEMS.items(), key=lambda pair: pair[1].name)
                if rpg_game.item_group(key) == group
            ]
            picker.max_values = len(picker.options)
        self.save.disabled = self.selected == self.current

    def description(self) -> str:
        names = sorted(rpg_game.ITEMS[key].name for key in self.selected if key in rpg_game.ITEMS)
        selection = ", ".join(names) or "ничего"
        return (
            "**Фильтр добычи**\n"
            "Выбранные предметы из будущей добычи бот сразу продаст по цене обычной продажи. "
            "Вещи в сумке, покупки, ремесло и обмены сохранятся.\n\n"
            f"Выбрано: {selection}.\nНажмите «Сохранить», чтобы применить настройку."
        )

    async def _update_selection(self, inter: disnake.MessageInteraction, selected: set[str], *, group: str | None = None) -> None:
        if not await defer_interaction(inter, inter.bot.logger, "настройки фильтра добычи", with_message=False):
            return
        async with self.lock:
            if self.is_finished():
                return
            if group is None:
                self.selected = selected
            else:
                offered = {key for key in rpg_game.ITEMS if rpg_game.item_group(key) == group}
                self.selected = (self.selected - offered) | (selected & offered)
            self._sync_options()
            await inter.edit_original_response(content=self.description(), view=self)

    @disnake.ui.string_select(placeholder="Материалы, расходники и ларцы", min_values=0, row=0)
    async def picker(self, select: disnake.ui.StringSelect, inter: disnake.MessageInteraction):
        await self._update_selection(inter, set(select.values), group="other")

    @disnake.ui.string_select(placeholder="Экипировка для автопродажи", min_values=0, row=1)
    async def gear_picker(self, select: disnake.ui.StringSelect, inter: disnake.MessageInteraction):
        await self._update_selection(inter, set(select.values), group="gear")

    @disnake.ui.button(label="Сохранить", style=disnake.ButtonStyle.primary, row=2)
    async def save(self, button: disnake.ui.Button, inter: disnake.MessageInteraction):
        if not await defer_interaction(inter, inter.bot.logger, "сохранения фильтра добычи", with_message=False):
            return
        async with self.lock:
            if self.is_finished():
                return

            def save_selection(player):
                if frozenset(player.get("loot_filter", [])) != self.current:
                    raise rpg_game.RpgError("Настройка уже изменилась. Откройте фильтр снова через «Сумка» в профиле.")
                return rpg_game.set_loot_filter(player, sorted(self.selected))

            try:
                status = await self.storage.mutate(self.guild_id, self.author_id, save_selection)
            except rpg_game.RpgError as error:
                status = str(error)
            self.stop()
            await inter.edit_original_response(content=status or _NO_CHARACTER, view=None)

    @disnake.ui.button(label="Снять выбор", style=disnake.ButtonStyle.secondary, row=2)
    async def clear(self, button: disnake.ui.Button, inter: disnake.MessageInteraction):
        await self._update_selection(inter, set())
