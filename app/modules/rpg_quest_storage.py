from __future__ import annotations

from collections.abc import Callable, Iterable
from copy import deepcopy
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.modules.alchemy_connect import RpgPlayer, RpgQuest

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.async_database import AsyncDatabase


_ACTIVE_PHASES = frozenset({"lobby", "combat"})


class RpgQuestStorage:
    """Хранит один квест на канал и фиксирует его последствия для персонажей."""

    def __init__(self, async_db: AsyncDatabase) -> None:
        self._session = async_db.session_factory

    @staticmethod
    async def _lock_quest(session: AsyncSession, guild_id: int, channel_id: int) -> RpgQuest | None:
        query = (
            select(RpgQuest)
            .where(RpgQuest.guild_id == guild_id, RpgQuest.channel_id == channel_id)
            .with_for_update()
        )
        return (await session.scalars(query)).one_or_none()

    @staticmethod
    def _active_deadline(state: dict) -> float | None:
        return state.get("deadline") if state["phase"] in _ACTIVE_PHASES else None

    async def create(self, guild_id: int, channel_id: int, state: dict) -> bool:
        async with self._session() as session, session.begin():
            row = await self._lock_quest(session, guild_id, channel_id)
            if row is None:
                try:
                    # Отдельная точка сохранения нужна при одновременном создании первого квеста.
                    async with session.begin_nested():
                        session.add(RpgQuest(
                            guild_id=guild_id,
                            channel_id=channel_id,
                            deadline=self._active_deadline(state),
                            state=deepcopy(state),
                        ))
                        await session.flush()
                except IntegrityError:
                    row = await self._lock_quest(session, guild_id, channel_id)
                    if row is None:
                        raise
                else:
                    return True

            if row.state["phase"] in _ACTIVE_PHASES:
                return False
            row.state = deepcopy(state)
            row.deadline = self._active_deadline(state)
            return True

    async def get(self, guild_id: int, channel_id: int) -> dict | None:
        async with self._session() as session:
            row = await session.get(RpgQuest, (guild_id, channel_id))
            return deepcopy(row.state) if row is not None else None

    async def due(self, now: float, limit: int = 50) -> list[tuple[int, int, str]]:
        """Находит подходящие для обработки сроки без разбора всех состояний."""
        query = (
            select(RpgQuest.guild_id, RpgQuest.channel_id, RpgQuest.state["quest_id"].as_string())
            .where(RpgQuest.deadline <= now)
            .order_by(RpgQuest.deadline, RpgQuest.guild_id, RpgQuest.channel_id)
            .limit(limit)
        )
        async with self._session() as session:
            rows = await session.execute(query)
            return [(guild_id, channel_id, quest_id) for guild_id, channel_id, quest_id in rows]

    async def mutate(
        self,
        guild_id: int,
        channel_id: int,
        quest_id: str,
        operation: Callable[[dict, dict[int, dict]], str],
        *,
        extra_user_ids: Iterable[int] = (),
    ) -> tuple[dict, str] | None:
        """Применяет действие и обновляет всех затронутых персонажей атомарно."""
        async with self._session() as session, session.begin():
            quest = await self._lock_quest(session, guild_id, channel_id)
            if quest is None or quest.state["quest_id"] != quest_id:
                return None

            state = deepcopy(quest.state)
            user_ids = sorted(set(state["member_ids"]).union(extra_user_ids))
            # Как и при обмене, блокируем персонажей в порядке ID.
            rows = (
                await session.scalars(
                    select(RpgPlayer)
                    .where(RpgPlayer.guild_id == guild_id, RpgPlayer.user_id.in_(user_ids))
                    .order_by(RpgPlayer.user_id)
                    .with_for_update()
                )
            ).all()
            players = {row.user_id: deepcopy(row.state) for row in rows}

            result = operation(state, players)
            quest.state = state
            quest.deadline = self._active_deadline(state)
            for row in rows:
                row.state = players[row.user_id]
            return deepcopy(state), result
