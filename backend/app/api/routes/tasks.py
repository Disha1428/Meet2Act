"""Task list, status, and deletion endpoints."""

from fastapi import APIRouter, HTTPException, status

from app.database.database import get_connection
from app.models.task import TaskStatusUpdate

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


@router.get("")
def list_tasks() -> list[dict]:
    """Return all action items, grouped by their meeting context."""
    with get_connection() as connection:
        rows = connection.execute(
            """SELECT t.*, m.title AS meeting_title, m.meeting_date
               FROM tasks t JOIN meetings m ON m.id = t.meeting_id
               ORDER BY CASE WHEN t.status = 'Pending' THEN 0 ELSE 1 END,
                        CASE WHEN t.deadline = '' THEN 1 ELSE 0 END, t.deadline, t.id DESC"""
        ).fetchall()
        return [dict(row) for row in rows]


@router.patch("/{task_id}")
def update_task(task_id: int, payload: TaskStatusUpdate) -> dict:
    """Update whether an action item is pending or completed."""
    with get_connection() as connection:
        cursor = connection.execute(
            "UPDATE tasks SET status = ? WHERE id = ?", (payload.status, task_id)
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Task not found.")
        row = connection.execute(
            """SELECT t.*, m.title AS meeting_title, m.meeting_date
               FROM tasks t JOIN meetings m ON m.id = t.meeting_id WHERE t.id = ?""",
            (task_id,),
        ).fetchone()
        return dict(row)


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(task_id: int) -> None:
    """Delete one action item."""
    with get_connection() as connection:
        cursor = connection.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Task not found.")
