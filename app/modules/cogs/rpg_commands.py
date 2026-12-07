import disnake
from disnake.ext import commands

from app.modules import rpg_game
from app.modules.cogs.help_commands import HelpPaginationView
from app.modules.interaction_response import (
    get_interaction_command_name,
    send_interaction_response,
)
from app.modules.rpg_help import TUTORIAL_PAGES
from app.modules.rpg_party import launch_party
from app.modules.rpg_quest_ui import QuestController
from app.modules.rpg_storage import RpgStorage
from app.modules.rpg_trade import launch_trade


_NO_CHARACTER = "Сначала создайте персонажа командой `/rpg create`."


def _discord_choices(labels: dict[str, str]) -> list[disnake.OptionChoice]:
    return [disnake.OptionChoice(label, key) for key, label in labels.items()]


def _search_choices(labels: dict[str, str], current: str) -> dict[str, str]:
    query = current.strip().casefold()
    matches = [
        (label[:100], key)
        for key, label in labels.items()
        if query in label.casefold() or query in key.casefold()
    ]
    return dict(matches[:25])


class RpgCommands(commands.Cog):
    def __init__(self, bot):
        self.storage = RpgStorage(bot.async_db)
        self.quest = QuestController(bot, self.storage)

    @commands.Cog.listener()
    async def on_ready(self):
        self.quest.start_polling()

    @commands.Cog.listener()
    async def on_button_click(self, inter: disnake.MessageInteraction):
        await self.quest.on_button(inter)

    def cog_unload(self):
        self.quest.stop_polling()

    async def _reply(self, inter, text: str, *, public: bool = False):
        await send_interaction_response(
            inter,
            text,
            ephemeral=not public,
            allowed_mentions=disnake.AllowedMentions.none(),
        )

    async def _get_player(self, inter):
        return await self.storage.get(inter.guild_id, inter.author.id)

    async def _action(self, inter, action: str, choice: str | None = None):
        try:
            result = await self.storage.mutate(
                inter.guild_id,
                inter.author.id,
                lambda player: rpg_game.act(player, action, choice),
            )
        except rpg_game.RpgError as error:
            await self._reply(inter, str(error))
            return

        if result is None:
            await self._reply(inter, _NO_CHARACTER)
            return
        await self._reply(inter, result, public=action == "adventure")

    @commands.slash_command(
        name="rpg",
        description="Персонажи, вылазки и приключения",
        contexts=disnake.InteractionContextTypes(guild=True),
    )
    async def rpg(self, inter: disnake.GuildCommandInteraction):
        pass

    @rpg.sub_command(name="tutorial", description="Пройти обучение по RPG")
    async def rpg_tutorial(self, inter: disnake.GuildCommandInteraction):
        pages = []
        for index, (title, description) in enumerate(TUTORIAL_PAGES, start=1):
            page = disnake.Embed(title=title, description=description, color=0x508EAD)
            page.set_footer(text=f"Обучение RPG · {index}/{len(TUTORIAL_PAGES)}")
            pages.append(page)
        view = HelpPaginationView(author_id=inter.author.id, pages=pages)
        await send_interaction_response(inter, embed=pages[0], view=view, ephemeral=True)

    @rpg.sub_command(name="create", description="Создать персонажа на этом сервере")
    async def rpg_create(
        self,
        inter: disnake.GuildCommandInteraction,
        name: str = commands.Param(description="Имя персонажа"),
        role: str = commands.Param(description="Класс персонажа", choices=_discord_choices(rpg_game.ROLES)),
    ):
        try:
            player = rpg_game.new_player(name, role)
        except rpg_game.RpgError as error:
            await self._reply(inter, str(error))
            return

        created = await self.storage.create(inter.guild_id, inter.author.id, player)
        if not created:
            await self._reply(inter, "У вас уже есть персонаж на этом сервере. Откройте `/rpg profile`.")
            return
        await self._reply(
            inter,
            f"Персонаж создан! Откройте `/rpg tutorial` для обучения или отправляйтесь в `/rpg adventure`.\n\n"
            f"{rpg_game.profile(player)}",
        )

    @rpg.sub_command(name="profile", description="Показать характеристики персонажа")
    async def rpg_profile(self, inter: disnake.GuildCommandInteraction):
        player = await self._get_player(inter)
        await self._reply(inter, _NO_CHARACTER if player is None else rpg_game.profile(player))

    @rpg.sub_command(name="inventory", description="Показать сумку и экипировку")
    async def rpg_inventory(self, inter: disnake.GuildCommandInteraction):
        player = await self._get_player(inter)
        await self._reply(inter, _NO_CHARACTER if player is None else rpg_game.inventory(player))

    @rpg.sub_command(name="adventure", description="Отправиться в одиночное приключение")
    async def rpg_adventure(
        self,
        inter: disnake.GuildCommandInteraction,
        approach: str = commands.Param(
            description="Как действовать",
            choices=_discord_choices(rpg_game.APPROACHES),
        ),
    ):
        await self._action(inter, "adventure", approach)

    @rpg.sub_command(name="explore", description="Исследовать местность и собрать находки")
    async def rpg_explore(
        self,
        inter: disnake.GuildCommandInteraction,
        location: str = commands.Param(
            description="Куда отправиться",
            choices=_discord_choices(rpg_game.LOCATIONS),
        ),
    ):
        await self._action(inter, "explore", location)

    @rpg.sub_command(name="rest", description="Отдохнуть и восстановить здоровье")
    async def rpg_rest(self, inter: disnake.GuildCommandInteraction):
        await self._action(inter, "rest")

    @rpg.sub_command(name="equip", description="Надеть предмет из сумки")
    async def rpg_equip(
        self,
        inter: disnake.GuildCommandInteraction,
        choice: str = commands.Param(name="item", description="Предмет из сумки"),
    ):
        await self._action(inter, "equip", choice)

    @rpg.sub_command(name="unequip", description="Снять предмет и убрать его в сумку")
    async def rpg_unequip(
        self,
        inter: disnake.GuildCommandInteraction,
        slot: str = commands.Param(
            description="Ячейка экипировки",
            choices=_discord_choices(rpg_game.choices("unequip")),
        ),
    ):
        await self._action(inter, "unequip", slot)

    @rpg.sub_command(name="use", description="Использовать расходник из сумки")
    async def rpg_use(
        self,
        inter: disnake.GuildCommandInteraction,
        choice: str = commands.Param(name="item", description="Расходник из сумки"),
    ):
        await self._action(inter, "use", choice)

    @rpg.sub_command(name="craft", description="Изготовить предмет по рецепту")
    async def rpg_craft(
        self,
        inter: disnake.GuildCommandInteraction,
        choice: str = commands.Param(name="recipe", description="Рецепт"),
    ):
        await self._action(inter, "craft", choice)

    @rpg.sub_command(name="recipes", description="Посмотреть рецепты и нужные материалы")
    async def rpg_recipes(self, inter: disnake.GuildCommandInteraction):
        await self._reply(inter, rpg_game.recipes())

    @rpg.sub_command(name="shop", description="Посмотреть товары и цены")
    async def rpg_shop(self, inter: disnake.GuildCommandInteraction):
        await self._reply(inter, rpg_game.shop())

    @rpg.sub_command(name="buy", description="Купить предмет в лавке")
    async def rpg_buy(
        self,
        inter: disnake.GuildCommandInteraction,
        choice: str = commands.Param(name="item", description="Товар из лавки"),
    ):
        await self._action(inter, "buy", choice)

    @rpg.sub_command(name="sell", description="Продать предмет из сумки")
    async def rpg_sell(
        self,
        inter: disnake.GuildCommandInteraction,
        choice: str = commands.Param(name="item", description="Предмет из сумки"),
    ):
        await self._action(inter, "sell", choice)

    @rpg.sub_command(name="chest", description="Открыть найденный сундук")
    async def rpg_chest(self, inter: disnake.GuildCommandInteraction):
        await self._action(inter, "chest")

    @rpg.sub_command(name="train", description="Улучшить характеристику за очко развития")
    async def rpg_train(
        self,
        inter: disnake.GuildCommandInteraction,
        skill: str = commands.Param(
            description="Какую характеристику развить",
            choices=_discord_choices(rpg_game.APPROACHES),
        ),
    ):
        await self._action(inter, "train", skill)

    @rpg.sub_command(name="ability", description="Подготовить особое умение класса")
    async def rpg_ability(self, inter: disnake.GuildCommandInteraction):
        await self._action(inter, "ability")

    @rpg.sub_command_group(name="companion", description="Ухаживать за спутником")
    async def companion(self, inter: disnake.GuildCommandInteraction):
        pass

    @companion.sub_command(name="adopt", description="Приручить спутника")
    async def rpg_companion_adopt(
        self,
        inter: disnake.GuildCommandInteraction,
        animal: str = commands.Param(
            description="Кого приручить",
            choices=_discord_choices(rpg_game.choices("companion_adopt")),
        ),
    ):
        await self._action(inter, "companion_adopt", animal)

    @companion.sub_command(name="send", description="Отправить спутника за припасами")
    async def rpg_companion_send(self, inter: disnake.GuildCommandInteraction):
        await self._action(inter, "companion_send")

    @companion.sub_command(name="collect", description="Забрать находки спутника")
    async def rpg_companion_collect(self, inter: disnake.GuildCommandInteraction):
        await self._action(inter, "companion_collect")

    @companion.sub_command(name="status", description="Узнать, когда вернётся спутник")
    async def rpg_companion_status(self, inter: disnake.GuildCommandInteraction):
        player = await self._get_player(inter)
        await self._reply(inter, _NO_CHARACTER if player is None else rpg_game.companion_status(player))

    @rpg.sub_command(name="group", description="Собрать отряд для совместного приключения")
    async def rpg_group(self, inter: disnake.GuildCommandInteraction):
        if await self._get_player(inter) is None:
            await self._reply(inter, _NO_CHARACTER)
            return
        await launch_party(inter, self.storage)

    @rpg.sub_command(name="quest", description="Открыть многораундовый квест с боссом")
    async def rpg_quest(
        self,
        inter: disnake.GuildCommandInteraction,
        new: bool = commands.Param(default=False, description="Начать новый квест, если прошлый завершён"),
    ):
        await self.quest.open(inter, new)

    @rpg.sub_command(name="leaderboard", description="Показать лучших персонажей сервера")
    async def rpg_leaderboard(self, inter: disnake.GuildCommandInteraction):
        leaders = await self.storage.leaderboard(inter.guild_id)
        if not leaders:
            await self._reply(inter, "На этом сервере ещё нет персонажей.", public=True)
            return
        rows = [
            f"{rank}. **{player['name']}** (<@{player['user_id']}>) — "
            f"уровень {player['level']}, опыт {player['xp']}"
            for rank, player in enumerate(leaders, start=1)
        ]
        await self._reply(inter, "**Лучшие персонажи сервера**\n" + "\n".join(rows), public=True)

    @rpg.sub_command(name="trade", description="Предложить обмен предметами другому игроку")
    async def rpg_trade(
        self,
        inter: disnake.GuildCommandInteraction,
        member: disnake.Member = commands.Param(description="С кем обменяться"),
        offer: str = commands.Param(description="Что вы отдаёте"),
        request: str = commands.Param(description="Что хотите получить"),
        offer_quantity: int = commands.Param(default=1, ge=1, le=99, description="Сколько предметов отдаёте"),
        request_quantity: int = commands.Param(default=1, ge=1, le=99, description="Сколько предметов хотите получить"),
    ):
        await launch_trade(inter, self.storage, member, offer, request, offer_quantity, request_quantity)

    @rpg_trade.autocomplete("offer")
    async def autocomplete_trade_offer(self, inter: disnake.ApplicationCommandInteraction, current: str):
        if inter.guild_id is None:
            return {}
        player = await self._get_player(inter)
        if player is None:
            return {}
        labels = {
            key: f"{rpg_game.ITEMS[key].name} (в сумке: {quantity})"
            for key, quantity in player["inventory"].items()
            if key in rpg_game.ITEMS and quantity > 0
        }
        return _search_choices(labels, current)

    @rpg_trade.autocomplete("request")
    async def autocomplete_trade_request(self, inter: disnake.ApplicationCommandInteraction, current: str):
        return _search_choices({key: item.name for key, item in rpg_game.ITEMS.items()}, current)

    # Для сумки подсказываем только доступные предметы. Движок проверяет
    # выбор повторно в транзакции, поскольку состояние могло измениться.
    @rpg_equip.autocomplete("item")
    @rpg_use.autocomplete("item")
    @rpg_craft.autocomplete("recipe")
    @rpg_buy.autocomplete("item")
    @rpg_sell.autocomplete("item")
    async def autocomplete_choice(self, inter: disnake.ApplicationCommandInteraction, current: str):
        if inter.guild_id is None:
            return {}

        action = get_interaction_command_name(inter).rsplit(maxsplit=1)[-1]
        player = None
        if action in {"equip", "use", "sell"}:
            player = await self._get_player(inter)
            if player is None:
                return {}

        return _search_choices(rpg_game.action_choices(player, action), current)


def setup(bot, logger):
    bot.add_cog(RpgCommands(bot))
