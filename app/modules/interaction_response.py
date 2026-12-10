import logging
from datetime import datetime, timezone
from time import monotonic

import disnake
from disnake.ext import commands


_LOGGER = logging.getLogger(__name__)


class InitialResponseUnavailable(commands.CommandError):
    """Discord закрыл взаимодействие до подтверждения команды."""


SLASH_COMMANDS_WITH_CUSTOM_RESPONSE = frozenset({
    "alchemy_combine",
    "anonimuska",
    "contest",
    "convert",
    "cookie",
    "giveaway_create",
    "play",
    "recruitment_create",
    "sport add",
    "sport cancel",
    "sport cancel_my",
})

EPHEMERAL_SLASH_COMMANDS = frozenset({
    "alchemy_inventory",
    "alchemy_recipes",
    "balance",
    "rpg ability",
    "rpg adventure",
    "rpg buy",
    "rpg chest",
    "rpg class",
    "rpg companion adopt",
    "rpg companion collect",
    "rpg companion send",
    "rpg companion status",
    "rpg craft",
    "rpg create",
    "rpg equip",
    "rpg expedition",
    "rpg explore",
    "rpg inventory",
    "rpg profile",
    "rpg quest",
    "rpg recipes",
    "rpg rest",
    "rpg sell",
    "rpg shop",
    "rpg train",
    "rpg tutorial",
    "rpg unequip",
    "rpg use",
    "sport create",
    "sport finish",
    "sport join",
})


def get_interaction_command_name(inter) -> str:
    """Извлекает полный путь команды из payload Discord: например, `sport add`."""

    data = getattr(inter, "data", None)
    root_name = getattr(data, "name", None)
    if root_name:
        # У объектов Disnake этот метод штатно возвращает цепочку групп и подкоманд.
        chain_getter = getattr(data, "_get_chain_and_kwargs", None)
        if callable(chain_getter):
            chain, _ = chain_getter()
            return " ".join((root_name, *chain))

        # Запасной путь полезен для совместимости и тестовых interaction-объектов.
        command_parts = [root_name]
        options = getattr(data, "options", None) or []
        while options:
            option = options[0]
            value = getattr(option, "value", None)
            if value is not None:
                break
            option_name = getattr(option, "name", None)
            if not option_name:
                break
            command_parts.append(option_name)
            options = getattr(option, "options", None) or []
        return " ".join(command_parts)

    command = getattr(inter, "application_command", None)
    if command and getattr(command, "qualified_name", None):
        return command.qualified_name
    if command and getattr(command, "name", None):
        return command.name

    if data and getattr(data, "custom_id", None):
        return data.custom_id
    return "неизвестно"


async def acknowledge_slash_command(bot, inter, command_name: str) -> None:
    """Подтверждает обычную слеш-команду до начала долгой работы."""
    root_command_name = command_name.split(maxsplit=1)[0]
    if (
        command_name in SLASH_COMMANDS_WITH_CUSTOM_RESPONSE
        or root_command_name in SLASH_COMMANDS_WITH_CUSTOM_RESPONSE
        or inter.response.is_done()
    ):
        return

    amount_option = "coins" if command_name == "rpg trade" else None
    options = getattr(inter, "filled_options", None) if amount_option else None
    ephemeral = command_name in EPHEMERAL_SLASH_COMMANDS or bool(options and amount_option in options)
    logger = getattr(bot, "logger", _LOGGER)
    if not await defer_interaction(inter, logger, f"/{command_name}", ephemeral=ephemeral):
        raise InitialResponseUnavailable("Discord не принял подтверждение команды.")
    bot._deferred_interactions[inter.id] = ephemeral


async def defer_interaction(inter, logger, action: str, **response_options) -> bool:
    """Возвращает False, если Discord больше не принимает первое подтверждение."""
    started = monotonic()
    created_at = getattr(inter, "created_at", None)
    age = (datetime.now(timezone.utc) - created_at).total_seconds() if created_at else None
    try:
        await inter.response.defer(**response_options)
    except disnake.NotFound as error:
        if error.code != 10062:
            raise
        logger.warning(
            "Discord отклонил подтверждение %s (код %s, ID взаимодействия %s, "
            "возраст до запроса %s, ожидание HTTP %.3f с).",
            action, error.code, inter.id, f"{age:.3f} с" if age is not None else "неизвестен",
            monotonic() - started,
        )
        return False
    return True


async def send_interaction_response(inter, *args, **kwargs):
    """Редактирует отложенный ответ либо отправляет обычный ответ interaction."""
    deferred_interactions = getattr(
        inter.bot,
        "_deferred_interactions",
        {},
    )
    if inter.id not in deferred_interactions:
        return await inter.send(*args, **kwargs)

    deferred_ephemeral = deferred_interactions[inter.id]
    requested_ephemeral = kwargs.get("ephemeral", False)
    if requested_ephemeral != deferred_ephemeral:
        status = (
            "Результат отправлен отдельным сообщением."
            if deferred_ephemeral
            else "Запрос обработан. Подробности доступны только вам."
        )
        # Сначала завершаем отложенный ответ, иначе Discord может принять
        # первый follow-up за него и проигнорировать его флаг приватности.
        await inter.edit_original_response(content=status, embed=None, view=None)
        result = await inter.followup.send(*args, **kwargs)
        deferred_interactions.pop(inter.id, None)
        return result

    edit_kwargs = dict(kwargs)
    edit_kwargs.pop("ephemeral", None)
    edit_kwargs.pop("tts", None)
    result = await inter.edit_original_response(*args, **edit_kwargs)
    deferred_interactions.pop(inter.id, None)
    return result


def clear_deferred_interaction_response(bot, inter) -> None:
    """Освобождает отметку после завершения обработчика команды."""
    bot._deferred_interactions.pop(inter.id, None)
