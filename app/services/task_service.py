import logging

from fastapi import BackgroundTasks
from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import messages
from app.core.exceptions import (
    ConflictException,
    NotFoundException,
    UnprocessableEntityException,
)
from app.core.pagination import Pagination
from app.core.permissions import (
    ALL_WORKSPACE_ROLES,
    WORKSPACE_WRITE_ROLES,
    get_project_access,
    get_task_access,
)
from app.core.redis import (
    build_task_list_cache_key,
    get_cached_json,
    get_project_cache_version,
    invalidate_project_task_cache,
    set_cached_json,
)
from app.models.enums import TaskPriority, TaskStatus
from app.models.models import Task, User
from app.repositories.label_repository import LabelRepository
from app.repositories.task_repository import TaskRepository
from app.repositories.user_repository import UserRepository
from app.repositories.workspace_member_repository import WorkspaceMemberRepository
from app.schemas.base import PaginatedResponse
from app.schemas.task import TaskCreate, TaskResponse, TaskUpdate
from app.services.email_service import send_task_assigned_email

logger = logging.getLogger("taskhub")


class TaskService:
    def __init__(
        self,
        task_repo: TaskRepository,
        label_repo: LabelRepository,
        member_repo: WorkspaceMemberRepository,
        user_repo: UserRepository,
        redis: Redis,
    ) -> None:
        self.task_repo = task_repo
        self.label_repo = label_repo
        self.member_repo = member_repo
        self.user_repo = user_repo
        self.redis = redis

    async def _validate_assignee(
        self,
        db: AsyncSession,
        *,
        workspace_id: int,
        assignee_id: int | None,
    ) -> None:
        if assignee_id is None:
            return
        member = await self.member_repo.get_by_workspace_and_user(
            db, workspace_id=workspace_id, user_id=assignee_id
        )
        if not member:
            raise UnprocessableEntityException(
                messages.MSG_ASSIGNEE_NOT_WORKSPACE_MEMBER
            )

    @staticmethod
    def _enqueue_assignment_email(
        *,
        background_tasks: BackgroundTasks | None,
        task: Task,
        assignee: User | None,
        assigned_by: User,
    ) -> None:
        if background_tasks is None or assignee is None:
            return
        background_tasks.add_task(
            send_task_assigned_email,
            recipient_email=assignee.email,
            recipient_name=assignee.full_name,
            task_id=task.id,
            task_title=task.title,
            project_id=task.project_id,
            assigned_by=assigned_by.full_name,
        )

    async def create_task(
        self,
        db: AsyncSession,
        *,
        project_id: int,
        current_user: User,
        payload: TaskCreate,
        background_tasks: BackgroundTasks | None = None,
    ) -> Task:
        project, _ = await get_project_access(
            db,
            project_id=project_id,
            current_user=current_user,
            allowed_roles=WORKSPACE_WRITE_ROLES,
            require_active=True,
        )
        await self._validate_assignee(
            db, workspace_id=project.workspace_id, assignee_id=payload.assignee_id
        )
        create_data = payload.model_dump(exclude_unset=True)
        create_data["project_id"] = project.id
        create_data["created_by"] = current_user.id
        create_data["status"] = TaskStatus.TODO
        task = await self.task_repo.create(db, obj_in=create_data)
        loaded = await self.task_repo.get_by_id_with_labels(db, task_id=task.id)
        result = loaded or task

        assignee: User | None = None
        if background_tasks is not None and result.assignee_id is not None:
            assignee = await self.user_repo.get_by_id(db, id=result.assignee_id)

        await db.commit()
        await invalidate_project_task_cache(self.redis, project.id)
        self._enqueue_assignment_email(
            background_tasks=background_tasks,
            task=result,
            assignee=assignee,
            assigned_by=current_user,
        )
        return result

    async def list_tasks(
        self,
        db: AsyncSession,
        *,
        project_id: int,
        current_user: User,
        pagination: Pagination,
        statuses: list[TaskStatus] | None = None,
        priorities: list[TaskPriority] | None = None,
        assignee_id: int | None = None,
        search: str | None = None,
    ) -> PaginatedResponse[TaskResponse]:
        await get_project_access(
            db,
            project_id=project_id,
            current_user=current_user,
            allowed_roles=ALL_WORKSPACE_ROLES,
        )
        cache_version = await get_project_cache_version(self.redis, project_id)
        cache_key: str | None = None
        if cache_version is not None:
            cache_key = build_task_list_cache_key(
                project_id=project_id,
                version=cache_version,
                statuses=statuses,
                priorities=priorities,
                assignee_id=assignee_id,
                search=search,
                skip=pagination.skip,
                limit=pagination.limit,
            )
            cached_raw = await get_cached_json(self.redis, cache_key)
            if cached_raw is not None:
                return PaginatedResponse[TaskResponse].model_validate_json(cached_raw)

        items = await self.task_repo.get_multi_by_project(
            db,
            project_id=project_id,
            pagination=pagination,
            statuses=statuses,
            priorities=priorities,
            assignee_id=assignee_id,
            search=search,
        )
        total = await self.task_repo.count_by_project(
            db,
            project_id=project_id,
            statuses=statuses,
            priorities=priorities,
            assignee_id=assignee_id,
            search=search,
        )
        response = PaginatedResponse[TaskResponse](
            items=[TaskResponse.model_validate(item) for item in items],
            total=total,
            skip=pagination.skip,
            limit=pagination.limit,
        )
        if cache_key is not None:
            await set_cached_json(self.redis, cache_key, response.model_dump_json())
        return response

    async def get_task(
        self,
        db: AsyncSession,
        *,
        task_id: int,
        current_user: User,
    ) -> Task:
        task, _, _ = await get_task_access(
            db,
            task_id=task_id,
            current_user=current_user,
            allowed_roles=ALL_WORKSPACE_ROLES,
            load_labels=True,
        )
        return task

    async def patch_task(
        self,
        db: AsyncSession,
        *,
        task_id: int,
        current_user: User,
        payload: TaskUpdate,
        background_tasks: BackgroundTasks | None = None,
    ) -> Task:
        task, project, _ = await get_task_access(
            db,
            task_id=task_id,
            current_user=current_user,
            allowed_roles=WORKSPACE_WRITE_ROLES,
            require_active=True,
            load_labels=True,
        )
        previous_assignee_id = task.assignee_id
        update_data = payload.model_dump(exclude_unset=True)
        if "assignee_id" in update_data:
            await self._validate_assignee(
                db,
                workspace_id=project.workspace_id,
                assignee_id=update_data["assignee_id"],
            )
        updated = await self.task_repo.update(db, db_obj=task, obj_in=update_data)
        loaded = await self.task_repo.get_by_id_with_labels(db, task_id=updated.id)
        result = loaded or updated

        assignee: User | None = None
        if (
            background_tasks is not None
            and "assignee_id" in update_data
            and result.assignee_id is not None
            and result.assignee_id != previous_assignee_id
        ):
            assignee = await self.user_repo.get_by_id(db, id=result.assignee_id)

        await db.commit()
        await invalidate_project_task_cache(self.redis, project.id)
        self._enqueue_assignment_email(
            background_tasks=background_tasks,
            task=result,
            assignee=assignee,
            assigned_by=current_user,
        )
        return result

    async def delete_task(
        self,
        db: AsyncSession,
        *,
        task_id: int,
        current_user: User,
    ) -> None:
        task, project, _ = await get_task_access(
            db,
            task_id=task_id,
            current_user=current_user,
            allowed_roles=WORKSPACE_WRITE_ROLES,
            require_active=True,
        )
        await self.task_repo.delete(db, id=task.id)
        await db.commit()
        await invalidate_project_task_cache(self.redis, project.id)

    async def assign_label(
        self,
        db: AsyncSession,
        *,
        task_id: int,
        label_id: int,
        current_user: User,
    ) -> Task:
        task, project, _ = await get_task_access(
            db,
            task_id=task_id,
            current_user=current_user,
            allowed_roles=WORKSPACE_WRITE_ROLES,
            require_active=True,
        )
        label = await self.label_repo.get_by_id_and_project(
            db, label_id=label_id, project_id=project.id
        )
        if not label:
            raise NotFoundException(messages.MSG_LABEL_NOT_FOUND)

        try:
            await self.label_repo.assign_to_task(db, task_id=task.id, label_id=label.id)
        except IntegrityError as exc:
            await db.rollback()
            logger.warning("Duplicate label assignment: %s", exc.orig)
            raise ConflictException(messages.MSG_TASK_LABEL_ALREADY_ASSIGNED) from exc

        loaded = await self.task_repo.get_by_id_with_labels(db, task_id=task.id)
        await db.commit()
        await invalidate_project_task_cache(self.redis, project.id)
        return loaded or task

    async def remove_label(
        self,
        db: AsyncSession,
        *,
        task_id: int,
        label_id: int,
        current_user: User,
    ) -> None:
        task, project, _ = await get_task_access(
            db,
            task_id=task_id,
            current_user=current_user,
            allowed_roles=WORKSPACE_WRITE_ROLES,
            require_active=True,
        )
        deleted_rows = await self.label_repo.remove_from_task(
            db, task_id=task.id, label_id=label_id
        )
        if deleted_rows == 0:
            raise NotFoundException(messages.MSG_TASK_LABEL_NOT_ASSIGNED)
        await db.commit()
        await invalidate_project_task_cache(self.redis, project.id)
