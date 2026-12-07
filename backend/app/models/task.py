"""Validated task update model."""

from typing import Literal

from pydantic import BaseModel, Field


class TaskStatusUpdate(BaseModel):
    """Allowed task status change."""

    status: Literal["Pending", "Completed"] = Field(...)
