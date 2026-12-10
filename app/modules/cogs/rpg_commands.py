import disnake
from disnake.ext import commands

from app.modules import rpg_game
from app.modules.cogs.help_commands import HelpPaginationView
from app.modules.interaction_response import (
    defer_interaction,
    get_interaction_command_name,
    send_interaction_response,
)
from app.modules.rpg_channel import RpgChannelRestricted, allow_component, channel_denial
from app.modules.rpg_coin_transfer import MAX_COIN_TRANSFER, launch_coin_transfer
from app.modules.rpg_dashboard import Dashboard, open_dashboard
from app.modules.rpg_expedition_game import EXPEDITION_ROUTES
from app.modules.rpg_expedition_ui import ExpeditionController
from app.modules.rpg_help import TUTORIAL_PAGES
from app.modules.rpg_loot_filter_ui import LootFilterLauncher
from app.modules.rpg_market import MarketLauncher
from app.modules.rpg_party import launch_party
from app.modules.rpg_quest_game import QUEST_ROUTES
from app.modules.rpg_quest_ui import QuestController
from app.modules.rpg_rest_ui import RestController
from app.modules.rpg_solo_ui import SoloController
from app.modules.rpg_storage import RpgStorage
from app.modules.rpg_trade import MAX_TRADE_PRICE, launch_trade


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


class ClassChangeConfirmation(disnake.ui.View):
    def __init__(self, storage, guild_id, author_id, current_role, new_role):
        super().__init__(timeout=60)
        self.storage = storage
        self.guild_id = guild_id
        self.author_id = author_id
        self.current_role = current_role
        self.new_role = new_role

    async def interaction_check(self, inter: disnake.MessageInteraction) -> bool:
        if inter.author.id == self.author_id and inter.guild_id == self.guild_id:
            return await allow_component(inter, self.storage)
        await inter.response.send_message("Подтверждение доступно только автору команды.", ephemeral=True)
        return False

    async def _claim(self, inter: disnake.MessageInteraction) -> bool:
        # Подтверждаем клик до операции с БД и закрываем выбор для параллельных нажатий.
        if not await defer_interaction(inter, inter.bot.logger, "смены класса RPG"):
            return False
        if self.is_finished():
            return False
        self.stop()
        return True

    @disnake.ui.button(label="Сменить класс", style=disnake.ButtonStyle.primary)
    async def confirm(self, button: disnake.ui.Button, inter: disnake.MessageInteraction):
        if not await self._claim(inter):
            return

        def change_class(player):
            if player["role"] != self.current_role:
                raise rpg_game.RpgError("Класс уже изменился. Откройте новое подтверждение через `/rpg class`.")
            return rpg_game.act(player, "class", self.new_role)

        try:
            result = await self.storage.mutate(self.guild_id, self.author_id, change_class)
        except rpg_game.RpgError as error:
            result = str(error)

        await inter.edit_original_response(content=result or _NO_CHARACTER, view=None)

    @disnake.ui.button(label="Отмена", style=disnake.ButtonStyle.secondary)
    async def cancel(self, button: disnake.ui.Button, inter: disnake.MessageInteraction):
        if await self._claim(inter):
            await inter.edit_original_response(content="Смена класса отменена.", view=None)


class RpgCommands(commands.Cog):
    def __init__(self, bot):
        self.storage = RpgStorage(bot.async_db)
        self.quest = QuestController(bot, self.storage)
        self.expedition = ExpeditionController(bot, self.storage)
        self.rest = RestController(bot, self.storage)
        self.solo = SoloController(bot, self.storage, self._dashboard_after_solo)

    def _dashboard_after_solo(self, guild_id, user_id, player, notice):
        return Dashboard(
            self.storage, self.expedition, self.quest, self.rest, self.solo,
            guild_id, user_id, player, notice=notice,
        )

    @commands.Cog.listener()
    async def on_ready(self):
        self.quest.start_polling()

    @commands.Cog.listener()
    async def on_button_click(self, inter: disnake.MessageInteraction):
        prefix, _, _ = (inter.data.custom_id or "").partition(":")
        controller = {
            "rpgq": self.quest, "rpgexp": self.expedition, "rpgrest": self.rest, "rpgsolo": self.solo,
        }.get(prefix)
        if controller is not None and inter.guild_id is not None and await allow_component(inter, self.storage):
            await controller.on_button(inter)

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

    async def _action(self, inter, action: str, choice: str | None = None, **options):
        try:
            result = await self.storage.mutate(
                inter.guild_id,
                inter.author.id,
                lambda player: rpg_game.act(player, action, choice, **options),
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
        if denial := await channel_denial(inter, self.storage):
            raise RpgChannelRestricted(denial)

    async def cog_slash_command_error(self, inter, error):
        if isinstance(error, RpgChannelRestricted):
            await self._reply(inter, str(error))
            return True
        if isinstance(error, commands.MissingPermissions):
            await self._reply(inter, "Настроить канал RPG может только администратор сервера.")
            return True
        return False

    @commands.slash_command(
        name="rpg_admin",
        description="Настроить канал для RPG на сервере",
        contexts=disnake.InteractionContextTypes(guild=True),
        default_member_permissions=disnake.Permissions(administrator=True),
    )
    @commands.has_guild_permissions(administrator=True)
    async def rpg_admin(
        self,
        inter: disnake.GuildCommandInteraction,
        channel: disnake.TextChannel | None = commands.Param(default=None, description="Текстовый канал для RPG"),
        reset: bool = commands.Param(default=False, description="Разрешить RPG во всех каналах сервера"),
    ):
        if reset and channel is not None:
            return await self._reply(inter, "Выберите канал или включите сброс. Используйте один параметр за раз.")
        if channel is not None:
            await self.storage.set_channel(inter.guild_id, channel.id)
            return await self._reply(inter, f"RPG доступна в {channel.mention}.")
        if reset:
            await self.storage.set_channel(inter.guild_id, None)
            return await self._reply(inter, "RPG снова доступна во всех каналах сервера.")
        selected = await self.storage.get_channel(inter.guild_id)
        status = f"Игровой канал: <#{selected}>." if selected is not None else "RPG доступна во всех каналах сервера."
        await self._reply(inter, status)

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
            f"Персонаж создан! Откройте `/rpg profile` и нажмите «В поход».\n\n"
            f"{rpg_game.profile(player)}",
        )

    @rpg.sub_command(name="profile", description="Открыть главное меню RPG")
    async def rpg_profile(self, inter: disnake.GuildCommandInteraction):
        await open_dashboard(inter, self.storage, self.expedition, self.quest, self.rest, self.solo)

    @rpg.sub_command(name="inventory", description="Показать сумку и экипировку")
    async def rpg_inventory(self, inter: disnake.GuildCommandInteraction):
        player = await self._get_player(inter)
        if player is None:
            await self._reply(inter, _NO_CHARACTER)
            return
        view = LootFilterLauncher(self.storage, inter.guild_id, inter.author.id)
        await send_interaction_response(inter, rpg_game.inventory(player), view=view, ephemeral=True)

    @rpg.sub_command(name="class", description="Сменить класс персонажа")
    async def rpg_class(
        self,
        inter: disnake.GuildCommandInteraction,
        role: str = commands.Param(description="Новый класс", choices=_discord_choices(rpg_game.ROLES)),
    ):
        player = await self._get_player(inter)
        if player is None:
            await self._reply(inter, _NO_CHARACTER)
            return
        current_role = player["role"]
        if current_role == role:
            await self._reply(inter, "У вашего персонажа уже этот класс.")
            return
        view = ClassChangeConfirmation(self.storage, inter.guild_id, inter.author.id, current_role, role)
        await send_interaction_response(
            inter,
            f"Сменить класс с «{rpg_game.ROLES[current_role]}» на «{rpg_game.ROLES[role]}»?\n"
            "Опыт, навыки, монеты и предметы сохранятся. Здоровье пересчитается пропорционально новому максимуму. "
            "Подготовленное умение сбросится. Менять класс можно раз в час, вне активного квеста.\n\n"
            "Подтвердите смену в течение минуты.",
            view=view,
            ephemeral=True,
        )

    @rpg.sub_command(name="adventure", description="Отправиться в приключение или вызвать зеркало на дуэль")
    async def rpg_adventure(
        self,
        inter: disnake.GuildCommandInteraction,
        approach: str | None = commands.Param(
            default=None,
            description="Подход для дуэли. В походе тактика выбирается кнопками",
            choices=_discord_choices(rpg_game.APPROACHES),
        ),
        difficulty: str = commands.Param(
            default="normal",
            description="Сложность приключения",
            choices=_discord_choices(rpg_game.DIFFICULTIES),
        ),
        stake: int | None = commands.Param(
            default=None, ge=rpg_game.DUEL_MIN_STAKE, le=rpg_game.DUEL_MAX_STAKE,
            description="Ставка в монетах RPG для дуэли с зеркальным двойником",
        ),
    ):
        if stake is not None:
            if difficulty != "normal":
                await self._reply(inter, "У дуэли свои правила. Уберите параметр сложности и оставьте ставку.")
                return
            if approach is None:
                await self._reply(inter, "Для дуэли выберите подход: Сила, Смекалка или Оберег.")
                return
            await self._action(inter, "duel", approach, stake=stake)
            return
        await self.solo.open(inter, difficulty)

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

    @rpg.sub_command(name="expedition", description="Открыть личную карту экспедиции")
    async def rpg_expedition(
        self,
        inter: disnake.GuildCommandInteraction,
        route: str | None = commands.Param(
            default=None,
            description="Маршрут для новой экспедиции",
            choices=_discord_choices(EXPEDITION_ROUTES),
        ),
    ):
        await self.expedition.open(inter, route)

    @rpg.sub_command(name="rest", description="Разбить лагерь и постепенно восстановить здоровье")
    async def rpg_rest(self, inter: disnake.GuildCommandInteraction):
        await self.rest.open(inter)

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

    @rpg.sub_command(name="craft", description="Изготовить предмет, переработать материал или открыть рецепт")
    async def rpg_craft(
        self,
        inter: disnake.GuildCommandInteraction,
        choice: str = commands.Param(name="recipe", description="Рецепт, переработка или изучение"),
    ):
        await self._action(inter, "craft", choice)

    @rpg.sub_command(name="recipes", description="Посмотреть открытые рецепты и способы изучения новых")
    async def rpg_recipes(self, inter: disnake.GuildCommandInteraction):
        player = await self._get_player(inter)
        await self._reply(inter, rpg_game.recipes(player))

    @rpg.sub_command(name="shop", description="Посмотреть товары и цены")
    async def rpg_shop(self, inter: disnake.GuildCommandInteraction):
        view = MarketLauncher(self.storage, inter.guild_id, inter.author.id)
        await send_interaction_response(inter, rpg_game.shop(), view=view, ephemeral=True)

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

    @rpg.sub_command(name="chest", description="Открыть один или несколько сундуков выбранной редкости")
    async def rpg_chest(
        self,
        inter: disnake.GuildCommandInteraction,
        rarity: str = commands.Param(
            default="normal",
            description="Редкость сундуков",
            choices=_discord_choices(rpg_game.CHEST_TYPES),
        ),
        quantity: int = commands.Param(
            default=1, ge=1, le=rpg_game.CHEST_BATCH_LIMIT, description="Сколько сундуков открыть сразу",
        ),
    ):
        await self._action(inter, "chest", rarity, quantity=quantity)

    @rpg.sub_command(name="train", description="Вложить очки в характеристику героя")
    async def rpg_train(
        self,
        inter: disnake.GuildCommandInteraction,
        skill: str = commands.Param(
            description="Какую характеристику развить",
            choices=_discord_choices(rpg_game.ATTRIBUTES),
        ),
        quantity: int = commands.Param(default=1, ge=1, le=rpg_game.MAX_LEVEL, description="Сколько очков вложить"),
    ):
        await self._action(inter, "train", skill, quantity=quantity)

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
        route: str | None = commands.Param(
            default=None,
            description="Маршрут для нового квеста",
            choices=_discord_choices(QUEST_ROUTES),
        ),
    ):
        await self.quest.open(inter, new, route)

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

    @rpg.sub_command(name="trade", description="Обменять или продать предметы, перевести монеты")
    async def rpg_trade(
        self,
        inter: disnake.GuildCommandInteraction,
        member: disnake.Member = commands.Param(description="Кому предложить сделку"),
        offer: str | None = commands.Param(default=None, description="Что вы отдаёте из сумки при сделке"),
        request: str | None = commands.Param(default=None, description="Что хотите получить при обмене"),
        offer_quantity: int = commands.Param(default=1, ge=1, le=99, description="Сколько предметов отдаёте"),
        request_quantity: int = commands.Param(
            default=1, ge=1, le=99, description="Сколько предметов хотите получить при обмене",
        ),
        price: int | None = commands.Param(
            default=None, ge=1, le=MAX_TRADE_PRICE, description="Цена всех предметов в монетах при продаже",
        ),
        coins: int | None = commands.Param(
            default=None, ge=1, le=MAX_COIN_TRANSFER, description="Сколько монет перевести без обмена",
        ),
    ):
        if coins is not None:
            if offer or request or price is not None or offer_quantity != 1 or request_quantity != 1:
                await self._reply(inter, "Для перевода заполните только `member` и `coins`.")
                return
            await launch_coin_transfer(inter, self.storage, member, coins)
            return
        if offer is None:
            await self._reply(inter, "Выберите предмет в `offer` или укажите сумму перевода в `coins`.")
            return
        await launch_trade(
            inter, self.storage, member, offer, request, offer_quantity, request_quantity, price=price,
        )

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

    # Подсказки учитывают содержимое сумки и изученные рецепты. Движок
    # проверяет выбор ещё раз в транзакции, когда игрок запускает команду.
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
        if action in {"craft", "equip", "use", "sell"}:
            player = await self._get_player(inter)
            if player is None:
                return {}

        return _search_choices(rpg_game.action_choices(player, action), current)


def setup(bot, logger):
    bot.add_cog(RpgCommands(bot))
