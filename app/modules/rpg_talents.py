"""Таланты классов, уровни открытия и боевые параметры."""

from collections.abc import Iterable
from dataclasses import dataclass


MAX_LEVEL = 100


@dataclass(frozen=True)
class Talent:
    name: str
    level: int
    effect: str
    value: int
    cooldown: int = 0

    def description(self, level: int, known: Iterable[str] = (), *, attribute_power: int = 0) -> str:
        value = self.strength(level, known, attribute_power=attribute_power)
        text = {
            "strike": f"Наносит {value} урона врагу.",
            "weaken": f"Ослабляет атаку врага на {value} в этом раунде.",
            "heal": f"Восстанавливает до {value} здоровья себе или союзнику.",
            "cover": f"Прикрывает героя и отряд от {value} урона.",
            "attack": f"Пассивно: +{value} к урону обычных атак.",
            "armor": f"Пассивно: −{value} к урону по герою.",
            "healing": f"Пассивно: +{value} к лечению заклинаниями и поддержкой.",
            "shielding": f"Пассивно: +{value} к защите и умениям прикрытия.",
        }[self.effect]
        return f"{text} Перезарядка: {self.cooldown} х." if self.cooldown else text

    def strength(self, level: int, known: Iterable[str] = (), *, attribute_power: int = 0) -> int:
        if not self.cooldown:
            return self.value + (min(MAX_LEVEL, level) - 1) // 45
        growth = attack_growth(level)
        value = self.value + (2 * growth if self.effect in {"strike", "heal"} else growth) + attribute_power
        if self.effect == "heal":
            value += passive_bonus(known, "healing", level)
        elif self.effect == "cover":
            value += passive_bonus(known, "shielding", level)
        return value


TREES = {
    "guardian": {
        "rampart": Talent("Щитовая стена", 1, "cover", 8, 3),
        "endurance": Talent("Стойкость", 5, "armor", 1),
        "hammer": Talent("Громовой удар", 15, "strike", 9, 3),
        "formation": Talent("Плотный строй", 35, "shielding", 2),
        "resolve": Talent("Второе дыхание", 50, "heal", 16, 4),
        "steel": Talent("Закалённый доспех", 65, "armor", 2),
        "vanguard": Talent("Острие авангарда", 80, "attack", 3),
        "bastion": Talent("Несокрушимый бастион", 100, "cover", 14, 4),
    },
    "scout": {
        "precise": Talent("Точный выстрел", 1, "strike", 7, 3),
        "tracking": Talent("Острый взгляд", 5, "attack", 1),
        "snare": Talent("Путы", 15, "weaken", 8, 3),
        "footwork": Talent("Лёгкий шаг", 35, "armor", 1),
        "ambush": Talent("Выстрел из засады", 50, "strike", 15, 4),
        "precision": Talent("Безошибочный прицел", 65, "attack", 3),
        "evasion": Talent("Чутьё опасности", 80, "armor", 2),
        "comet": Talent("Кометная стрела", 100, "strike", 24, 5),
    },
    "mystic": {
        "mending": Talent("Исцеляющий свет", 1, "heal", 8, 3),
        "mercy": Talent("Тёплый свет", 5, "healing", 2),
        "spark": Talent("Звёздная искра", 15, "strike", 9, 3),
        "veil": Talent("Тонкая завеса", 35, "armor", 1),
        "sanctuary": Talent("Круг тишины", 50, "cover", 10, 4),
        "focus": Talent("Сосредоточение", 65, "shielding", 2),
        "radiance": Talent("Живое сияние", 80, "healing", 4),
        "dawn": Talent("Рассвет", 100, "heal", 28, 4),
    },
}
TALENTS = {key: talent for tree in TREES.values() for key, talent in tree.items()}


def known_talents(player: dict) -> tuple[str, ...]:
    return tuple(key for key, talent in TREES[player["role"]].items() if talent.level <= player["level"])


def passive_bonus(known: Iterable[str], effect: str, level: int) -> int:
    return sum(TALENTS[key].strength(level) for key in known if TALENTS[key].effect == effect)


def active_talents(known: Iterable[str]) -> dict[str, Talent]:
    return {key: TALENTS[key] for key in known if TALENTS[key].cooldown}


def attack_growth(level: int) -> int:
    return (min(MAX_LEVEL, level) - 1) // 7


def combat_xp(base: int, level: int) -> int:
    return base + (base * max(0, min(MAX_LEVEL, level) - 9)) // 14
