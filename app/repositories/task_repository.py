from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.pagination import Pagination
from app.models.enums import TaskPriority, TaskStatus
from app.models.models import Project, Task
from app.repositories.base import BaseRepository
from app.schemas.task import TaskCreate, TaskUpdate


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class TaskRepository(BaseRepository[Task, TaskCreate, TaskUpdate]):
    def __init__(self) -> None:
        super().__init__(model=Task)

    @staticmethod
    def _build_filters(
        *,
        project_id: int,
        statuses: list[TaskStatus] | None = None,
        priorities: list[TaskPriority] | None = None,
        assignee_id: int | None = None,
        search: str | None = None,
    ) -> list[Any]:
        filters: list[Any] = [Task.project_id == project_id]
        if statuses:
            filters.append(Task.status.in_(statuses))
        if priorities:
            filters.append(Task.priority.in_(priorities))
        if assignee_id is not None:
            filters.append(Task.assignee_id == assignee_id)
        if search is not None:
            cleaned = search.strip()
            if cleaned:
                pattern = f"%{_escape_like(cleaned)}%"
                filters.append(Task.title.ilike(pattern, escape="\\"))
        return filters

    async def get_by_id_with_labels(
        self, db: AsyncSession, *, task_id: int
    ) -> Task | None:
        query = (
            select(Task).options(selectinload(Task.labels)).where(Task.id == task_id)
        )
        result = await db.execute(query)
        return result.scalars().first()

    async def get_multi_by_project(
        self,
        db: AsyncSession,
        *,
        project_id: int,
        pagination: Pagination,
        statuses: list[TaskStatus] | None = None,
        priorities: list[TaskPriority] | None = None,
        assignee_id: int | None = None,
        search: str | None = None,
    ) -> list[Task]:
        filters = self._build_filters(
            project_id=project_id,
            statuses=statuses,
            priorities=priorities,
            assignee_id=assignee_id,
            search=search,
        )
        query = (
            select(Task)
            .options(selectinload(Task.labels))
            .where(*filters)
            .order_by(Task.created_at.desc(), Task.id.desc())
            .offset(pagination.skip)
            .limit(pagination.limit)
        )
        result = await db.execute(query)
        return list(result.scalars().all())

    async def count_by_project(
        self,
        db: AsyncSession,
        *,
        project_id: int,
        statuses: list[TaskStatus] | None = None,
        priorities: list[TaskPriority] | None = None,
        assignee_id: int | None = None,
        search: str | None = None,
    ) -> int:
        filters = self._build_filters(
            project_id=project_id,
            statuses=statuses,
            priorities=priorities,
            assignee_id=assignee_id,
            search=search,
        )
        query = select(func.count(Task.id)).where(*filters)
        result = await db.execute(query)
        return result.scalar_one()

    async def unassign_user_in_workspace(
        self,
        db: AsyncSession,
        *,
        workspace_id: int,
        user_id: int,
    ) -> list[int]:
        project_ids_subq = select(Project.id).where(
            Project.workspace_id == workspace_id
        )
        affected_query = (
            select(Task.project_id)
            .distinct()
            .where(
                Task.project_id.in_(project_ids_subq),
                Task.assignee_id == user_id,
            )
        )
        affected_result = await db.execute(affected_query)
        affected_project_ids = list(affected_result.scalars().all())
        if not affected_project_ids:
            return []

        stmt = (
            update(Task)
            .where(
                Task.project_id.in_(affected_project_ids),
                Task.assignee_id == user_id,
            )
            .values(assignee_id=None)
        )
        await db.execute(stmt)
        await db.flush()
        return affected_project_ids
