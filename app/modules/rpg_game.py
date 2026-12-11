"""Игровые правила архипелага без зависимости от Discord и базы данных."""

import math
import random
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from uuid import uuid4

from app.modules.rpg_talents import MAX_LEVEL, TREES


class RpgError(ValueError):
    """Действие недоступно при текущем состоянии персонажа."""


ROLES = {"guardian": "Хранитель", "scout": "Следопыт", "mystic": "Мистик"}
BASE_HEALTH = {"guardian": 32, "scout": 26, "mystic": 26}
APPROACHES = {"force": "Сила", "wit": "Смекалка", "ward": "Оберег"}
ATTRIBUTES = {**APPROACHES, "endurance": "Выносливость", "luck": "Удача"}
ATTRIBUTE_HINTS = {
    "force": "Урон обычных атак и сила защиты",
    "wit": "Уклонение и проверки смекалки",
    "ward": "Восстановление здоровья и проверки оберега",
    "endurance": "Максимальное здоровье",
    "luck": "Больше монет и шанс дополнительной добычи",
}
LOCATIONS = {"shore": "Соляной берег", "grove": "Светлая роща", "ruins": "Руины маяка"}
SLOTS = {"weapon": "Оружие", "offhand": "Щит", "armor": "Защита", "charm": "Талисман"}
EQUIPMENT_LOCATIONS = {"weapon": "Основная рука", "offhand": "Вторая рука", "armor": "Корпус", "charm": "Пояс"}
ROLE_APPROACH = {"guardian": "force", "scout": "wit", "mystic": "ward"}
ABILITIES = {
    "guardian": ("Каменная стойка", "+2 к проверке и −4 к входящему урону при неудаче"),
    "scout": ("Чутьё проводника", "+4 к проверке и +4 монеты при успехе"),
    "mystic": ("Зарница", "+2 к проверке и восстановление до 6 здоровья"),
}
COMPANIONS = {
    "otter": ("Речная выдра", "copper"),
    "tern": ("Пёстрая крачка", "driftwood"),
    "moth": ("Лунный мотылёк", "glowleaf"),
}
RARITIES = {
    "common": "Обычный", "uncommon": "Необычный", "rare": "Редкий",
    "epic": "Эпический", "legendary": "Легендарный",
}
_RARITY_PRICE = dict(zip(RARITIES, (8, 18, 32, 60, 110)))


@dataclass(frozen=True)
class Item:
    name: str
    value: int
    slot: str = ""
    approach: str = ""
    power: int = 0
    heal: int = 0
    two_handed: bool = False
    stats: tuple[tuple[str, int], ...] = ()
    rarity: str = "common"


def _gear(name, rarity, slot, *, stats=(), armor=0, two_handed=False):
    value = _RARITY_PRICE[rarity] + 4 * sum(amount for _, amount in stats) + 7 * armor
    return Item(name, value, slot=slot, power=armor, two_handed=two_handed, stats=stats, rarity=rarity)


@dataclass(frozen=True)
class AdventureRules:
    label: str
    target_offset: int
    success_xp: int
    coins: int
    failure_xp: int
    damage_range: tuple[int, int]
    cache_margin: int
    cache_key: str = "cache"


_ADVENTURE_RULES = {
    "easy": AdventureRules("Лёгкая", -3, 10, 5, 3, (2, 5), 10),
    "normal": AdventureRules("Обычная", 0, 16, 8, 5, (5, 10), 6),
    "hard": AdventureRules("Сложная", 3, 25, 13, 6, (8, 14), 3, "rare_cache"),
}
DIFFICULTIES = {key: rules.label for key, rules in _ADVENTURE_RULES.items()}


@dataclass(frozen=True)
class ChestRules:
    label: str
    item_key: str
    coins: int
    odds: tuple[int, ...]


_CHEST_RULES = {
    "normal": ChestRules("Обычный", "cache", 7, (62, 27, 10, 1, 0)),
    "rare": ChestRules("Редкий", "rare_cache", 11, (8, 40, 44, 7, 1)),
    "epic": ChestRules("Эпический", "epic_cache", 16, (0, 15, 43, 36, 6)),
}
CHEST_TYPES = {key: rules.label for key, rules in _CHEST_RULES.items()}
CHEST_ITEMS = {key: rules.item_key for key, rules in _CHEST_RULES.items()}
_CHEST_ITEM_TYPES = {key: rarity for rarity, key in CHEST_ITEMS.items()}
CHEST_BATCH_LIMIT = 10
INVENTORY_PAGE_SIZE = 10


ITEMS = {
    "salve": Item("Полевая мазь", 8, heal=10),
    "elixir": Item("Настой зарницы", 18, heal=22),
    "driftwood": Item("Обломок плавника", 3),
    "glowleaf": Item("Светолист", 4),
    "glow_essence": Item("Эссенция светолиста", 7, rarity="uncommon"),
    "copper": Item("Медный осколок", 5),
    "ward_tonic": Item("Соляной оберег", 14, rarity="uncommon"),
    "field_balm": Item("Походный бальзам", 14, rarity="uncommon"),
    "beacon_shard": Item("Осколок маяка", 16, rarity="rare"),
    "spear": Item("Копьё дозорного", 32, "weapon", "force", 3, stats=(("endurance", 2),)),
    "sling": Item("Праща ловчего", 32, "weapon", "wit", 3, stats=(("luck", 2),)),
    "coat": Item("Штормовой плащ", 28, "armor", power=2, stats=(("endurance", 3),)),
    "tide_shield": Item("Щит берегового дозора", 22, "offhand", power=2, stats=(("ward", 2), ("endurance", 2)), rarity="uncommon"),
    "lantern": Item("Фонарь зарницы", 34, "charm", "ward", 3, stats=(("luck", 3),), rarity="uncommon"),
    "tideblade": Item("Клинок прилива", 64, "weapon", "force", 5, two_handed=True, stats=(("wit", 2),), rarity="epic"),
    "cache": Item("Опечатанный ларец", 12),
    "rare_cache": Item("Редкий ларец", 18, rarity="rare"),
    "epic_cache": Item("Эпический ларец", 28, rarity="epic"),
    "buckler": _gear("Камышовый баклер", "common", "offhand", stats=(("wit", 2),), armor=1),
    "knotted_charm": _gear("Узел проводника", "common", "charm", stats=(("wit", 1), ("luck", 3))),
    "salt_mace": _gear("Булава солевара", "uncommon", "weapon", stats=(("force", 4), ("ward", 2))),
    "reed_coat": _gear("Куртка тростниковых троп", "uncommon", "armor", stats=(("wit", 3), ("luck", 2)), armor=2),
    "copper_spindle": _gear("Медное веретено", "uncommon", "charm", stats=(("ward", 3), ("endurance", 3))),
    "storm_harpoon": _gear("Гарпун штормов", "rare", "weapon", stats=(("force", 6), ("endurance", 3)), two_handed=True),
    "glass_bow": _gear("Лук стеклянной цапли", "rare", "weapon", stats=(("wit", 6), ("luck", 3)), two_handed=True),
    "beacon_robe": _gear("Мантия маячника", "rare", "armor", stats=(("ward", 4), ("endurance", 3)), armor=2),
    "reef_shield": _gear("Щит рифового стража", "rare", "offhand", stats=(("force", 3), ("endurance", 3)), armor=3),
    "echo_staff": _gear("Посох глубинного эха", "epic", "weapon", stats=(("ward", 8), ("wit", 3)), two_handed=True),
    "storm_mail": _gear("Кольчуга громового створа", "epic", "armor", stats=(("force", 4), ("endurance", 5)), armor=4),
    "lucky_compass": _gear("Компас попутного ветра", "epic", "charm", stats=(("wit", 4), ("luck", 7))),
    "sunken_aegis": _gear("Эгида затонувшего маяка", "legendary", "offhand", stats=(("force", 4), ("ward", 4), ("endurance", 5)), armor=5),
    "dawn_scepter": _gear("Скипетр первого рассвета", "legendary", "weapon", stats=(("ward", 9), ("luck", 5)), two_handed=True),
    "kelp_tonic": Item("Отвар морской травы", _RARITY_PRICE["uncommon"] + 17 // 2, heal=17, rarity="uncommon"),
    "sun_dew": Item("Флакон солнечной росы", _RARITY_PRICE["epic"] + 42 // 2, heal=42, rarity="epic"),
    "reef_pearl": Item("Рифовая жемчужина", _RARITY_PRICE["rare"], rarity="rare"),
    "storm_glass": Item("Грозовое стекло", _RARITY_PRICE["epic"], rarity="epic"),
}
SHOP_BASICS = ("salve", "elixir")
SHOP_EQUIPMENT = {
    rarity: tuple(key for key, item in ITEMS.items() if item.slot and item.rarity == rarity)
    for rarity in ("common", "uncommon")
}
SHOP = (*SHOP_BASICS, *SHOP_EQUIPMENT["common"], *SHOP_EQUIPMENT["uncommon"])
_CHEST_LOOT = {
    rarity: tuple(key for key, item in ITEMS.items() if item.rarity == rarity and key not in CHEST_ITEMS.values())
    for rarity in RARITIES
}
RECIPES = {
    "salve": {"glowleaf": 2},
    "elixir": {"glowleaf": 2, "copper": 1},
    "sling": {"driftwood": 3, "glowleaf": 1},
    "lantern": {"glowleaf": 2, "copper": 3},
    "tide_shield": {"driftwood": 2, "copper": 1},
    "tideblade": {"beacon_shard": 2, "copper": 3},
    "glow_essence": {"glowleaf": 2},
    "ward_tonic": {"glow_essence": 1, "copper": 1},
    "field_balm": {"glow_essence": 1, "driftwood": 1},
    "lucky_compass": {"storm_glass": 1, "reef_pearl": 1, "copper": 2},
    "sun_dew": {"reef_pearl": 1, "glow_essence": 2},
}
RECIPE_STUDY_COSTS = {"ward_tonic": {"copper": 1}, "field_balm": {"driftwood": 1}}
_STUDY_ACTIONS = {f"study_{recipe}": recipe for recipe in RECIPE_STUDY_COSTS}
SITE_LOOT = {
    "shore": ("driftwood", "copper"),
    "grove": ("glowleaf", "glowleaf", "driftwood"),
    "ruins": ("copper", "beacon_shard", "driftwood"),
}
ENCOUNTERS = (
    ("Сорванный бакен мечется между камнями.", {"force": 10, "wit": 8, "ward": 12}),
    ("Туман отрезал рыбакам путь к пристани.", {"force": 12, "wit": 10, "ward": 8}),
    ("Шторм грозит унести переправу.", {"force": 8, "wit": 12, "ward": 10}),
)
REST_INTERVAL = 300
REST_SECONDS_PER_HEALTH = 4
MIN_REST_SECONDS = 30
MAX_REST_SECONDS = 120
ABILITY_INTERVAL = 180
CLASS_CHANGE_INTERVAL = 3600
COMPANION_TRIP = 600
PARTY_COOLDOWN_SECONDS = 300
JOURNEY_INTERVAL = 35
SOLO_JOURNEY_KEY = "solo_journey"


def new_player(name: str, role: str) -> dict:
    """Создаёт персонажа с копией стартового набора."""
    name = unicodedata.normalize("NFC", " ".join(name.split()))
    allowed_punctuation = " -’'"
    if not 2 <= len(name) <= 24 or not any(char.isalpha() for char in name) or any(
        not (char.isalnum() or char in allowed_punctuation) for char in name
    ):
        raise RpgError("Имя должно содержать от 2 до 24 символов. Можно использовать буквы, цифры, пробел, дефис и апостроф.")
    if role not in ROLES:
        raise RpgError("Выберите один из доступных классов.")

    max_hp = BASE_HEALTH[role]
    return {
        "name": name,
        "role": role,
        "level": 1,
        "xp": 0,
        "hp": max_hp,
        "max_hp": max_hp,
        "coins": 14,
        "inventory": {"salve": 1},
        "equipment": {},
        "skill": dict.fromkeys(ATTRIBUTES, 0),
        "skill_points": 0,
        "cooldowns": {},
    }


def _xp_required(level: int) -> int:
    return 40 + (min(level, 10) - 1) * 20 + max(0, level - 10) * 8


def _add_item(player: dict, key: str, quantity: int = 1) -> None:
    bag = player["inventory"]
    bag[key] = bag.get(key, 0) + quantity


def _remove_item(player: dict, key: str, quantity: int = 1) -> None:
    bag = player["inventory"]
    if bag.get(key, 0) < quantity:
        raise RpgError(f"В сумке не хватает предмета «{ITEMS[key].name}».")
    bag[key] -= quantity
    if bag[key] == 0:
        del bag[key]


def sell_price(key: str) -> int:
    return max(1, ITEMS[key].value // 2)


def item_rarity(key: str) -> str:
    return RARITIES[ITEMS[key].rarity]


def item_group(key: str) -> str:
    return "gear" if ITEMS[key].slot else "other"


def set_loot_filter(player: dict, keys: list[str]) -> str:
    if len(keys) > len(ITEMS) or any(not isinstance(key, str) or key not in ITEMS for key in keys):
        raise RpgError("Выберите предметы из списка фильтра добычи.")
    selection = sorted(set(keys), key=lambda key: ITEMS[key].name)
    if not selection:
        player.pop("loot_filter", None)
        return "Автопродажа добычи отключена."
    player["loot_filter"] = selection
    names = ", ".join(ITEMS[key].name for key in selection)
    return f"Автопродажа новой добычи: {names}."


def _credit_loot(player: dict, key: str, quantity: int) -> int:
    """Кладёт добычу в сумку или продаёт её по обычной цене продажи."""
    if key in player.get("loot_filter", ()):
        proceeds = sell_price(key) * quantity
        player["coins"] += proceeds
        return proceeds
    _add_item(player, key, quantity)
    return 0


def credit_loot(player: dict, key: str, quantity: int = 1) -> str:
    proceeds = _credit_loot(player, key, quantity)
    name = ITEMS[key].name
    count = f" ×{quantity}" if quantity != 1 else ""
    rarity = f" · {item_rarity(key)}" if ITEMS[key].rarity != "common" else ""
    if proceeds:
        return f"Автопродажа: {name}{count}{rarity}. Монеты +{proceeds}."
    return f"В сумку добавлено: {name}{count}{rarity}."


def award(player: dict, xp: int, coins: int, loot: str | None = None) -> str:
    """Начисляет награду и применяет все полученные уровни."""
    old_level = player["level"]
    player["xp"] += xp
    player["coins"] += coins
    result = f"Опыт +{xp}, монеты +{coins}." if old_level < MAX_LEVEL else f"Монеты +{coins}."
    if loot is not None:
        result += " " + credit_loot(player, loot)

    while player["level"] < MAX_LEVEL and player["xp"] >= _xp_required(player["level"]):
        player["xp"] -= _xp_required(player["level"])
        player["level"] += 1
        player["skill_points"] += 1
        health_gain = 3 if player["level"] <= 10 else 1
        player["max_hp"] += health_gain
        player["hp"] += health_gain
    if player["level"] > old_level:
        result += f" Уровень {player['level']}! Очки характеристик: {player['skill_points']}."
        unlocked = [talent.name for talent in TREES[player["role"]].values() if old_level < talent.level <= player["level"]]
        if unlocked:
            result += " Новые таланты: «" + "», «".join(unlocked) + "»."
    if player["level"] >= MAX_LEVEL:
        player["xp"] = 0
    return result


def item_attributes(item: Item) -> dict[str, int]:
    bonuses = dict(item.stats)
    if item.approach:
        bonuses[item.approach] = bonuses.get(item.approach, 0) + item.power
    return bonuses


def attribute_parts(player: dict, key: str) -> tuple[int, int, int]:
    trained = player["skill"].get(key, 0)
    class_bonus = 3 if ROLE_APPROACH[player["role"]] == key else 0
    gear = sum(item_attributes(ITEMS[item]).get(key, 0) for item in player["equipment"].values())
    return trained, class_bonus, gear


def approach_bonus(player: dict, approach: str) -> int:
    return sum(attribute_parts(player, approach))


def check_bonus(value: int, base: int = 5) -> int:
    # Точность растёт медленнее прямых бонусов, чтобы слабости монстров оставались важны.
    return min(base, value) + min(4, max(0, value - base) // 6)


def combat_bonus(value: int) -> int:
    return min(value, 20) // 4 + max(0, value - 20) // 8


def talent_attribute_power(player: dict) -> int:
    return combat_bonus(approach_bonus(player, ROLE_APPROACH[player["role"]]))


def dodge_chance(wit: int) -> int:
    agility = max(0, wit - 3)
    return 40 * agility // (agility + 20)


def luck_bonuses(luck: int) -> tuple[int, int]:
    return min(luck, 20) + max(0, luck - 20) // 3, 50 * luck // (luck + 20)


def adventure_reward(player: dict, xp: int, coins: int, loot: str | None = None, *, rng=random) -> str:
    percent, find = luck_bonuses(approach_bonus(player, "luck"))
    bonus = max(1, coins * percent // 100) if percent and coins else 0
    result = award(player, xp, coins + bonus, loot)
    if bonus:
        result += f" Удача: +{bonus} монет."
    if find and rng.randint(1, 100) <= find:
        item = rng.choice(("driftwood", "glowleaf", "copper"))
        result += f" Удачная находка. {credit_loot(player, item)}"
    return result


def health_bonus(player: dict) -> int:
    endurance = approach_bonus(player, "endurance")
    return endurance + min(20, endurance)


def sync_health(player: dict) -> None:
    """Добавляет бонус выносливости в сохранённое здоровье без повторного начисления."""
    bonus = health_bonus(player)
    change = bonus - player.get("attribute_health", 0)
    if not change:
        return
    previous_max = player["max_hp"]
    player["max_hp"] += change
    # Смена вещей сохраняет долю здоровья и не позволяет лечиться переодеванием.
    if player["hp"]:
        player["hp"] = max(1, player["hp"] * player["max_hp"] // previous_max)
    player["attribute_health"] = bonus


def armor_bonus(player: dict) -> int:
    """Суммирует защиту плаща и щита для приключений и квестов."""
    equipment = player["equipment"]
    return sum(ITEMS[equipment[slot]].power for slot in ("armor", "offhand") if slot in equipment)


def hurt(player: dict, amount: int) -> int:
    """Снижает здоровье с учётом защиты. Возвращает полученный урон."""
    damage = min(player["hp"], max(0, amount - armor_bonus(player)))
    player["hp"] -= damage
    return damage


def _ready(player: dict, key: str, now: float) -> None:
    remaining = player["cooldowns"].get(key, 0) - now
    if remaining > 0:
        raise RpgError(f"Повторить действие можно через {math.ceil(remaining)} сек.")


def _health_check(player: dict) -> None:
    if player["hp"] <= 0:
        raise RpgError("Здоровье на нуле. Отдохните или восстановите здоровье припасами.")


def ensure_no_solo_journey(player: dict) -> None:
    if player.get(SOLO_JOURNEY_KEY):
        raise RpgError("Сначала завершите одиночный поход или отступите через `/rpg world` → «В поход».")


def _adventure(player: dict, approach: str, rules: AdventureRules, now: float, rng) -> str:
    ensure_rest_finished(player, now)
    _health_check(player)
    _ready(player, "journey", now)
    story, targets = rng.choice(ENCOUNTERS)
    target = targets[approach] + min(6, (player["level"] - 1) // 2) + rules.target_offset
    ability = player.pop("prepared_ability", False)
    role = player["role"]
    ability_bonus = (4 if role == "scout" else 2) if ability else 0
    score = rng.randint(1, 16) + approach_bonus(player, approach) + ability_bonus
    player["cooldowns"]["journey"] = now + JOURNEY_INTERVAL
    if score >= target:
        loot = (
            rules.cache_key
            if score - target >= rules.cache_margin
            else rng.choice(("driftwood", "glowleaf", "copper"))
        )
        coins = rules.coins + (4 if ability and role == "scout" else 0)
        outcome = f"Вы справились с помощью подхода «{APPROACHES[approach]}» ({score}/{target})."
        result = adventure_reward(player, rules.success_xp, coins, loot, rng=rng)
    else:
        shield = 4 if ability and role == "guardian" else 0
        damage = hurt(player, rng.randint(*rules.damage_range) - shield)
        outcome = f"Попытка сорвалась ({score}/{target}). Потеряно здоровья: {damage}."
        result = award(player, rules.failure_xp, 0)
    if ability:
        outcome += f" Сработало умение «{ABILITIES[role][0]}»."
    if ability and role == "mystic":
        healing = min(6, player["max_hp"] - player["hp"])
        player["hp"] += healing
        if healing:
            result += f" Восстановлено здоровья: {healing}."
    return f"**Сложность: {rules.label}**\n{story}\n{outcome}\n{result}"


def _ability(player: dict, now: float) -> str:
    _health_check(player)
    if player.get("prepared_ability"):
        raise RpgError("Умение уже подготовлено. Оно сработает в следующем одиночном приключении.")
    _ready(player, "ability", now)
    player["prepared_ability"] = True
    player["cooldowns"]["ability"] = now + ABILITY_INTERVAL
    name, effect = ABILITIES[player["role"]]
    return f"Подготовлено умение «{name}». В следующем одиночном приключении вы получите {effect}."


def _change_class(player: dict, role: str, now: float) -> str:
    previous_role = player["role"]
    if role == previous_role:
        raise RpgError("У вас уже выбран этот класс.")
    if player.get("active_quest_id"):
        raise RpgError("Сменить класс можно после завершения квеста с боссом.")
    _ready(player, "class_change", now)

    previous_max = player["max_hp"]
    new_max = previous_max - BASE_HEALTH[previous_role] + BASE_HEALTH[role]
    # Сохраняем здоровье пропорционально с округлением вниз, чтобы смена не лечила раны.
    player["hp"] = max(1, player["hp"] * new_max // previous_max) if player["hp"] else 0
    player["max_hp"] = new_max
    player["role"] = role
    player["cooldowns"]["class_change"] = now + CLASS_CHANGE_INTERVAL
    player.pop("prepared_ability", None)
    return f"Ваш новый класс — **{ROLES[role]}**. Здоровье: {player['hp']}/{new_max}."


def _companion_adopt(player: dict, choice: str) -> str:
    if player.get("companion"):
        raise RpgError("У персонажа уже есть спутник.")
    player["companion"] = {"kind": choice, "returns_at": None}
    return f"Ваш спутник — {COMPANIONS[choice][0]}. Теперь его можно отправлять за припасами."


def _companion(player: dict) -> dict:
    companion = player.get("companion")
    if companion is None:
        raise RpgError("Сначала выберите спутника.")
    return companion


def companion_status(player: dict, *, now: float | None = None) -> str:
    if player.get("companion") is None:
        return "У персонажа пока нет спутника."
    now = time.time() if now is None else now
    companion = player["companion"]
    name, loot = COMPANIONS[companion["kind"]]
    returns_at = companion["returns_at"]
    description = f"Спутник — {name}. Добывает припасы «{ITEMS[loot].name}»."
    if returns_at is None:
        return f"{description} Готов отправиться за припасами."
    remaining = math.ceil(returns_at - now)
    if remaining <= 0:
        return f"{description} Уже вернулся. Заберите припасы."
    minutes, seconds = divmod(remaining, 60)
    return f"{description} Вернётся через {minutes} мин. {seconds} сек."


def _companion_send(player: dict, now: float) -> str:
    companion = _companion(player)
    if player.get("active_quest_id"):
        raise RpgError("Спутника можно отправить за припасами после завершения квеста с боссом.")
    returns_at = companion["returns_at"]
    if returns_at is not None:
        if returns_at <= now:
            raise RpgError("Спутник вернулся. Заберите припасы перед новой вылазкой.")
        raise RpgError("Спутник уже отправился за припасами.")
    companion["returns_at"] = now + COMPANION_TRIP
    return f"Спутник отправился за припасами и вернётся через {COMPANION_TRIP // 60} мин."


def _companion_collect(player: dict, now: float) -> str:
    companion = _companion(player)
    returns_at = companion["returns_at"]
    if returns_at is None:
        raise RpgError("Спутник ещё не отправлялся за припасами.")
    if returns_at > now:
        raise RpgError(companion_status(player, now=now))
    companion["returns_at"] = None
    _, loot = COMPANIONS[companion["kind"]]
    return f"Спутник принёс припасы. {credit_loot(player, loot, 2)}"


def _explore(player: dict, location: str, now: float, rng) -> str:
    ensure_rest_finished(player, now)
    _health_check(player)
    _ready(player, "journey", now)
    player["cooldowns"]["journey"] = now + JOURNEY_INTERVAL
    if location == "ruins" and rng.randint(1, 10) <= 3:
        damage = hurt(player, rng.randint(4, 8))
        return f"{LOCATIONS[location]}: под ногами осыпались ступени. Потеряно здоровья: {damage}.\n{award(player, 7, 0)}"
    loot = rng.choice(SITE_LOOT[location])
    return f"Вы обследовали место «{LOCATIONS[location]}».\n{adventure_reward(player, 8, 3, loot, rng=rng)}"


def _rest_recovery(rest: dict, now: float) -> int:
    if now >= rest["ends_at"]:
        return rest["recovery"]
    elapsed = max(0, now - rest["started_at"])
    duration = rest["ends_at"] - rest["started_at"]
    return math.floor(rest["recovery"] * elapsed / duration)


def _finish_rest(player: dict, now: float) -> str:
    rest = player.pop("rest")
    finished_at = min(now, rest["ends_at"])
    recovery = min(player["max_hp"] - player["hp"], _rest_recovery(rest, finished_at))
    player["hp"] += recovery
    cooldowns = player["cooldowns"]
    cooldowns["rest"] = max(cooldowns.get("rest", 0), finished_at + REST_INTERVAL)
    outcome = "Привал завершён" if now >= rest["ends_at"] else "Привал прерван"
    return f"{outcome}. Восстановлено здоровья: {recovery}. Сейчас {player['hp']}/{player['max_hp']}."


def settle_rest(player: dict, now: float) -> bool:
    """Завершает привал по сроку и начисляет восстановление один раз."""
    rest = player.get("rest")
    if rest is None or now < rest["ends_at"]:
        return False
    _finish_rest(player, now)
    return True


def ensure_rest_finished(player: dict, now: float) -> None:
    """Разрешает поход при истёкшем привале и блокирует его во время отдыха."""
    sync_health(player)
    settle_rest(player, now)
    if player.get("rest") is not None:
        raise RpgError("Вы ещё отдыхаете. Дождитесь окончания или прервите привал через `/rpg world` → «Отдохнуть».")


def _rest_progress(player: dict, rest: dict, now: float) -> str:
    accrued = min(player["max_hp"] - player["hp"], _rest_recovery(rest, now))
    return (
        f"Привал до <t:{math.ceil(rest['ends_at'])}:R>. "
        f"При прерывании сейчас восстановится {accrued} здоровья, "
        f"к концу привала — до {rest['recovery']}."
    )


def rest_action(
    player: dict, action: str = "open", *, now: float | None = None, expected_id: str | None = None,
) -> str:
    """Открывает, обновляет или прерывает сохранённый привал."""
    now = time.time() if now is None else now
    if action not in {"open", "refresh", "interrupt"}:
        raise RpgError("Такое действие привала недоступно.")
    if action == "open":
        ensure_no_solo_journey(player)
    rest = player.get("rest")
    if action != "open" and (
        (expected_id is not None and (rest is None or rest["id"] != expected_id))
        or (action == "interrupt" and expected_id is None)
    ):
        raise RpgError("Эта панель привала устарела. Откройте её через `/rpg world` → «Отдохнуть».")
    sync_health(player)
    if rest is not None:
        if action == "interrupt" or now >= rest["ends_at"]:
            return _finish_rest(player, now)
        return _rest_progress(player, rest, now)
    if action == "refresh":
        return f"Привал не начат. Здоровье: {player['hp']}/{player['max_hp']}."
    if player.get("active_quest_id"):
        raise RpgError("Начать привал можно после завершения квеста с боссом.")
    missing = player["max_hp"] - player["hp"]
    if missing <= 0:
        return "Здоровье уже полное."
    # Поверженный персонаж может начать восстановление даже во время обычной паузы.
    if player["hp"] > 0:
        _ready(player, "rest", now)
    duration = min(MAX_REST_SECONDS, max(MIN_REST_SECONDS, missing * REST_SECONDS_PER_HEALTH))
    rest = {"id": uuid4().hex[:16], "started_at": now, "ends_at": now + duration, "recovery": missing}
    player["rest"] = rest
    return f"Привал начат. {_rest_progress(player, rest, now)}"


def chest_odds(rarity: str) -> str:
    return " · ".join(f"{RARITIES[tier]} {chance}%" for tier, chance in zip(RARITIES, _CHEST_RULES[rarity].odds) if chance)


def _roll_chest(rules: ChestRules, rng) -> str:
    roll = rng.randint(1, 100)
    for rarity, chance in zip(RARITIES, rules.odds):
        if roll <= chance:
            return rng.choice(_CHEST_LOOT[rarity])
        roll -= chance
    raise ValueError("Вероятности ларца должны составлять 100%.")


def _open_chest(player: dict, rarity: str, quantity: int, rng) -> str:
    rules = _CHEST_RULES.get(rarity)
    if rules is None:
        raise RpgError("Выберите обычный, редкий или эпический ларец.")
    if type(quantity) is not int or not 1 <= quantity <= CHEST_BATCH_LIMIT:
        raise RpgError(f"За раз можно открыть от 1 до {CHEST_BATCH_LIMIT} ларцов.")
    available = player["inventory"].get(rules.item_key, 0)
    if quantity > available:
        raise RpgError(f"В сумке ларцов «{ITEMS[rules.item_key].name}»: {available}. Нужно: {quantity}.")

    # Сначала готовим всю добычу. При ошибке партия ларцов остаётся в сумке.
    loot = Counter(_roll_chest(rules, rng) for _ in range(quantity))
    _remove_item(player, rules.item_key, quantity)
    if rarity == "normal" and quantity == 1:
        return "Печать на ларце снята. " + award(player, 0, rules.coins, next(iter(loot)))

    coins = rules.coins * quantity
    award(player, 0, coins)
    kept = []
    sold = []
    proceeds = 0
    for key, count in loot.items():
        description = f"{ITEMS[key].name} ×{count} · {item_rarity(key)}"
        payout = _credit_loot(player, key, count)
        if payout:
            sold.append(description)
            proceeds += payout
        else:
            kept.append(description)
    lines = [f"Открыто ларцов: {quantity}. Редкость: {rules.label.lower()}.", f"Монеты из ларцов: +{coins}."]
    if kept:
        lines.append(f"В сумку добавлено: {', '.join(kept)}.")
    if sold:
        lines.append(f"Автопродажа: {', '.join(sold)}. Монеты +{proceeds}.")
    return "\n".join(lines)


def _equip(player: dict, key: str) -> str:
    item = ITEMS[key]
    _remove_item(player, key)
    equipment = player["equipment"]
    returned = []
    for slot in equipment_replaced_slots(equipment, item):
        previous = equipment.pop(slot, None)
        if previous is not None:
            _add_item(player, previous)
            returned.append(ITEMS[previous].name)
    equipment[item.slot] = key
    sync_health(player)
    message = f"Экипирован предмет «{item.name}»."
    if returned:
        message += f" Возвращено в сумку: {', '.join(returned)}."
    return message


def equipment_replaced_slots(equipment: dict[str, str], item: Item) -> tuple[str, ...]:
    if item.two_handed:
        return item.slot, "offhand"
    if item.slot == "offhand" and _has_two_handed_weapon(equipment):
        return item.slot, "weapon"
    return (item.slot,)


def _has_two_handed_weapon(equipment: dict[str, str]) -> bool:
    weapon = equipment.get("weapon")
    return weapon is not None and ITEMS[weapon].two_handed


def _unequip(player: dict, slot: str) -> str:
    key = player["equipment"].pop(slot, None)
    if key is None:
        raise RpgError("В этой ячейке нет экипировки.")
    _add_item(player, key)
    sync_health(player)
    return f"Предмет «{ITEMS[key].name}» возвращён в сумку."


def _use(player: dict, key: str) -> str:
    gain = min(ITEMS[key].heal, player["max_hp"] - player["hp"])
    if gain <= 0:
        raise RpgError("Здоровье уже полное.")
    _remove_item(player, key)
    player["hp"] += gain
    return f"Предмет «{ITEMS[key].name}» восстановил {gain} здоровья."


def _spend_ingredients(player: dict, ingredients: dict[str, int]) -> None:
    # Сначала проверяем весь состав, чтобы ошибка не списала часть материалов.
    missing = [
        f"{ITEMS[part].name} ×{count - player['inventory'].get(part, 0)}"
        for part, count in ingredients.items()
        if player["inventory"].get(part, 0) < count
    ]
    if missing:
        raise RpgError(f"Для ремесла не хватает: {', '.join(missing)}.")
    for part, count in ingredients.items():
        _remove_item(player, part, count)


def _craft(player: dict, key: str) -> str:
    known = player.get("known_recipes", [])
    if key in _STUDY_ACTIONS:
        recipe = _STUDY_ACTIONS[key]
        if recipe in known:
            raise RpgError(f"Рецепт «{ITEMS[recipe].name}» уже открыт.")
        _spend_ingredients(player, RECIPE_STUDY_COSTS[recipe])
        player["known_recipes"] = [*known, recipe]
        return f"Открыт рецепт «{ITEMS[recipe].name}». Теперь его можно выбрать в меню «Рецепты»."

    if key in RECIPE_STUDY_COSTS and key not in known:
        raise RpgError(f"Сначала выберите «Открыть рецепт: {ITEMS[key].name}» в меню «Рецепты».")
    _spend_ingredients(player, RECIPES[key])
    _add_item(player, key)
    return f"Изготовлен предмет «{ITEMS[key].name}»."


def _buy(player: dict, key: str) -> str:
    item = ITEMS[key]
    if player["coins"] < item.value:
        raise RpgError(f"Для покупки нужно {item.value} монет, у вас {player['coins']}.")
    player["coins"] -= item.value
    _add_item(player, key)
    return f"Куплен предмет «{item.name}» за {item.value} монет."


def _sell(player: dict, key: str) -> str:
    item = ITEMS[key]
    _remove_item(player, key)
    proceeds = sell_price(key)
    player["coins"] += proceeds
    return f"Предмет «{item.name}» продан. Монеты +{proceeds}."


def train_attribute(player: dict, key: str, quantity: int = 1) -> str:
    ensure_no_solo_journey(player)
    if player.get("active_quest_id"):
        raise RpgError("Распределить характеристики можно после завершения квеста.")
    if key not in ATTRIBUTES or type(quantity) is not int or quantity < 1:
        raise RpgError("Выберите характеристику и положительное число очков.")
    if player["skill_points"] < quantity:
        raise RpgError(f"Свободных очков характеристик: {player['skill_points']}.")
    player["skill_points"] -= quantity
    player["skill"][key] = player["skill"].get(key, 0) + quantity
    sync_health(player)
    return f"{ATTRIBUTES[key]} +{quantity}. Текущее значение: {approach_bonus(player, key)}."


def _ingredient_text(ingredients: dict[str, int]) -> str:
    return ", ".join(f"{ITEMS[part].name} ×{count}" for part, count in ingredients.items())


def choices(action: str) -> dict[str, str]:
    """Даёт справочник вариантов для параметра команды."""
    if action == "adventure":
        return APPROACHES.copy()
    if action == "train":
        return ATTRIBUTES.copy()
    if action == "class":
        return ROLES.copy()
    if action == "explore":
        return LOCATIONS.copy()
    if action == "unequip":
        return SLOTS.copy()
    if action == "companion_adopt":
        return {key: f"{name} · {ITEMS[item].name}" for key, (name, item) in COMPANIONS.items()}
    if action == "craft":
        return {
            **{key: f"{ITEMS[key].name} ({_ingredient_text(recipe)})" for key, recipe in RECIPES.items()},
            **{
                key: f"Открыть рецепт: {ITEMS[recipe].name} ({_ingredient_text(RECIPE_STUDY_COSTS[recipe])})"
                for key, recipe in _STUDY_ACTIONS.items()
            },
        }
    if action == "buy":
        return {key: f"{ITEMS[key].name} ({ITEMS[key].value} монет)" for key in SHOP}
    if action == "sell":
        return {key: f"{item.name} · {item_rarity(key)} · +{sell_price(key)} мон." for key, item in ITEMS.items()}
    if action == "equip":
        return {
            key: f"{item.name} (двуручное)" if item.two_handed else item.name
            for key, item in ITEMS.items() if item.slot
        }
    if action == "use":
        return {key: f"{item.name} (+{item.heal} здоровья)" for key, item in ITEMS.items() if item.heal}
    return {}


def action_choices(player: dict | None, action: str) -> dict[str, str]:
    options = choices(action)
    if action == "craft":
        known = player.get("known_recipes", []) if player is not None else []
        return {
            key: label for key, label in options.items()
            if (key not in RECIPE_STUDY_COSTS or key in known)
            and _STUDY_ACTIONS.get(key) not in known
        }
    if player is None:
        return options
    if action in ("equip", "use", "sell"):
        return {key: text for key, text in options.items() if player["inventory"].get(key, 0) > 0}
    if action == "unequip":
        return {key: text for key, text in options.items() if key in player["equipment"]}
    return options


def recipes(player: dict | None = None) -> str:
    """Показывает известные рецепты и стоимость открытия остальных."""
    options = action_choices(player, "craft")
    lines = ["**Доступные рецепты**"]
    lines.extend(f"• {label}" for key, label in options.items() if key not in _STUDY_ACTIONS)
    locked = [
        f"• {label}. Для изготовления: {_ingredient_text(RECIPES[_STUDY_ACTIONS[key]])}."
        for key, label in options.items() if key in _STUDY_ACTIONS
    ]
    if locked:
        lines.extend(("", "**Рецепты для изучения**", *locked))
    lines.extend(("", "Соляной оберег и походный бальзам применяются на панели группового квеста."))
    return "\n".join(lines)


ITEM_ACTIONS = {
    "equip": _equip,
    "unequip": _unequip,
    "use": _use,
    "craft": _craft,
    "buy": _buy,
    "sell": _sell,
}


def act(
    player: dict,
    action: str,
    choice: str | None = None,
    *,
    difficulty: str = "normal",
    quantity: int = 1,
    now: float | None = None,
    rng=random,
) -> str:
    """Проверяет параметры и применяет одно игровое действие."""
    if action in {"adventure", "explore", "class", "equip", "unequip", "use"}:
        ensure_no_solo_journey(player)
    if action in {"equip", "unequip"} and player.get("active_quest_id"):
        raise RpgError("Экипировку можно поменять после завершения квеста.")
    if action == "use" and choice in RECIPE_STUDY_COSTS:
        raise RpgError("Этот припас применяется на панели боя в групповом квесте.")
    options = choices(action)
    if options and choice not in options:
        raise RpgError("Выберите один из доступных вариантов команды.")
    if now is None:
        now = time.time()
    sync_health(player)
    if action == "adventure":
        rules = _ADVENTURE_RULES.get(difficulty)
        if rules is None:
            raise RpgError("Выберите один из доступных уровней сложности.")
        return _adventure(player, choice, rules, now, rng)
    if action == "class":
        ensure_rest_finished(player, now)
        return _change_class(player, choice, now)
    if action == "explore":
        return _explore(player, choice, now, rng)
    if action == "ability":
        settle_rest(player, now)
        return _ability(player, now)
    if action == "rest":
        return rest_action(player, now=now)
    if action == "chest":
        return _open_chest(player, "normal" if choice is None else choice, quantity, rng)
    if action == "companion_adopt":
        return _companion_adopt(player, choice)
    if action == "companion_send":
        return _companion_send(player, now)
    if action == "companion_collect":
        return _companion_collect(player, now)
    if action == "companion_status":
        return companion_status(player, now=now)
    if action == "train":
        return train_attribute(player, choice, quantity)
    if action in ITEM_ACTIONS:
        if action == "use":
            ensure_rest_finished(player, now)
        return ITEM_ACTIONS[action](player, choice)
    raise RpgError("Такое игровое действие недоступно.")


def health_status(player: dict, now: float) -> tuple[int, bool]:
    """Показывает здоровье с учётом уже завершившегося привала."""
    sync_health(player)
    rest = player.get("rest")
    rest_finished = rest is not None and now >= rest["ends_at"]
    hp = min(player["max_hp"], player["hp"] + rest["recovery"]) if rest_finished else player["hp"]
    return hp, rest_finished


def profile(player: dict, *, now: float | None = None) -> str:
    now = time.time() if now is None else now
    hp, rest_finished = health_status(player, now)
    rest = player.get("rest")
    main = ROLE_APPROACH[player["role"]]
    values = {key: approach_bonus(player, key) for key in ATTRIBUTES}
    coins, loot = luck_bonuses(values["luck"])
    effects = {
        "force": f"+{combat_bonus(values['force'])} к урону и прикрытию",
        "wit": f"{dodge_chance(values['wit'])}% шанс уклониться от удара",
        "ward": f"+{combat_bonus(values['ward'])} к поддержке и восстановлению в бою",
        "endurance": f"+{health_bonus(player)} к максимуму здоровья",
        "luck": f"+{coins}% к монетам, {loot}% шанс дополнительной добычи",
    }
    stats = []
    for key, label in ATTRIBUTES.items():
        trained, innate, gear = attribute_parts(player, key)
        parts = [f"развитие {trained}"]
        if innate:
            parts.append(f"класс +{innate}")
        if gear:
            parts.append(f"вещи +{gear}")
        stats.append(f"**{label} {values[key]}** ({', '.join(parts)}) · {effects[key]}")
    stat_lines = "\n".join(stats)
    progression = f"Опыт {player['xp']}/{_xp_required(player['level'])}" if player["level"] < MAX_LEVEL else "Максимальный уровень"
    result = (
        f"**{player['name']}** — {ROLES[player['role']]}\n"
        f"Уровень {player['level']} · {progression}\n"
        f"Здоровье {hp}/{player['max_hp']} · Монеты {player['coins']}\n"
        f"\n{stat_lines}\n\n"
        f"Основная характеристика — **{ATTRIBUTES[main]}** · +{talent_attribute_power(player)} к силе активных талантов.\n"
        f"Свободные очки характеристик: **{player['skill_points']}**."
    )
    if rest is None:
        return result
    if rest_finished:
        return f"{result}\nПривал завершён."
    return f"{result}\n{_rest_progress(player, rest, now)}"


def equipment_location(item: Item) -> str:
    return "Обе руки" if item.two_handed else EQUIPMENT_LOCATIONS[item.slot]


def equipment_bonus_text(item: Item) -> str:
    bonuses = [f"{ATTRIBUTES[key]} +{value}" for key, value in item_attributes(item).items()]
    if item.slot in {"armor", "offhand"}:
        bonuses.insert(0, f"Защита +{item.power}")
    return ", ".join(bonuses)


def equipment_lines(player: dict, *, by_location: bool = False) -> list[str]:
    equipment = player["equipment"]
    equipped = []
    labels = EQUIPMENT_LOCATIONS if by_location else SLOTS
    for slot, label in labels.items():
        if slot == "offhand" and _has_two_handed_weapon(equipment):
            name = "занято двуручным оружием"
        else:
            key = equipment.get(slot)
            name = ITEMS[key].name if key is not None else "пусто"
            if key is not None:
                name += f" ({equipment_bonus_text(ITEMS[key])})"
        equipped.append(f"• {label} — {name}")
    return equipped


def inventory_page_count(player: dict) -> int:
    return max(1, math.ceil(len(player["inventory"]) / INVENTORY_PAGE_SIZE))


def inventory(player: dict, page: int = 0) -> str:
    count = inventory_page_count(player)
    page = max(0, min(page, count - 1))
    entries = sorted(player["inventory"].items(), key=lambda pair: ITEMS[pair[0]].name)
    start = INVENTORY_PAGE_SIZE * page
    bag = []
    for key, quantity in entries[start:start + INVENTORY_PAGE_SIZE]:
        item = ITEMS[key]
        location = f" · {equipment_location(item)} · {equipment_bonus_text(item)}" if item.slot else ""
        bag.append(f"• {item.name} ×{quantity} · {item_rarity(key)}{location}")
        if key in _CHEST_ITEM_TYPES:
            bag.append(f"  {chest_odds(_CHEST_ITEM_TYPES[key])}")
    heading = f"**Сумка** · {page + 1}/{count}" if count > 1 else "**Сумка**"
    return "\n".join([heading, *(bag or ["В сумке пусто."]), "", "**Экипировка**", *equipment_lines(player)])
