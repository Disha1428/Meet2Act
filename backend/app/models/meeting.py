"""Validated request models for meeting creation and task updates."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class MeetingCreate(BaseModel):
    """Meeting details and the transcript to analyze."""

    title: str = Field(min_length=1, max_length=200)
    meeting_date: str = Field(default_factory=lambda: date.today().isoformat())
    participants: list[str] = Field(default_factory=list, max_length=50)
    language: Literal["en", "hi", "mr"] = "en"
    transcript: str = Field(default="", max_length=1_000_000)
    client_request_id: str | None = Field(default=None, min_length=16, max_length=64)

    @field_validator("title")
    @classmethod
    def title_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Meeting title cannot be blank.")
        return value

    @field_validator("participants")
    @classmethod
    def clean_participants(cls, values: list[str]) -> list[str]:
        return [value.strip() for value in values if value.strip()]
