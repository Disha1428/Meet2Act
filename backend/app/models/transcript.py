"""Normalized transcript line model."""

from pydantic import BaseModel, Field


class TranscriptLine(BaseModel):
    """One transcript row with speaker, timestamp, and text."""

    speaker: str = Field(..., description="Speaker name")
    timestamp: str = Field(..., description="Transcript timestamp")
    text: str = Field(..., description="Speech text")
    language: str = Field(default="en", description="Language code for the line")
