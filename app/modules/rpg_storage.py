from __future__ import annotations

from collections.abc import Callable, Iterable
from copy import deepcopy
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.modules.alchemy_connect import RpgPlayer

if TYPE_CHECKING:
    from app.modules.async_database import AsyncDatabase


class RpgStorage:
    """Сохраняет персонажей и выполняет игровые операции в одной транзакции."""

    def __init__(self, async_db: AsyncDatabase) -> None:
        self._session = async_db.session_factory

    async def create(self, guild_id: int, user_id: int, player: dict) -> bool:
        async with self._session() as session, session.begin():
            try:
                # Составной ключ защищает от двух одновременных созданий персонажа.
                async with session.begin_nested():
                    session.add(RpgPlayer(guild_id=guild_id, user_id=user_id, state=deepcopy(player)))
                    await session.flush()
            except IntegrityError:
                if await session.get(RpgPlayer, (guild_id, user_id)) is None:
                    raise
                return False
        return True

    async def get(self, guild_id: int, user_id: int) -> dict | None:
        async with self._session() as session:
            row = await session.get(RpgPlayer, (guild_id, user_id))
            return deepcopy(row.state) if row is not None else None

    async def leaderboard(self, guild_id: int, limit: int = 10) -> list[dict]:
        # БД сортирует по числам и возвращает только поля из верхних строк рейтинга.
        state = RpgPlayer.state
        level = state["level"].as_integer().label("level")
        xp = state["xp"].as_integer().label("xp")
        query = (
            select(RpgPlayer.user_id, state["name"].as_string().label("name"), level, xp)
            .where(RpgPlayer.guild_id == guild_id)
            .order_by(level.desc(), xp.desc(), RpgPlayer.user_id)
            .limit(limit)
        )
        async with self._session() as session:
            rows = await session.execute(query)
            return [dict(row) for row in rows.mappings()]

    async def mutate(self, guild_id: int, user_id: int, operation: Callable[[dict], str]) -> str | None:
        return await self.mutate_party(guild_id, (user_id,), lambda players: operation(players[user_id]))

    async def mutate_party(
        self, guild_id: int, user_ids: Iterable[int], operation: Callable[[dict[int, dict]], str]
    ) -> str | None:
        users = sorted(set(user_ids))
        if not users:
            raise ValueError("В группе должен быть хотя бы один персонаж.")

        async with self._session() as session, session.begin():
            # Одинаковый порядок блокировок предотвращает взаимную блокировку групп.
            rows = (
                await session.scalars(
                    select(RpgPlayer)
                    .where(RpgPlayer.guild_id == guild_id, RpgPlayer.user_id.in_(users))
                    .order_by(RpgPlayer.user_id)
                    .with_for_update()
                )
            ).all()
            if len(rows) != len(users):
                return None

            # Копии позволяют SQLAlchemy заметить изменения даже во вложенных списках.
            players = {row.user_id: deepcopy(row.state) for row in rows}
            result = operation(players)
            for row in rows:
                row.state = players[row.user_id]
        return result
