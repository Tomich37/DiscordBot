"""Правила пошаговой экспедиции и сохранение состояния карты."""

import math
import time
from uuid import uuid4

from app.modules.rpg_game import ITEMS, RpgError, award


TITLE = "Низина тихих огней"
STEP_LIMIT = 12
RETURN_COOLDOWN = 180
MAP = (
    ".c#..",
    "#.ggd",
    ".dS.#",
    ".#..c",
    "g..d#",
)
START = 12
RESOURCES = {"g": "glowleaf", "d": "driftwood", "c": "copper"}
DIRECTIONS = {"up": (-1, 0), "down": (1, 0), "left": (0, -1), "right": (0, 1)}
WIDTH = len(MAP[0])


def _tile(position: int) -> str:
    row, col = divmod(position, WIDTH)
    return MAP[row][col]


def _neighbor(position: int, direction: str) -> int | None:
    row, col = divmod(position, WIDTH)
    delta_row, delta_col = DIRECTIONS[direction]
    row, col = row + delta_row, col + delta_col
    if 0 <= row < len(MAP) and 0 <= col < WIDTH:
        return row * WIDTH + col
    return None


def _reveal(expedition: dict) -> None:
    position = expedition["position"]
    neighbors = (_neighbor(position, direction) for direction in DIRECTIONS)
    expedition["visible"] = sorted({*expedition["visible"], position, *(p for p in neighbors if p is not None)})


def _resource_here(expedition: dict) -> str | None:
    position = expedition["position"]
    if position in expedition["gathered"]:
        return None
    return RESOURCES.get(_tile(position))


def _available_moves(expedition: dict) -> list[str]:
    if expedition["steps"] >= STEP_LIMIT:
        return []
    return [
        direction
        for direction in DIRECTIONS
        if (target := _neighbor(expedition["position"], direction)) is not None and _tile(target) != "#"
    ]


def _cargo_text(cargo: dict) -> str:
    return ", ".join(f"{ITEMS[key].name} ×{count}" for key, count in sorted(cargo.items()))


def _position_name(position: int) -> str:
    row, col = divmod(position, WIDTH)
    return f"{chr(ord('A') + col)}{row + 1}"


def _open(player: dict, now: float) -> str:
    if player.get("expedition"):
        return "Вы продолжили сохранённую экспедицию."
    remaining = player.get("expedition_ready_at", 0) - now
    if remaining > 0:
        raise RpgError(f"До следующей экспедиции осталось {math.ceil(remaining)} сек.")
    if player["hp"] <= 0:
        raise RpgError("Перед экспедицией восстановите здоровье через `/rpg rest`.")
    expedition = {
        "token": uuid4().hex[:16],
        "position": START,
        "steps": 0,
        "visible": [],
        "gathered": [],
        "cargo": {},
    }
    _reveal(expedition)
    player["expedition"] = expedition
    return "Экспедиция началась. Осмотрите окрестности или выберите направление."


def expedition_action(
    player: dict, action: str, *, expected_token: str | None = None, now: float | None = None,
) -> str:
    """Применяет одно действие к персонажу внутри транзакции хранилища."""
    now = time.time() if now is None else now
    if action == "open":
        return _open(player, now)

    expedition = player.get("expedition")
    if expedition is None or expected_token != expedition["token"]:
        raise RpgError("Карта устарела. Откройте актуальную экспедицию через `/rpg expedition`.")

    position = expedition["position"]
    resource = _resource_here(expedition)
    if action == "inspect":
        if resource:
            return f"Клетка {_position_name(position)}. Здесь есть добыча: {ITEMS[resource].name}."
        if position in expedition["gathered"]:
            return f"Клетка {_position_name(position)}. Вы уже собрали здесь всё полезное."
        return f"Клетка {_position_name(position)}. Здесь нечего собирать. Поищите добычу на клетке «*»."

    if action == "return":
        cargo = expedition["cargo"]
        player["expedition_ready_at"] = now + RETURN_COOLDOWN
        del player["expedition"]
        if not cargo:
            return "Экспедиция завершена. Вы вернулись без добычи."
        bag = player["inventory"]
        for key, count in cargo.items():
            bag[key] = bag.get(key, 0) + count
        reward = award(player, sum(cargo.values()) * 2, 0)
        return f"Экспедиция завершена. В сумку добавлено: {_cargo_text(cargo)}.\n{reward}"

    if action in DIRECTIONS:
        if action not in _available_moves(expedition):
            raise RpgError("Сюда нельзя пройти. Если шаги закончились, соберите находку на этой клетке и вернитесь.")
        destination = _neighbor(position, action)
        expedition["position"] = destination
        expedition["steps"] += 1
        _reveal(expedition)
        result = f"Вы перешли на клетку {_position_name(destination)}."
    elif action == "gather":
        if not resource:
            raise RpgError("На этой клетке нечего собрать.")
        cargo = expedition["cargo"]
        cargo[resource] = cargo.get(resource, 0) + 1
        expedition["gathered"].append(position)
        result = f"Найдено: {ITEMS[resource].name}. Предмет попадёт в сумку после возвращения."
    else:
        raise RpgError("Это действие на карте недоступно.")

    expedition["token"] = uuid4().hex[:16]
    return result


def expedition_panel(player: dict) -> dict:
    expedition = player.get("expedition")
    if expedition is None:
        return {"token": None, "title": TITLE, "description": "Активной экспедиции нет.", "actions": []}

    visible = set(expedition["visible"])
    gathered = set(expedition["gathered"])
    position = expedition["position"]
    rows = ["  A B C D E"]
    for row, tiles in enumerate(MAP):
        rendered = []
        for col, tile in enumerate(tiles):
            index = row * WIDTH + col
            if index == position:
                marker = "@"
            elif index not in visible:
                marker = "?"
            elif tile in RESOURCES:
                marker = "." if index in gathered else "*"
            else:
                marker = tile
            rendered.append(marker)
        rows.append(f"{row + 1} " + " ".join(rendered))

    actions = [*_available_moves(expedition), "inspect", "return"]
    resource = _resource_here(expedition)
    if resource:
        actions.append("gather")
    here = f"Здесь можно собрать: **{ITEMS[resource].name}**." if resource else "Здесь нечего собирать."
    cargo = _cargo_text(expedition["cargo"]) or "пока пусто"
    remaining = STEP_LIMIT - expedition["steps"]
    board = "\n".join(rows)
    description = (
        f"```\n{board}\n```\n"
        "`@` вы · `S` лагерь · `?` туман · `#` скалы · `*` добыча · `.` открытый путь\n\n"
        f"**Клетка {_position_name(position)}** · шагов осталось: **{remaining}**. {here}\n"
        f"**Находки:** {cargo}.\n"
        "Ищите клетки «*» и нажимайте «Собрать». Вернуться с добычей можно с любой клетки."
    )
    return {"token": expedition["token"], "title": TITLE, "description": description, "actions": actions}
