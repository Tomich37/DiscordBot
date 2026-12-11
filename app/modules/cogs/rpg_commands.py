import disnake
from disnake.ext import commands

from app.modules.interaction_response import defer_interaction, send_interaction_response
from app.modules.rpg_channel import RpgChannelRestricted, allow_component, channel_denial
from app.modules.rpg_dashboard import Dashboard, open_dashboard
from app.modules.rpg_expedition_ui import ExpeditionController
from app.modules.rpg_market import buy_from_merchant
from app.modules.rpg_merchant import MerchantController
from app.modules.rpg_quest_ui import QuestController
from app.modules.rpg_rest_ui import RestController
from app.modules.rpg_solo_ui import SoloController
from app.modules.rpg_storage import RpgStorage


class RpgAdminView(disnake.ui.View):
    def __init__(self, storage, guild_id, author_id):
        super().__init__(timeout=180)
        self.storage = storage
        self.guild_id = guild_id
        self.author_id = author_id

    @staticmethod
    def status(channel_id):
        return f"Игровой канал: <#{channel_id}>." if channel_id is not None else "RPG доступна во всех каналах сервера."

    async def interaction_check(self, inter):
        if (inter.guild_id, inter.author.id) == (self.guild_id, self.author_id) and inter.permissions.administrator:
            return True
        await inter.response.send_message("Настройка доступна администратору, который открыл панель.", ephemeral=True)
        return False

    async def _change(self, inter, channel_id):
        if await defer_interaction(inter, inter.bot.logger, "настройки канала RPG", with_message=False):
            await self.storage.set_channel(self.guild_id, channel_id)
            await inter.edit_original_response(content=self.status(channel_id), view=self)

    @disnake.ui.channel_select(placeholder="Выбрать игровой канал", channel_types=[disnake.ChannelType.text], row=0)
    async def select_channel(self, select, inter):
        await self._change(inter, select.values[0].id)

    @disnake.ui.button(label="Разрешить во всех каналах", style=disnake.ButtonStyle.secondary, row=1)
    async def reset(self, button, inter):
        await self._change(inter, None)


class RpgCommands(commands.Cog):
    def __init__(self, bot):
        self.storage = RpgStorage(bot.async_db)
        self.quest = QuestController(bot, self.storage)
        self.merchant = MerchantController(bot, self.storage)
        self.expedition = ExpeditionController(bot, self.storage)
        self.rest = RestController(bot, self.storage)
        self.solo = SoloController(bot, self.storage, self._dashboard_after_solo)

    def _dashboard_after_solo(self, guild_id, user_id, player, notice):
        return Dashboard(
            self.storage, self.expedition, self.quest, self.rest, self.solo,
            guild_id, user_id, player, page="world", notice=notice,
        )

    @commands.Cog.listener()
    async def on_ready(self):
        self.quest.start_polling()
        self.merchant.start_polling()

    @commands.Cog.listener()
    async def on_button_click(self, inter: disnake.MessageInteraction):
        prefix, _, action = (inter.data.custom_id or "").partition(":")
        if prefix == "rpgmerchant":
            ends_at, _, key = action.partition(":")
            if (
                inter.guild_id is not None and ends_at.isascii() and ends_at.isdecimal()
                and await allow_component(inter, self.storage)
            ):
                await buy_from_merchant(inter, self.storage, int(ends_at), key)
            return
        controller = {
            "rpgq": self.quest, "rpgexp": self.expedition, "rpgrest": self.rest, "rpgsolo": self.solo,
        }.get(prefix)
        if controller is not None and inter.guild_id is not None and await allow_component(inter, self.storage):
            await controller.on_button(inter)

    def cog_unload(self):
        self.quest.stop_polling()
        self.merchant.stop_polling()

    @commands.slash_command(
        name="rpg",
        description="Персонажи, вылазки и приключения",
        contexts=disnake.InteractionContextTypes(guild=True),
    )
    async def rpg(self, inter: disnake.GuildCommandInteraction):
        if denial := await channel_denial(inter, self.storage):
            raise RpgChannelRestricted(denial)

    @rpg.sub_command(name="profile", description="Персонаж, сумка и характеристики")
    async def rpg_profile(self, inter: disnake.GuildCommandInteraction):
        await open_dashboard(inter, self.storage, self.expedition, self.quest, self.rest, self.solo)

    @rpg.sub_command(name="world", description="Походы, экспедиции, квесты и привал")
    async def rpg_world(self, inter: disnake.GuildCommandInteraction):
        await open_dashboard(inter, self.storage, self.expedition, self.quest, self.rest, self.solo, page="world")

    @rpg.sub_command(name="trade", description="Лавка, продажа, обмен и переводы")
    async def rpg_trade(self, inter: disnake.GuildCommandInteraction):
        await open_dashboard(inter, self.storage, self.expedition, self.quest, self.rest, self.solo, page="trade")

    async def cog_slash_command_error(self, inter, error):
        if isinstance(error, RpgChannelRestricted):
            message = str(error)
        elif isinstance(error, commands.MissingPermissions):
            message = "Настроить канал RPG может только администратор сервера."
        else:
            return False
        await send_interaction_response(inter, message, ephemeral=True)
        return True

    @commands.slash_command(
        name="rpg_admin",
        description="Настроить канал для RPG на сервере",
        contexts=disnake.InteractionContextTypes(guild=True),
        default_member_permissions=disnake.Permissions(administrator=True),
    )
    @commands.has_guild_permissions(administrator=True)
    async def rpg_admin(self, inter: disnake.GuildCommandInteraction):
        view = RpgAdminView(self.storage, inter.guild_id, inter.author.id)
        selected = await self.storage.get_channel(inter.guild_id)
        await send_interaction_response(inter, view.status(selected), view=view, ephemeral=True)


def setup(bot, logger):
    bot.add_cog(RpgCommands(bot))
