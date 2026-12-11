"""Расписание публичных визитов странствующего торговца."""

import random
import time

import disnake
from disnake.ext import tasks
from sqlalchemy.exc import SQLAlchemyError

from app.modules.alchemy_connect import RpgMerchantVisit
from app.modules.rpg_market import merchant_offer


MIN_INTERVAL = 60 * 60
MAX_INTERVAL = 2 * 60 * 60
MIN_DURATION = 10 * 60
MAX_DURATION = 15 * 60


class MerchantController:
    def __init__(self, bot, storage):
        self.bot = bot
        self.storage = storage

    def start_polling(self) -> None:
        if not self.check_visits.is_running():
            self.check_visits.start()

    def stop_polling(self) -> None:
        self.check_visits.cancel()

    @tasks.loop(seconds=15)
    async def check_visits(self) -> None:
        if not self.bot.is_ready():
            return
        guilds = {guild.id: guild for guild in self.bot.guilds if not guild.unavailable}
        if not guilds:
            return
        try:
            eligible = await self.storage.merchant_guilds(list(guilds))
        except SQLAlchemyError:
            self.bot.logger.exception("Не удалось прочитать расписание странствующего торговца.")
            return
        for guild_id in eligible:
            try:
                await self._check_guild(guilds[guild_id])
            except (disnake.HTTPException, SQLAlchemyError):
                self.bot.logger.exception("Не удалось обновить визит торговца на сервере %s.", guild_id)

    async def _check_guild(self, guild) -> None:
        visit = await self.storage.get_merchant_visit(guild.id)
        now = int(time.time())
        if visit is None:
            await self.storage.save_merchant_visit(RpgMerchantVisit(
                guild_id=guild.id, next_at=now + random.randint(MIN_INTERVAL, MAX_INTERVAL),
            ))
            return

        if visit.message_id is not None:
            if now < visit.ends_at:
                return
            await self._remove_message(visit)
            visit.message_id = visit.channel_id = visit.ends_at = None
            await self.storage.save_merchant_visit(visit)

        if now >= visit.next_at:
            await self._publish(guild, visit)

    async def _remove_message(self, visit) -> None:
        message = self.bot.get_partial_messageable(visit.channel_id).get_partial_message(visit.message_id)
        try:
            await message.delete()
        except disnake.NotFound:
            pass
        except disnake.Forbidden:
            self.bot.logger.warning("Нет доступа к сообщению торговца в канале %s.", visit.channel_id)

    async def _publish(self, guild, visit) -> None:
        selected = await self.storage.get_channel(guild.id)
        if selected is None:
            candidates = [
                channel for channel in guild.text_channels
                if channel.permissions_for(guild.default_role).view_channel
            ]
        else:
            candidates = [guild.get_channel(selected)]

        now = int(time.time())
        visit.next_at = now + random.randint(MIN_INTERVAL, MAX_INTERVAL)
        channels = []
        for channel in candidates:
            if not isinstance(channel, disnake.TextChannel):
                continue
            permissions = channel.permissions_for(guild.me)
            if permissions.view_channel and permissions.send_messages:
                channels.append(channel)
        random.shuffle(channels)

        for channel in channels:
            ends_at = int(time.time()) + random.randint(MIN_DURATION, MAX_DURATION)
            content, buttons = merchant_offer(guild.id, ends_at)
            try:
                message = await channel.send(content, components=buttons, allowed_mentions=disnake.AllowedMentions.none())
            except (disnake.Forbidden, disnake.NotFound):
                continue
            visit.message_id, visit.channel_id, visit.ends_at = message.id, channel.id, ends_at
            try:
                await self.storage.save_merchant_visit(visit)
            except SQLAlchemyError:
                await self._remove_message(visit)
                raise
            return

        await self.storage.save_merchant_visit(visit)
