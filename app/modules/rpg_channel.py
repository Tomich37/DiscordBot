"""Проверка канала у команд и игровых компонентов RPG."""

from disnake.ext import commands


class RpgChannelRestricted(commands.CheckFailure):
    """Игра ограничена выбранным каналом сервера."""


async def channel_denial(inter, storage) -> str | None:
    channel_id = await storage.get_channel(inter.guild_id)
    if channel_id is not None and channel_id != inter.channel_id:
        return f"На этом сервере RPG доступна в <#{channel_id}>. Откройте там `/rpg profile`."
    return None


async def allow_component(inter, storage) -> bool:
    denial = await channel_denial(inter, storage)
    if denial is None:
        return True
    await inter.response.send_message(denial, ephemeral=True)
    return False
