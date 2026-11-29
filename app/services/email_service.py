import logging

logger = logging.getLogger("taskhub.email")


async def send_task_assigned_email(
    *,
    recipient_email: str,
    recipient_name: str,
    task_id: int,
    task_title: str,
    project_id: int,
    assigned_by: str,
) -> None:
    """Mock async email sender notifying a user of a new task assignment."""
    logger.info(
        "Sending task assignment email | to=%s (%s) | task_id=%s | "
        "task_title=%r | project_id=%s | assigned_by=%s",
        recipient_email,
        recipient_name,
        task_id,
        task_title,
        project_id,
        assigned_by,
    )
