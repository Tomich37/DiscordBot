"""Правила пошаговой экспедиции и сохранение состояния карты."""

import math
import time
from uuid import uuid4

from app.modules.rpg_game import ITEMS, RpgError, adventure_reward, credit_loot, ensure_no_solo_journey, ensure_rest_finished


DEFAULT_ROUTE = "lowland"
EXPEDITION_ROUTES = {
    DEFAULT_ROUTE: "Низина тихих огней",
    "shoal": "Мель Зеркальных раковин",
}
STEP_LIMIT = 12
RETURN_COOLDOWN = 180
MAPS = {
    DEFAULT_ROUTE: (
        ".c#..",
        "#.ggd",
        ".dS.#",
        ".#..c",
        "g..d#",
    ),
    "shoal": (
        ".d#c.",
        "d~cc#",
        "c~S..",
        "#d~.c",
        ".b.#d",
    ),
}
START = 12
RESOURCES = {"g": "glowleaf", "d": "driftwood", "c": "copper", "b": "beacon_shard"}
DIRECTIONS = {"up": (-1, 0), "down": (1, 0), "left": (0, -1), "right": (0, 1)}
WIDTH = 5
HEIGHT = 5


def _tile(grid: tuple[str, ...], position: int) -> str:
    row, col = divmod(position, WIDTH)
    return grid[row][col]


def _movement_cost(tile: str) -> int:
    return 2 if tile == "~" else 1


def _neighbor(position: int, direction: str) -> int | None:
    row, col = divmod(position, WIDTH)
    delta_row, delta_col = DIRECTIONS[direction]
    row, col = row + delta_row, col + delta_col
    if 0 <= row < HEIGHT and 0 <= col < WIDTH:
        return row * WIDTH + col
    return None


def _reveal(expedition: dict) -> None:
    position = expedition["position"]
    neighbors = (_neighbor(position, direction) for direction in DIRECTIONS)
    expedition["visible"] = sorted({*expedition["visible"], position, *(p for p in neighbors if p is not None)})


def _resource_here(expedition: dict, grid: tuple[str, ...]) -> str | None:
    position = expedition["position"]
    if position in expedition["gathered"]:
        return None
    return RESOURCES.get(_tile(grid, position))


def _available_moves(expedition: dict, grid: tuple[str, ...]) -> list[str]:
    remaining = STEP_LIMIT - expedition["steps"]
    return [
        direction
        for direction in DIRECTIONS
        if (target := _neighbor(expedition["position"], direction)) is not None
        and (tile := _tile(grid, target)) != "#"
        and _movement_cost(tile) <= remaining
    ]


def _cargo_text(cargo: dict) -> str:
    return ", ".join(f"{ITEMS[key].name} ×{count}" for key, count in sorted(cargo.items()))


def _position_name(position: int) -> str:
    row, col = divmod(position, WIDTH)
    return f"{chr(ord('A') + col)}{row + 1}"


def _open(player: dict, now: float, route: str | None) -> str:
    ensure_no_solo_journey(player)
    current = player.get("expedition")
    if current:
        if route is not None and route != current.get("route", DEFAULT_ROUTE):
            return "Вы продолжили сохранённую экспедицию. Новый маршрут можно выбрать после возвращения."
        return "Вы продолжили сохранённую экспедицию."
    route = DEFAULT_ROUTE if route is None else route
    if route not in MAPS:
        raise RpgError("Выберите один из доступных маршрутов экспедиции.")
    remaining = player.get("expedition_ready_at", 0) - now
    if remaining > 0:
        raise RpgError(f"До следующей экспедиции осталось {math.ceil(remaining)} сек.")
    ensure_rest_finished(player, now)
    if player["hp"] <= 0:
        raise RpgError("Перед экспедицией восстановите здоровье через `/rpg world` → «Отдохнуть».")
    expedition = {
        "route": route,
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
    route: str | None = None,
) -> str:
    """Применяет одно действие к персонажу внутри транзакции хранилища."""
    now = time.time() if now is None else now
    if action == "open":
        return _open(player, now, route)

    expedition = player.get("expedition")
    if expedition is None or expected_token != expedition["token"]:
        raise RpgError("Карта устарела. Откройте актуальную экспедицию через `/rpg world` → «Экспедиция».")

    grid = MAPS[expedition.get("route", DEFAULT_ROUTE)]
    position = expedition["position"]
    resource = _resource_here(expedition, grid)
    if action == "inspect":
        if resource:
            return f"Клетка {_position_name(position)}. Здесь есть добыча: {ITEMS[resource].name}."
        if _tile(grid, position) == "~":
            return f"Клетка {_position_name(position)}. Течение на мели. Вход на такую клетку стоит два шага."
        if position in expedition["gathered"]:
            return f"Клетка {_position_name(position)}. Вы уже собрали здесь всё полезное."
        return f"Клетка {_position_name(position)}. Здесь нечего собирать. Поищите добычу на клетке «*»."

    if action == "return":
        cargo = expedition["cargo"]
        player["expedition_ready_at"] = now + RETURN_COOLDOWN
        del player["expedition"]
        if not cargo:
            return "Экспедиция завершена. Вы вернулись без добычи."
        outcome = "\n".join(credit_loot(player, key, count) for key, count in sorted(cargo.items()))
        reward = adventure_reward(player, sum(cargo.values()) * 2, 0)
        return f"Экспедиция завершена.\n{outcome}\n{reward}"

    if action in DIRECTIONS:
        ensure_rest_finished(player, now)
        destination = _neighbor(position, action)
        if destination is None or _tile(grid, destination) == "#":
            raise RpgError("Сюда нельзя пройти.")
        cost = _movement_cost(_tile(grid, destination))
        if expedition["steps"] + cost > STEP_LIMIT:
            raise RpgError("Сюда нельзя пройти. Если шаги закончились, соберите находку на этой клетке и вернитесь.")
        expedition["position"] = destination
        expedition["steps"] += cost
        _reveal(expedition)
        result = f"Вы перешли на клетку {_position_name(destination)}."
        if cost > 1:
            result += " Из-за течения потрачено два шага."
    elif action == "gather":
        if not resource:
            raise RpgError("На этой клетке нечего собрать.")
        cargo = expedition["cargo"]
        cargo[resource] = cargo.get(resource, 0) + 1
        expedition["gathered"].append(position)
        result = f"Найдено: {ITEMS[resource].name}. Добыча будет выдана при возвращении."
    else:
        raise RpgError("Это действие на карте недоступно.")

    expedition["token"] = uuid4().hex[:16]
    return result


def expedition_panel(player: dict) -> dict:
    expedition = player.get("expedition")
    if expedition is None:
        return {
            "token": None,
            "title": EXPEDITION_ROUTES[DEFAULT_ROUTE],
            "description": "Активной экспедиции нет.",
            "actions": [],
        }

    route = expedition.get("route", DEFAULT_ROUTE)
    grid = MAPS[route]
    visible = set(expedition["visible"])
    gathered = set(expedition["gathered"])
    position = expedition["position"]
    rows = ["  A B C D E"]
    for row, tiles in enumerate(grid):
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

    actions = [*_available_moves(expedition, grid), "inspect", "return"]
    resource = _resource_here(expedition, grid)
    if resource:
        actions.append("gather")
    here = f"Здесь можно собрать: **{ITEMS[resource].name}**." if resource else "Здесь нечего собирать."
    cargo = _cargo_text(expedition["cargo"]) or "пока пусто"
    remaining = STEP_LIMIT - expedition["steps"]
    board = "\n".join(rows)
    legend = "`@` вы · `S` лагерь · `?` туман · `#` скалы · `*` добыча · `.` открытый путь"
    if route == "shoal":
        legend += " · `~` течение, вход стоит два шага"
    description = (
        f"```\n{board}\n```\n"
        f"{legend}\n\n"
        f"**Клетка {_position_name(position)}** · шагов осталось: **{remaining}**. {here}\n"
        f"**Находки:** {cargo}.\n"
        "Ищите клетки «*» и нажимайте «Собрать». Вернуться с добычей можно с любой клетки."
    )
    return {
        "token": expedition["token"],
        "title": EXPEDITION_ROUTES[route],
        "description": description,
        "actions": actions,
    }
