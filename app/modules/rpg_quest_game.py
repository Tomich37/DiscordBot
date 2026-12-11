"""Правила групповых экспедиций и раундов боя."""

import random
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.modules.rpg_game import (
    COMPANIONS,
    PARTY_COOLDOWN_SECONDS,
    ROLE_APPROACH,
    RpgError,
    _remove_item,
    adventure_reward,
    approach_bonus,
    armor_bonus,
    check_bonus,
    combat_bonus,
    credit_loot,
    dodge_chance,
    ensure_no_solo_journey,
    ensure_rest_finished,
    talent_attribute_power,
)
from app.modules.rpg_talents import MAX_LEVEL, TALENTS, active_talents, attack_growth, combat_xp, known_talents, passive_bonus


PARTY_LIMIT = 5
LOBBY_SECONDS = 120
ROUND_SECONDS = 45
MAX_ROUNDS = 12
ACTIONS = {
    "attack": "Атаковать",
    "guard": "Прикрыть",
    "support": "Поддержать",
    "retreat": "Отступить",
    "ward": "Соляной оберег",
    "balm": "Походный бальзам",
}
QUEST_ROUTES = {"strait": "Штормовой створ", "reef": "Риф стеклянных фонарей"}
ROUTE_ENEMIES = {
    "strait": ("Соляной дозорный", "Страж Штормового створа"),
    "reef": ("Фонарная стая", "Хрустальная скатница"),
}
ROUTE_LOG = {
    "strait": (
        "Отряд вошёл в створ.",
        "Дозорный повержен. Страж Штормового створа преградил дорогу к маяку.",
        "Страж повержен. Маяк снова горит, отряд вернулся с наградой!",
    ),
    "reef": (
        "Отряд спустился к стеклянным фонарям.",
        "Стая рассеялась. Из глубины поднялась Хрустальная скатница.",
        "Скатница скрылась в глубине. Отряд зажёг фонари рифа и вернулся с наградой!",
    ),
}
ACTIVE_PHASES = {"lobby", "combat"}
SCOUT_MARK_DAMAGE = 2
SCOUT_MARK_ROUNDS = 2
GUARDIAN_CARRYOVER = 2
COMPANION_ACTIONS = {"tern": "attack", "otter": "guard", "moth": "support"}
SUPPLY_ITEMS = {"ward": "ward_tonic", "balm": "field_balm"}
WARD_COVER = 8
BALM_HEALING = 10


def new_quest(owner_id: int, now: float, route: str = "strait") -> dict:
    if route not in QUEST_ROUTES:
        raise RpgError("Выберите один из доступных маршрутов.")
    return {
        "quest_id": uuid4().hex,
        "route": route,
        "phase": "lobby",
        "owner_id": owner_id,
        "member_ids": [owner_id],
        "deadline": now + LOBBY_SECONDS,
        "round": 0,
        "votes": {},
        "fighters": {},
        "log": "",
    }


def _snapshot(player: dict, now: float) -> dict:
    role = player["role"]
    level = min(MAX_LEVEL, player["level"])
    talents = known_talents(player)
    force_bonus = combat_bonus(approach_bonus(player, "force"))
    fighter = {
        "role": role,
        "name": player["name"],
        "level": level,
        "talents": list(talents),
        "hp": player["hp"],
        "initial_hp": player["hp"],
        "max_hp": player["max_hp"],
        "armor": armor_bonus(player) + passive_bonus(talents, "armor", level),
        "power": 5 + check_bonus(approach_bonus(player, ROLE_APPROACH[role]), base=6) + attack_growth(level) + force_bonus,
        "force_bonus": force_bonus,
        "healing_bonus": combat_bonus(approach_bonus(player, "ward")),
        "evasion": dodge_chance(approach_bonus(player, "wit")),
        "attribute_power": talent_attribute_power(player),
        "retreated": False,
    }
    companion = player.get("companion")
    if companion and companion["kind"] in COMPANION_ACTIONS:
        returns_at = companion.get("returns_at")
        if returns_at is None or returns_at <= now:
            fighter["companion"] = companion["kind"]
    return fighter


def _companion_bonus(fighter: dict, action: str) -> int:
    return int(COMPANION_ACTIONS.get(fighter.get("companion")) == action)


def _alive(state: dict) -> dict[str, dict]:
    return {
        key: fighter
        for key, fighter in state["fighters"].items()
        if fighter["hp"] > 0 and not fighter["retreated"]
    }


def _fighter_talents(fighter: dict) -> list | tuple:
    return fighter["talents"] if "talents" in fighter else known_talents({"role": fighter["role"], "level": 1})


def spell_choices(state: dict, actor_id: int) -> list[tuple[str, str, str]]:
    """Показывает готовые умения и подходящие цели для выбранного бойца."""
    if state["phase"] != "combat":
        raise RpgError("Бой уже закончился.")
    key = str(actor_id)
    live = _alive(state)
    if key not in live or key in state["votes"]:
        raise RpgError("Сейчас вы не можете сделать ход в этом раунде.")
    fighter = live[key]
    known = _fighter_talents(fighter)
    options = []
    for skill, spell in active_talents(known).items():
        if fighter.get("talent_ready", {}).get(skill, 0) > state["round"]:
            continue
        description = spell.description(fighter.get("level", 1), known, attribute_power=fighter.get("attribute_power", 0))
        if spell.effect == "heal":
            for target, ally in live.items():
                if ally["hp"] < ally["max_hp"]:
                    name = ally.get("name") or f"Союзник {state['member_ids'].index(int(target)) + 1}"
                    if target == key:
                        name = "себя"
                    options.append((f"spell:{skill}:{target}", f"{spell.name} → {name}", description))
        else:
            options.append((f"spell:{skill}", spell.name, description))
    return options


def _spend_supply(action: str, player: dict, live: dict[str, dict], votes: dict) -> None:
    """Списывает припас вместе с записью выбора под блокировкой персонажа."""
    if action == "ward" and "ward" in votes.values():
        raise RpgError("Кто-то из отряда уже подготовил оберег на этот раунд. Выберите другое действие.")
    if action == "balm" and all(fighter["hp"] >= fighter["max_hp"] for fighter in live.values()):
        raise RpgError("Все бойцы, которые ещё в строю, здоровы. Бальзам пока не нужен.")
    _remove_item(player, SUPPLY_ITEMS[action])


def _enemy_turn(state: dict) -> tuple[str, int, bool]:
    if state.get("route", "strait") == "reef":
        if state["stage"] == 0:
            return "Рой осколков по всему отряду", 5, True
        if state["enemy_hp"] * 2 <= state["enemy_max_hp"]:
            return "Преломлённый луч по одному бойцу", 13, False
        if state["stage_round"] % 2:
            return "Удар стеклянным плавником по одному бойцу", 11, False
        return "Световой шквал по всему отряду", 8, True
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
    max_hp += attack_growth(state.get("combat_level", 1)) * party_size * (2 if stage == 0 else 3)
    state.update(stage=stage, stage_round=1, enemy_hp=max_hp, enemy_max_hp=max_hp)
    state.pop("mark_until", None)


def _end(state: dict, players: dict[int, dict], phase: str, reason: str, now: float, *, rng=random) -> str:
    state.update(phase=phase, deadline=None, votes={})
    lines = [reason]
    reef = state.get("route", "strait") == "reef"
    loot = "beacon_shard" if reef else "cache"
    epic_reward = phase == "complete" and reef and len(_alive(state)) == len(state["member_ids"])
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
            reward = adventure_reward(player, combat_xp(45, fighter.get("level", 1)), 28, loot, rng=rng)
            if epic_reward:
                reward += f" За возвращение всем отрядом — {credit_loot(player, 'epic_cache')}"
            lines.append(f"<@{key}> — {reward}")

    state["log"] = "\n".join(lines)
    return reason


def _advance(state: dict, players: dict[int, dict], now: float, rng) -> str:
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
        route_name = QUEST_ROUTES[state.get("route", "strait")]
        return _end(state, players, "failed", f"Отряд отступил. Маршрут «{route_name}» не пройден.", now)

    _, transition, victory = ROUTE_LOG[state.get("route", "strait")]
    _, danger, hits_party = _enemy_turn(state)
    danger += (state.get("combat_level", 1) - 1) // 6
    power = 0
    cover = state.pop("reserve_cover", 0)
    weaken = 0
    healed = 0
    supports = []
    spell_heals = []
    supply_log = []
    scout_attacked = False
    for key, fighter in live.items():
        action = votes.get(key)
        known = _fighter_talents(fighter)
        level = fighter.get("level", 1)
        if action == "attack":
            power += fighter["power"] + _companion_bonus(fighter, "attack") + passive_bonus(known, "attack", level)
            scout_attacked = scout_attacked or fighter["role"] == "scout"
        elif action == "guard":
            guardian = fighter["role"] == "guardian"
            defense = (5 if guardian else 3) + _companion_bonus(fighter, "guard")
            cover = max(cover, defense + fighter.get("force_bonus", 0) + passive_bonus(known, "shielding", level))
            if guardian:
                state["reserve_cover"] = GUARDIAN_CARRYOVER
        elif action == "support":
            healing = (5 if fighter["role"] == "mystic" else 3) + _companion_bonus(fighter, "support")
            healing += fighter.get("healing_bonus", 0) + passive_bonus(known, "healing", level)
            supports.append((healing, False))
        elif action == "ward":
            cover = max(cover, WARD_COVER)
            supply_log.append("Соляной оберег прикрыл отряд.")
        elif action == "balm":
            supports.append((BALM_HEALING, True))
        elif action and action.startswith("spell:"):
            skill, _, target = action.removeprefix("spell:").partition(":")
            spell = TALENTS[skill]
            effect = spell.strength(level, known, attribute_power=fighter.get("attribute_power", 0))
            fighter.setdefault("talent_ready", {})[skill] = state["round"] + spell.cooldown
            if spell.effect == "strike":
                power += effect
                scout_attacked = scout_attacked or fighter["role"] == "scout"
            elif spell.effect == "cover":
                cover = max(cover, effect)
            elif spell.effect == "weaken":
                weaken = max(weaken, effect)
            elif target in live:
                spell_heals.append((live[target], effect))
            supply_log.append(f"<@{key}> — «{spell.name}».")

    # Метка помогает только при атаке. Несколько Следопытов продлевают её, но не складывают урон.
    if power and state.get("mark_until", 0) >= state["round"]:
        power += SCOUT_MARK_DAMAGE

    # Сначала лечим умениями, затем применяем бальзам к самому раненому бойцу в строю.
    for target, healing in spell_heals:
        restored = min(target["max_hp"] - target["hp"], healing)
        target["hp"] += restored
        healed += restored
    for healing, balm in sorted(supports, key=lambda support: support[1]):
        target = min(live.values(), key=lambda fighter: fighter["hp"] / fighter["max_hp"])
        restored = min(target["max_hp"] - target["hp"], healing)
        target["hp"] += restored
        healed += restored
        if balm:
            supply_log.append(f"Походный бальзам восстановил {restored} здоровья.")
        elif restored == 0:
            power += 2

    supply_summary = f" {' '.join(supply_log)}" if supply_log else ""
    state["enemy_hp"] = max(0, state["enemy_hp"] - power)
    if state["enemy_hp"] == 0 and state["stage"] == 1:
        return _end(state, players, "complete", victory + supply_summary, now, rng=rng)
    if state["round"] >= MAX_ROUNDS:
        return _end(state, players, "failed", "Начался шторм, и отряду пришлось вернуться." + supply_summary, now)

    if state["enemy_hp"] == 0:
        _set_enemy(state, 1)
        note = transition
    else:
        if scout_attacked:
            state["mark_until"] = state["round"] + SCOUT_MARK_ROUNDS
        elif state.get("mark_until", 0) <= state["round"]:
            state.pop("mark_until", None)
        targets = list(live) if hits_party else [list(live)[(state["round"] - 1) % len(live)]]
        damage = 0
        evaded = 0
        for key in targets:
            fighter = live[key]
            padding = 3 if key not in votes else 0
            hit = min(fighter["hp"], max(0, danger - weaken - cover - fighter["armor"] - padding))
            chance = fighter.get("evasion", 0)
            if hit and chance and rng.randint(1, 100) <= chance:
                evaded += 1
                continue
            fighter["hp"] -= hit
            damage += hit
        if not _alive(state):
            return _end(state, players, "failed", "Отряд потерял силы и покинул маршрут без награды." + supply_summary, now)
        note = f"Урон по противнику: {power}. Урон по отряду: {damage}."
        if evaded:
            note += f" Уклонений: {evaded}."
        if healed:
            note += f" Восстановлено здоровья: {healed}."
        state["stage_round"] += 1

    note += supply_summary
    state.update(round=state["round"] + 1, deadline=now + ROUND_SECONDS, votes={}, log=note)
    return note


def _lobby_action(state: dict, players: dict[int, dict], actor_id: int, action: str, now: float) -> str:
    members = state["member_ids"]
    owner = actor_id == state["owner_id"]
    if action == "join":
        if actor_id not in players:
            raise RpgError("Сначала создайте персонажа командой `/rpg profile` → «Создать героя».")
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
        if player is None:
            raise RpgError(f"<@{user_id}> нужен персонаж с запасом здоровья.")
        if player.get("active_quest_id"):
            raise RpgError(f"<@{user_id}> уже участвует в другом квесте.")
        try:
            ensure_no_solo_journey(player)
            ensure_rest_finished(player, now)
        except RpgError as error:
            raise RpgError(f"<@{user_id}> · {error}") from error
        if player["hp"] <= 0:
            raise RpgError(f"<@{user_id}> нужен персонаж с запасом здоровья.")
        ready_at = player.get("party_ready_at")
        if ready_at:
            ready_time = datetime.fromisoformat(ready_at).timestamp()
            if now < ready_time:
                raise RpgError(f"<@{user_id}> сможет выйти в вылазку <t:{int(ready_time)}:R>.")

    state["fighters"] = {str(user_id): _snapshot(players[user_id], now) for user_id in members}
    state["combat_level"] = sum(fighter["level"] for fighter in state["fighters"].values()) // len(members)
    for user_id in members:
        players[user_id]["active_quest_id"] = state["quest_id"]
    intro, _, _ = ROUTE_LOG[state.get("route", "strait")]
    state.update(phase="combat", round=1, deadline=now + ROUND_SECONDS, log=intro)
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
    rng=random,
) -> str:
    """Применяет действие к сохранённому квесту под общей транзакцией."""
    phase = state["phase"]
    if action == "tick":
        if phase not in ACTIVE_PHASES or now < state["deadline"]:
            return ""
        if phase == "lobby":
            return _end(state, players, "cancelled", "Время сбора вышло.", now)
        return _advance(state, players, now, rng)
    if phase not in ACTIVE_PHASES:
        raise RpgError("Этот квест уже завершён.")
    if expected_round is not None and expected_round != state["round"]:
        raise RpgError("Этот раунд уже завершён. Используйте кнопки текущего раунда.")
    if now >= state["deadline"]:
        raise RpgError("Время выбора вышло. Обновите сообщение квеста.")
    if phase == "lobby":
        return _lobby_action(state, players, actor_id, action, now)
    is_spell = action.startswith("spell:")
    if not is_spell and action not in ACTIONS:
        raise RpgError("Это действие недоступно после начала квеста.")
    key = str(actor_id)
    live = _alive(state)
    if key not in live:
        raise RpgError("В этом раунде могут действовать только бойцы отряда.")
    if key in state["votes"]:
        raise RpgError("Вы уже сделали выбор в этом раунде.")
    label = ACTIONS.get(action)
    if is_spell:
        legal = {value: name for value, name, _ in spell_choices(state, actor_id)}
        if action not in legal:
            raise RpgError("Умение или выбранная цель сейчас недоступны.")
        label = legal[action]
    if action in SUPPLY_ITEMS:
        player = players.get(actor_id)
        if player is None:
            raise RpgError("Персонаж не найден. Не удалось применить припас.")
        _spend_supply(action, player, live, state["votes"])
    state["votes"][key] = action
    if state["votes"].keys() == live.keys():
        return _advance(state, players, now, rng)
    return f"Вы выбрали «{label}»."


def describe(state: dict) -> str:
    route = state.get("route", "strait")
    title = f"**Экспедиция «{QUEST_ROUTES[route]}»**"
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

    threat, danger, _ = _enemy_turn(state)
    danger += (state.get("combat_level", 1) - 1) // 6
    effects = []
    mark_until = state.get("mark_until", 0)
    if mark_until >= state["round"]:
        rounds = mark_until - state["round"] + 1
        effects.append(f"Метка Следопыта: +{SCOUT_MARK_DAMAGE} к атаке отряда (раундов: {rounds}).")
    if cover := state.get("reserve_cover", 0):
        effects.append(f"Прикрытие Хранителя: −{cover} к входящему урону в этом раунде.")
    prepared = [ACTIONS[action] for action in state["votes"].values() if action in SUPPLY_ITEMS]
    if prepared:
        effects.append(f"Припасы в этом раунде: {', '.join(prepared)}.")
    fighters = []
    for user_id, fighter in state["fighters"].items():
        if fighter["retreated"]:
            status = "отступил"
        elif fighter["hp"] <= 0:
            status = "выбыл"
        else:
            status = f"{fighter['hp']}/{fighter['max_hp']} здоровья"
            if companion := COMPANIONS.get(fighter.get("companion")):
                status += f" · спутник: {companion[0]}"
            if user_id in state["votes"]:
                status += " · выбор сделан"
        fighters.append(f"<@{user_id}> — {status}")
    return "\n".join([
        title,
        f"**Раунд {state['round']}** · выбор до <t:{int(state['deadline'])}:t>",
        f"{ROUTE_ENEMIES[route][state['stage']]} — **{state['enemy_hp']}/{state['enemy_max_hp']}** здоровья",
        f"Следующее действие врага: **{threat}** · урон до защиты: **{danger}**.",
        *effects,
        state["log"],
        *fighters,
    ])
