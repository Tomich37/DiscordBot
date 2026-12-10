"""Личная панель одиночного похода и кнопки сохранённого раунда."""

import asyncio
import re
from pathlib import Path
from weakref import WeakValueDictionary

import disnake

from app.modules.interaction_response import defer_interaction, send_interaction_response
from app.modules.rpg_game import APPROACHES, DIFFICULTIES, RpgError
from app.modules.rpg_solo_game import CHECKS, ENEMIES, JOURNEY_KEY, journey_action, journey_actions, journey_panel, open_journey
from app.modules.rpg_talents import active_talents, known_talents


_BUTTON = re.compile(r"rpgsolo:(\d{1,20}):(\d{1,20}):([a-f0-9]{16}):([a-z]+)")
_EXTRA_LABELS = {"guard": "Прикрыться", "dodge": "Уклониться", "breathe": "Перевести дух", "retreat": "Отступить"}
_NO_MENTIONS = disnake.AllowedMentions.none()
_NO_CHARACTER = "Сначала создайте героя через /rpg profile."
_MONSTER_ART = Path(__file__).resolve().parents[1] / "assets" / "rpg" / "monsters"


def _art_payload(enemy_key: str | None, attachments) -> dict:
    payload = {"embed": None}
    if attachments is not None:
        payload["attachments"] = []
    if enemy_key not in ENEMIES:
        return payload

    filename = f"{enemy_key}.png"
    if attachments is not None and any(item.filename == filename for item in attachments):
        # Оставляем вложение текущего врага, чтобы Discord не загружал PNG заново каждый раунд.
        payload.pop("attachments")
    else:
        try:
            payload["file"] = disnake.File(_MONSTER_ART / filename, filename=filename)
        except OSError:
            return payload

    embed = disnake.Embed(color=0x508EAD)
    embed.set_image(url=f"attachment://{filename}")
    payload["embed"] = embed
    return payload


def build_solo_panel(guild_id: int, user_id: int, player: dict | None, notice: str, *, attachments=None) -> dict:
    state = player.get(JOURNEY_KEY) if player else None
    content = notice
    components = []
    enemy_key = None
    if state:
        content = f"{notice}\n\n{journey_panel(player)}"
        step = state["route"][state["stage"]]
        checking = step in CHECKS
        if not checking:
            enemy_key = step
        prefix = f"rpgsolo:{guild_id}:{user_id}:{state['token']}:"
        available = journey_actions(state)
        components = [
            disnake.ui.ActionRow(
                *(
                    disnake.ui.Button(
                        label=label if checking else f"Удар: {label}",
                        style=disnake.ButtonStyle.primary,
                        custom_id=prefix + key,
                    )
                    for key, label in APPROACHES.items()
                )
            ),
            disnake.ui.ActionRow(
                *(
                    disnake.ui.Button(
                        label=_EXTRA_LABELS[key],
                        style=disnake.ButtonStyle.secondary if key != "retreat" else disnake.ButtonStyle.danger,
                        custom_id=prefix + key,
                    )
                    for key in available if key in _EXTRA_LABELS
                )
            ),
        ]
        if not checking:
            spells = []
            for key, spell in active_talents(known_talents(player)).items():
                left = state.get("talent_ready", {}).get(key, 0) - state["round"]
                label = f"{spell.name} · {left} х." if left > 0 else spell.name
                spells.append(disnake.ui.Button(
                    label=label, style=disnake.ButtonStyle.success, custom_id=prefix + key,
                    disabled=left > 0 or (spell.effect == "heal" and player["hp"] == player["max_hp"]),
                ))
            if spells:
                components.append(disnake.ui.ActionRow(*spells))
    return {
        "content": content, "components": components, "allowed_mentions": _NO_MENTIONS,
        **_art_payload(enemy_key, attachments),
    }


class SoloController:
    def __init__(self, bot, storage, dashboard_factory=None):
        self.bot = bot
        self.storage = storage
        self.dashboard_factory = dashboard_factory
        self._locks = WeakValueDictionary()

    def _lock_for(self, key):
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock

    async def open(self, inter, difficulty):
        key = (inter.guild_id, inter.author.id)
        async with self._lock_for(key):
            payload, _ = await self._payload(key, lambda player: open_journey(player, difficulty))
            try:
                await send_interaction_response(inter, **payload, ephemeral=True)
            finally:
                if file := payload.get("file"):
                    file.close()

    async def on_button(self, inter):
        match = _BUTTON.fullmatch(inter.data.custom_id or "")
        if match is None:
            return
        guild, user, token, action = match.groups()
        key = (int(guild), int(user))
        if (inter.guild_id, inter.author.id) != key:
            await inter.response.send_message("Этот поход открыт для другого игрока.", ephemeral=True)
            return
        if not await defer_interaction(inter, self.bot.logger, "хода в одиночном походе", with_message=False):
            return
        async with self._lock_for(key):
            attachments = getattr(getattr(inter, "message", None), "attachments", ())
            payload, report = await self._payload(
                key, lambda player: journey_action(player, action, token), attachments=attachments,
            )
            if report is None and payload.get("components") == []:
                # Просроченный клик после победы не должен убирать уже показанный итог.
                await inter.followup.send(payload["content"], ephemeral=True)
            else:
                try:
                    await inter.edit_original_response(**payload)
                finally:
                    if file := payload.get("file"):
                        file.close()
                    if report is not None:
                        await self._publish_report(inter, *report)

    async def _publish_report(self, inter, difficulty, notice):
        channel = inter.channel
        if channel is None:
            return
        journal = "\n".join(f"> {line}" for line in notice.splitlines())
        try:
            await channel.send(
                f"**Итоги похода · {DIFFICULTIES[difficulty]} сложность**\n"
                f"Путешественник — <@{inter.author.id}>\n"
                f"{journal}\n\n"
                "Хочешь отправиться в свой поход? Открой `/rpg profile`.",
                allowed_mentions=_NO_MENTIONS,
            )
        except disnake.HTTPException as error:
            self.bot.logger.warning("Не удалось опубликовать итог похода в канале %s: %s", channel.id, error)

    async def _payload(self, key, operation, *, attachments=None):
        player_state = None
        finished_difficulty = None

        def mutate(player):
            nonlocal player_state, finished_difficulty
            active = player.get(JOURNEY_KEY)
            notice = operation(player)
            if active and not player.get(JOURNEY_KEY):
                finished_difficulty = active["difficulty"]
            player_state = player
            return notice

        try:
            notice = await self.storage.mutate(*key, mutate)
        except RpgError as error:
            notice = str(error)
            player_state = await self.storage.get(*key)
        report = None if finished_difficulty is None else (finished_difficulty, notice)
        if report is not None and self.dashboard_factory:
            view = self.dashboard_factory(*key, player_state, notice)
            payload = {
                "content": view.text, "view": view, "allowed_mentions": _NO_MENTIONS,
                **_art_payload(None, attachments),
            }
        else:
            payload = build_solo_panel(*key, player_state, notice or _NO_CHARACTER, attachments=attachments)
        return payload, report
