"""Одиночные маршруты, проверки и раунды боя."""

import random
import time
from dataclasses import dataclass
from uuid import uuid4

from app.modules.rpg_game import (
    APPROACHES, DIFFICULTIES, JOURNEY_INTERVAL, SOLO_JOURNEY_KEY, RpgError,
    adventure_reward, approach_bonus, check_bonus, combat_bonus, credit_loot, dodge_chance, ensure_rest_finished,
    hurt, sync_health, talent_attribute_power,
)
from app.modules.rpg_talents import MAX_LEVEL, active_talents, attack_growth, combat_xp, known_talents, passive_bonus


@dataclass(frozen=True)
class Enemy:
    name: str
    hp: int
    defense: tuple[int, int, int]
    damage: int
    speed: int
    pattern: tuple[str, ...]


# Защита в порядке «Сила, Смекалка, Оберег».
ENEMIES = {
    "crab": Enemy("Камышовый краб", 11, (11, 6, 9), 4, 8, ("heavy", "rest", "quick")),
    "sprite": Enemy("Болотный огонёк", 10, (10, 9, 6), 4, 8, ("quick", "rest", "heavy")),
    "rat": Enemy("Крыса соляных троп", 12, (6, 10, 8), 4, 7, ("quick", "heavy", "rest")),
    "heron": Enemy("Стеклянная цапля", 17, (8, 12, 10), 6, 11, ("quick", "rest", "quick", "heavy")),
    "sentinel": Enemy("Глиняный дозорный", 18, (13, 9, 11), 7, 8, ("heavy", "rest", "heavy")),
    "shade": Enemy("Приливная тень", 16, (12, 11, 8), 6, 10, ("heavy", "quick", "rest")),
    "wolf": Enemy("Штормовой волк", 21, (11, 9, 13), 7, 11, ("quick", "heavy", "rest")),
    "hulk": Enemy("Панцирник с отмели", 22, (14, 12, 9), 8, 9, ("heavy", "rest", "quick")),
    "knight": Enemy("Утопленный рыцарь", 25, (10, 13, 15), 8, 10, ("heavy", "quick", "rest")),
    "bell": Enemy("Хранитель ржавого колокола", 29, (15, 11, 13), 10, 11, ("heavy", "rest", "quick", "heavy", "rest")),
    "queen": Enemy("Королева пустых панцирей", 30, (13, 15, 11), 9, 12, ("quick", "heavy", "rest", "quick", "rest")),
    "eclipse": Enemy("Зверь из затмения", 28, (11, 13, 15), 9, 11, ("heavy", "quick", "rest", "heavy", "rest")),
}
CHECKS = {
    "reeds": ("Найти светолист в камышах", (9, 6, 8), "glowleaf"),
    "timber": ("Вытащить плавник из наносов", (6, 8, 9), "driftwood"),
    "copper": ("Различить медь под слоем соли", (11, 8, 10), "copper"),
    "crossing": ("Найти безопасную переправу", (10, 9, 12), "driftwood"),
    "seals": ("Разгадать знаки на затопленной двери", (14, 12, 9), "beacon_shard"),
    "cache": ("Выкопать тайник на осыпающемся берегу", (9, 13, 14), "copper"),
}
ROUTES = {
    "easy": (("reeds",), ("timber",), ("crab",), ("sprite",), ("rat",)),
    "normal": (("copper", "heron"), ("crossing", "sentinel"), ("shade", "heron"), ("sentinel", "shade")),
    "hard": (("seals", "wolf", "bell"), ("cache", "hulk", "queen"), ("seals", "knight", "eclipse")),
}
_REWARDS = {"easy": (12, 5, "cache"), "normal": (25, 12, "cache"), "hard": (48, 23, "rare_cache")}
_INTENTS = {
    "heavy": "Замахивается. Превысьте защиту на 3, чтобы сорвать удар.",
    "quick": "Готовит быстрый выпад. Защита или уклонение помогут пережить атаку.",
    "rest": "Отдыхает и не атакует. Можно ударить или перевести дух.",
}
_MAX_ROUNDS = 12
JOURNEY_KEY = SOLO_JOURNEY_KEY


def _token() -> str:
    return uuid4().hex[:16]


def _enter_stage(state: dict) -> None:
    name = state["route"][state["stage"]]
    growth = attack_growth(state.get("combat_level", 1))
    toughness = {"easy": 2, "normal": 3, "hard": 4}[state["difficulty"]]
    hp = ENEMIES[name].hp + growth * toughness if name in ENEMIES else None
    state.update(round=1, enemy_hp=hp, enemy_max_hp=hp, focus=False, talent_ready={})


def open_journey(player: dict, difficulty: str, *, now=None, rng=random) -> str:
    now = time.time() if now is None else now
    current = player.get(JOURNEY_KEY)
    if current:
        return current.get("last_event", "Вы вернулись к сохранённому походу.")
    if difficulty not in ROUTES:
        raise RpgError("Выберите доступную сложность.")
    if player.get("active_quest_id"):
        raise RpgError("Завершите групповой квест перед одиночным походом.")
    if player.get("expedition"):
        raise RpgError("Сначала вернитесь с карты экспедиции.")
    ensure_rest_finished(player, now)
    if player["hp"] <= 0:
        raise RpgError("Сначала восстановите здоровье через «Отдохнуть».")
    remaining = player["cooldowns"].get("journey", 0) - now
    if remaining > 0:
        raise RpgError(f"До следующего похода осталось {int(remaining + 0.999)} сек.")
    state = {
        "token": _token(), "difficulty": difficulty, "route": list(rng.choice(ROUTES[difficulty])),
        "stage": 0, "cargo": [], "combat_level": min(MAX_LEVEL, player["level"]),
    }
    _enter_stage(state)
    player[JOURNEY_KEY] = state
    return "Выберите действие, чтобы сделать ход."


def _finish(player: dict, state: dict, now: float, success: bool, note: str, *, rng=random) -> str:
    del player[JOURNEY_KEY]
    player["cooldowns"]["journey"] = now + JOURNEY_INTERVAL
    if not success:
        return note
    xp, coins, chest = _REWARDS[state["difficulty"]]
    loot = chest if any(stage in ENEMIES for stage in state["route"]) else None
    experience = combat_xp(xp, player["level"])
    reward = adventure_reward(player, experience, coins + state.get("bonus_coins", 0), loot, rng=rng)
    summary = [note, "Поход завершён.", reward]
    summary.extend(credit_loot(player, item) for item in state["cargo"])
    return "\n".join(summary)


def _next_stage(player: dict, state: dict, now: float, note: str, rng) -> str:
    state["stage"] += 1
    if state["stage"] == len(state["route"]):
        return _finish(player, state, now, True, note, rng=rng)
    _enter_stage(state)
    state["last_event"] = note
    state["token"] = _token()
    return note


def _intent(enemy: Enemy, round_number: int) -> str:
    return enemy.pattern[(round_number - 1) % len(enemy.pattern)]


def journey_actions(state: dict) -> tuple[str, ...]:
    name = state["route"][state["stage"]]
    if name in CHECKS:
        return (*APPROACHES, "retreat")
    intent = _intent(ENEMIES[name], state["round"])
    return (*APPROACHES, *(("breathe",) if intent == "rest" else ("guard", "dodge")), "retreat")


def journey_action(player: dict, action: str, expected_token: str, *, now=None, rng=random) -> str:
    now = time.time() if now is None else now
    state = player.get(JOURNEY_KEY)
    if state is None or state["token"] != expected_token:
        raise RpgError("Этот ход уже завершился. Откройте актуальный поход.")
    name = state["route"][state["stage"]]
    spells = active_talents(known_talents(player)) if name in ENEMIES else {}
    if action not in journey_actions(state) and action not in spells:
        raise RpgError("Это действие сейчас недоступно.")
    if action == "retreat":
        return _finish(player, state, now, False, "Вы вернулись без награды. Полученный урон сохранился.")

    sync_health(player)
    if name in CHECKS:
        _, targets, item = CHECKS[name]
        target = targets[list(APPROACHES).index(action)]
        score = rng.randint(1, 8) + 5 + check_bonus(approach_bonus(player, action))
        if score >= target:
            state["cargo"].append(item)
            return _next_stage(player, state, now, f"Проверка пройдена ({score}/{target}). Вы нашли материал.", rng)
        note = f"Проверка не удалась ({score}/{target}). Вы остались без находки."
        if len(state["route"]) == 1:
            return _finish(player, state, now, False, note)
        return _next_stage(player, state, now, note, rng)
    return _combat_round(player, state, ENEMIES[name], action, now, rng, spells.get(action))


def _incoming_damage(enemy: Enemy, intent: str, level: int) -> int:
    return 0 if intent == "rest" else enemy.damage + (level - 1) // 6 + (2 if intent == "heavy" else 0)


def _combat_round(player: dict, state: dict, enemy: Enemy, action: str, now: float, rng, spell=None) -> str:
    intent = _intent(enemy, state["round"])
    level = state.get("combat_level", 1)
    hero_level = player["level"]
    incoming = _incoming_damage(enemy, intent, level)
    known = known_talents(player)
    force_bonus = combat_bonus(approach_bonus(player, "force"))
    wit = approach_bonus(player, "wit")
    lines = []
    if spell is not None:
        ready = state.get("talent_ready", {}).get(action, 0) - state["round"]
        if ready > 0:
            raise RpgError(f"«{spell.name}» перезаряжается. Осталось ходов: {ready}.")
        if spell.effect == "heal" and player["hp"] == player["max_hp"]:
            raise RpgError("Герой уже здоров. Выберите другое действие.")
        state.setdefault("talent_ready", {})[action] = state["round"] + spell.cooldown
        effect = spell.strength(hero_level, known, attribute_power=talent_attribute_power(player))
        if spell.effect == "strike":
            state["enemy_hp"] = max(0, state["enemy_hp"] - effect)
            lines.append(f"{spell.name}. Урон врагу: {effect}.")
        elif spell.effect == "heal":
            recovery = min(effect, player["max_hp"] - player["hp"])
            player["hp"] += recovery
            lines.append(f"{spell.name}. Здоровье +{recovery}.")
        else:
            blocked = min(incoming, effect)
            incoming -= blocked
            lines.append(f"{spell.name}. Предотвращено урона: {blocked}.")
    elif action in APPROACHES:
        target = enemy.defense[list(APPROACHES).index(action)]
        prepared = player.pop("prepared_ability", False)
        role = player["role"]
        bonus = check_bonus(approach_bonus(player, action)) + (2 if state.pop("focus", False) else 0)
        ability_bonus = (4 if role == "scout" else 2) if prepared else 0
        score = rng.randint(1, 8) + 5 + bonus + ability_bonus
        margin = score - target
        if margin >= 0:
            damage = 3 + min(4, margin // 2) + (2 if target == min(enemy.defense) else 0)
            damage += attack_growth(level) + force_bonus + passive_bonus(known, "attack", hero_level)
            state["enemy_hp"] = max(0, state["enemy_hp"] - damage)
            lines.append(f"{APPROACHES[action]}: {score}/{target}. Урон врагу: {damage}.")
            if intent == "heavy" and margin >= 3:
                incoming = 0
                lines.append("Удар сбил замах.")
            if prepared and role == "scout":
                state["bonus_coins"] = state.get("bonus_coins", 0) + 4
        else:
            lines.append(f"{APPROACHES[action]}: {score}/{target}. Враг отразил удар.")
            if prepared and role == "guardian":
                incoming = max(0, incoming - 4)
        if prepared:
            lines.append("Сработало подготовленное умение.")
            if role == "mystic":
                healing = 6 + combat_bonus(approach_bonus(player, "ward"))
                recovery = min(healing, player["max_hp"] - player["hp"])
                player["hp"] += recovery
                if recovery:
                    lines.append(f"Здоровье +{recovery}.")
    elif action == "guard":
        cover = (6 if player["role"] == "guardian" else 5) + force_bonus + passive_bonus(known, "shielding", hero_level)
        incoming = max(0, incoming - cover)
        state["focus"] = True
        lines.append("Вы прикрылись. Следующая атака получит +2.")
    elif action == "dodge":
        score = rng.randint(1, 8) + 3 + check_bonus(wit)
        if score >= enemy.speed:
            incoming = 0
            state["focus"] = True
            lines.append(f"Уклонение: {score}/{enemy.speed}. Следующая атака получит +2.")
        else:
            lines.append(f"Уклонение не удалось ({score}/{enemy.speed}).")
    else:
        healing = 3 + combat_bonus(approach_bonus(player, "ward"))
        recovered = min(healing, player["max_hp"] - player["hp"])
        player["hp"] += recovered
        lines.append(f"Вы перевели дух. Здоровье +{recovered}.")

    if state["enemy_hp"] == 0:
        return _next_stage(player, state, now, " ".join((*lines, f"«{enemy.name}» повержен.")), rng)
    if incoming:
        armor = passive_bonus(known, "armor", hero_level)
        evasion = dodge_chance(wit) if action != "dodge" else 0
        if evasion and rng.randint(1, 100) <= evasion:
            lines.append("Смекалка помогла уклониться от удара.")
        else:
            lines.append(f"Враг нанёс {hurt(player, incoming - armor)} урона.")
    if player["hp"] == 0:
        return _finish(player, state, now, False, " ".join((*lines, "Вам пришлось отступить. Отдохните перед новым походом.")))
    if state["round"] >= _MAX_ROUNDS:
        return _finish(player, state, now, False, " ".join((*lines, "Враг скрылся. Поход завершён без награды.")))
    state["round"] += 1
    state["token"] = _token()
    state["last_event"] = " ".join(lines)
    return state["last_event"]


def journey_panel(player: dict) -> str:
    state = player[JOURNEY_KEY]
    name = state["route"][state["stage"]]
    heading = f"Этап {state['stage'] + 1}/{len(state['route'])} · сложность: {DIFFICULTIES[state['difficulty']]}"
    sync_health(player)
    bonuses = " · ".join(f"{label} +{check_bonus(approach_bonus(player, key))}" for key, label in APPROACHES.items())
    if name in CHECKS:
        title, targets, _ = CHECKS[name]
        stats = " · ".join(f"{label} **{target}**" for label, target in zip(APPROACHES.values(), targets))
        return f"{heading}\n**{title}**\nПорог проверки: {stats}. Меньше — легче.\nВаши бонусы: {bonuses}."
    enemy = ENEMIES[name]
    intent = _intent(enemy, state["round"])
    defense = " · ".join(f"{label} **{value}**" for label, value in zip(APPROACHES.values(), enemy.defense))
    weak = APPROACHES[list(APPROACHES)[enemy.defense.index(min(enemy.defense))]]
    threat = _INTENTS[intent]
    if intent != "rest":
        damage = _incoming_damage(enemy, intent, state.get("combat_level", 1))
        threat += f" Урон до защиты: **{damage}**, порог уклонения: **{enemy.speed}**."
    focus = " Следующая атака +2." if state.get("focus") else ""
    return (
        f"{heading} · раунд {state['round']}\n**{enemy.name}** · ❤️ {state['enemy_hp']}/{state.get('enemy_max_hp', enemy.hp)}\n"
        f"**Ваше здоровье:** {player['hp']}/{player['max_hp']}\n"
        f"Защита: {defense} · слабость: **{weak}**\n"
        f"Ваши бонусы: {bonuses}.{focus}\n"
        f"**Следующее действие:** {threat}"
    )
