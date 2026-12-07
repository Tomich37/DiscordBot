"""Правила экспедиции к Штормовому створу."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.modules.rpg_game import ITEMS, PARTY_COOLDOWN_SECONDS, ROLE_APPROACH, RpgError, approach_bonus, award


PARTY_LIMIT = 5
LOBBY_SECONDS = 120
ROUND_SECONDS = 45
MAX_ROUNDS = 12
ACTIONS = {
    "attack": "Атаковать",
    "guard": "Прикрыть",
    "support": "Поддержать",
    "retreat": "Отступить",
}
ENEMIES = ("Соляной дозорный", "Страж Штормового створа")
ACTIVE_PHASES = {"lobby", "combat"}


def new_quest(owner_id: int, now: float) -> dict:
    return {
        "quest_id": uuid4().hex,
        "phase": "lobby",
        "owner_id": owner_id,
        "member_ids": [owner_id],
        "deadline": now + LOBBY_SECONDS,
        "round": 0,
        "votes": {},
        "fighters": {},
        "log": "",
    }


def _snapshot(player: dict) -> dict:
    armor = player["equipment"].get("armor")
    role = player["role"]
    return {
        "role": role,
        "hp": player["hp"],
        "initial_hp": player["hp"],
        "max_hp": player["max_hp"],
        "armor": ITEMS[armor].power if armor else 0,
        "power": 5 + min(6, max(0, approach_bonus(player, ROLE_APPROACH[role]))),
        "retreated": False,
    }


def _alive(state: dict) -> dict[str, dict]:
    return {
        key: fighter
        for key, fighter in state["fighters"].items()
        if fighter["hp"] > 0 and not fighter["retreated"]
    }


def _enemy_turn(state: dict) -> tuple[str, int, bool]:
    if state["stage"] == 0:
        return "Точный выпад по одному бойцу", 7, False
    if state["enemy_hp"] * 2 <= state["enemy_max_hp"]:
        return "Обвал по всему отряду", 11, True
    if state["stage_round"] % 2:
        return "Прилив по всему отряду", 8, True
    return "Напор по одному бойцу", 14, False


def _set_enemy(state: dict, stage: int) -> None:
    party_size = len(state["member_ids"])
    max_hp = (8 + 5 * party_size) if stage == 0 else (18 + 10 * party_size)
    state.update(stage=stage, stage_round=1, enemy_hp=max_hp, enemy_max_hp=max_hp)


def _end(state: dict, players: dict[int, dict], phase: str, reason: str, now: float) -> str:
    state.update(phase=phase, deadline=None, votes={})
    lines = [reason]
    ready_at = datetime.fromtimestamp(now, timezone.utc) + timedelta(seconds=PARTY_COOLDOWN_SECONDS)
    for key, fighter in state["fighters"].items():
        player = players.get(int(key))
        if player is None or player.get("active_quest_id") != state["quest_id"]:
            continue
        # Накладываем потери экспедиции на актуальное здоровье, сохраняя внешние изменения.
        loss = fighter["initial_hp"] - fighter["hp"]
        player["hp"] = max(0, min(player["max_hp"], player["hp"] - loss))
        player.pop("active_quest_id")
        player["party_ready_at"] = ready_at.isoformat()
        if phase == "complete" and not fighter["retreated"]:
            lines.append(f"<@{key}> — {award(player, 45, 28, 'cache')}")

    state["log"] = "\n".join(lines)
    return reason


def _advance(state: dict, players: dict[int, dict], now: float) -> str:
    if not state["votes"]:
        return _end(state, players, "failed", "Раунд остался без действий. Вылазка закончилась.", now)

    # Пропущенный выбор превращается в личную защиту, если отряд продолжает раунд.
    live = _alive(state)
    votes = state["votes"]
    for key, fighter in live.items():
        if votes.get(key) == "retreat":
            fighter["retreated"] = True
    live = _alive(state)
    if not live:
        return _end(state, players, "failed", "Отряд отступил от Штормового створа.", now)

    _, danger, hits_party = _enemy_turn(state)
    power = 0
    cover = 0
    healed = 0
    supports = []
    for key, fighter in live.items():
        action = votes.get(key)
        if action == "attack":
            power += fighter["power"]
        elif action == "guard":
            cover = max(cover, 5 if fighter["role"] == "guardian" else 3)
        elif action == "support":
            supports.append(fighter)

    for supporter in supports:
        target = min(live.values(), key=lambda fighter: fighter["hp"] / fighter["max_hp"])
        restored = min(target["max_hp"] - target["hp"], 5 if supporter["role"] == "mystic" else 3)
        target["hp"] += restored
        healed += restored
        if restored == 0:
            power += 2

    state["enemy_hp"] = max(0, state["enemy_hp"] - power)
    if state["enemy_hp"] == 0 and state["stage"] == 1:
        return _end(state, players, "complete", "Страж повержен. Маяк снова горит, отряд вернулся с наградой!", now)
    if state["round"] >= MAX_ROUNDS:
        return _end(state, players, "failed", "Начался шторм, и отряду пришлось вернуться.", now)

    if state["enemy_hp"] == 0:
        _set_enemy(state, 1)
        note = "Дозорный повержен. Страж Штормового створа преградил дорогу к маяку."
    else:
        targets = list(live) if hits_party else [list(live)[(state["round"] - 1) % len(live)]]
        damage = 0
        for key in targets:
            fighter = live[key]
            padding = 3 if key not in votes else 0
            hit = min(fighter["hp"], max(0, danger - cover - fighter["armor"] - padding))
            fighter["hp"] -= hit
            damage += hit
        if not _alive(state):
            return _end(state, players, "failed", "Отряд потерял силы и покинул створ без награды.", now)
        note = f"Урон по противнику: {power}. Урон по отряду: {damage}."
        if healed:
            note += f" Восстановлено здоровья: {healed}."
        state["stage_round"] += 1

    state.update(round=state["round"] + 1, deadline=now + ROUND_SECONDS, votes={}, log=note)
    return note


def _lobby_action(state: dict, players: dict[int, dict], actor_id: int, action: str, now: float) -> str:
    members = state["member_ids"]
    owner = actor_id == state["owner_id"]
    if action == "join":
        if actor_id not in players:
            raise RpgError("Сначала создайте персонажа командой `/rpg create`.")
        if actor_id in members:
            raise RpgError("Вы уже в отряде.")
        if len(members) >= PARTY_LIMIT:
            raise RpgError("Отряд уже набран.")
        members.append(actor_id)
        return "Вы вступили в отряд."
    if action == "leave":
        if owner:
            raise RpgError("Ведущий может отменить сбор.")
        if actor_id not in members:
            raise RpgError("Вы не в этом отряде.")
        members.remove(actor_id)
        return "Вы покинули отряд."
    if action not in ("start", "cancel") or not owner:
        raise RpgError("Начать или отменить вылазку может только ведущий.")
    if action == "cancel":
        return _end(state, players, "cancelled", "Ведущий отменил сбор.", now)
    if len(members) < 2:
        raise RpgError("Для квеста нужны хотя бы два игрока.")
    for user_id in members:
        player = players.get(user_id)
        if player is None or player["hp"] <= 0:
            raise RpgError(f"<@{user_id}> нужен персонаж с запасом здоровья.")
        if player.get("active_quest_id"):
            raise RpgError(f"<@{user_id}> уже участвует в другом квесте.")
        ready_at = player.get("party_ready_at")
        if ready_at:
            ready_time = datetime.fromisoformat(ready_at).timestamp()
            if now < ready_time:
                raise RpgError(f"<@{user_id}> сможет выйти в вылазку <t:{int(ready_time)}:R>.")

    state["fighters"] = {str(user_id): _snapshot(players[user_id]) for user_id in members}
    for user_id in members:
        players[user_id]["active_quest_id"] = state["quest_id"]
    state.update(phase="combat", round=1, deadline=now + ROUND_SECONDS, log="Отряд вошёл в створ.")
    _set_enemy(state, 0)
    return "Вылазка началась."


def apply_action(
    state: dict,
    players: dict[int, dict],
    actor_id: int,
    action: str,
    now: float,
    *,
    expected_round: int | None = None,
) -> str:
    """Применяет действие к сохранённому квесту под общей транзакцией."""
    phase = state["phase"]
    if action == "tick":
        if phase not in ACTIVE_PHASES or now < state["deadline"]:
            return ""
        if phase == "lobby":
            return _end(state, players, "cancelled", "Время сбора вышло.", now)
        return _advance(state, players, now)
    if phase not in ACTIVE_PHASES:
        raise RpgError("Этот квест уже завершён.")
    if expected_round is not None and expected_round != state["round"]:
        raise RpgError("Этот раунд уже завершён. Используйте кнопки текущего раунда.")
    if now >= state["deadline"]:
        raise RpgError("Время выбора вышло. Обновите сообщение квеста.")
    if phase == "lobby":
        return _lobby_action(state, players, actor_id, action, now)
    if action not in ACTIONS:
        raise RpgError("Это действие недоступно после начала квеста.")
    key = str(actor_id)
    live = _alive(state)
    if key not in live:
        raise RpgError("В этом раунде могут действовать только бойцы отряда.")
    if key in state["votes"]:
        raise RpgError("Вы уже сделали выбор в этом раунде.")
    state["votes"][key] = action
    if state["votes"].keys() == live.keys():
        return _advance(state, players, now)
    return f"Вы выбрали «{ACTIONS[action]}»."


def describe(state: dict) -> str:
    title = "**Экспедиция к Штормовому створу**"
    if state["phase"] == "lobby":
        members = ", ".join(f"<@{user_id}>" for user_id in state["member_ids"])
        return (
            f"{title}\nВедущий: <@{state['owner_id']}>\n"
            f"Отряд ({len(state['member_ids'])}/{PARTY_LIMIT}): {members}\n"
            "Нужно хотя бы два персонажа с запасом здоровья. "
            f"Сбор закончится <t:{int(state['deadline'])}:R>."
        )
    if state["phase"] != "combat":
        return f"{title}\n{state['log']}"

    threat, _, _ = _enemy_turn(state)
    fighters = []
    for user_id, fighter in state["fighters"].items():
        if fighter["retreated"]:
            status = "отступил"
        elif fighter["hp"] <= 0:
            status = "выбыл"
        else:
            status = f"{fighter['hp']}/{fighter['max_hp']} здоровья"
            if user_id in state["votes"]:
                status += " · выбор сделан"
        fighters.append(f"<@{user_id}> — {status}")
    return "\n".join([
        title,
        f"**Раунд {state['round']}** · выбор до <t:{int(state['deadline'])}:t>",
        f"{ENEMIES[state['stage']]} — **{state['enemy_hp']}/{state['enemy_max_hp']}** здоровья",
        f"Следующее действие врага: **{threat}**.",
        state["log"],
        *fighters,
    ])
