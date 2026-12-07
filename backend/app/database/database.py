"""SQLite persistence for meetings and extracted tasks."""

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DB_PATH = Path(os.getenv("MEET2ACT_DATABASE", PROJECT_ROOT / "backend" / "data" / "meet2act.sqlite3"))
SCHEMA_PATH = PROJECT_ROOT / "database" / "schema.sql"
MEETING_MIGRATIONS = {
    "audio_filename": "TEXT NOT NULL DEFAULT ''",
    "audio_content_type": "TEXT NOT NULL DEFAULT ''",
    "audio_size_bytes": "INTEGER NOT NULL DEFAULT 0",
    "audio_sha256": "TEXT NOT NULL DEFAULT ''",
    "audio_path": "TEXT NOT NULL DEFAULT ''",
    "audio_signal_detected": "INTEGER NOT NULL DEFAULT 0",
    "audio_track_count": "INTEGER NOT NULL DEFAULT 0",
    "audio_track_state": "TEXT NOT NULL DEFAULT 'unknown'",
    "recording_duration_seconds": "REAL NOT NULL DEFAULT 0",
    "audio_duration_seconds": "REAL NOT NULL DEFAULT 0",
    "transcription_response_length": "INTEGER NOT NULL DEFAULT 0",
    "processing_status": "TEXT NOT NULL DEFAULT 'created'",
    "processing_error": "TEXT NOT NULL DEFAULT ''",
    "client_request_id": "TEXT",
}


@contextmanager
def get_connection() -> Iterator[sqlite3.Connection]:
    """Open a foreign-key-enabled database connection."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_database() -> None:
    """Create tables and add new meeting columns without losing old records."""
    with get_connection() as connection:
        connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        existing_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(meetings)").fetchall()
        }
        for column, definition in MEETING_MIGRATIONS.items():
            if column not in existing_columns:
                connection.execute(f"ALTER TABLE meetings ADD COLUMN {column} {definition}")
        connection.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS idx_meetings_client_request_id
               ON meetings(client_request_id)"""
        )
        connection.execute(
            """UPDATE meetings
               SET processing_status = CASE
                   WHEN analysis_source != '' THEN 'completed'
                   WHEN trim(transcript) != '' THEN 'transcript_ready'
                   ELSE 'created'
               END
               WHERE processing_status = 'created'"""
        )
        connection.execute(
            """UPDATE meetings SET processing_error = ''
               WHERE processing_error LIKE 'The browser audio meter did not detect a clear signal.%'"""
        )


def meeting_from_row(row: sqlite3.Row, tasks: list[dict] | None = None) -> dict:
    """Convert a SQLite meeting row into the public JSON shape."""
    result = dict(row)
    result["participants"] = json.loads(result.pop("participants_json"))
    result["key_points"] = json.loads(result.pop("key_points_json") or "[]")
    result["decisions"] = json.loads(result.pop("decisions_json") or "[]")
    result.pop("client_request_id", None)
    result["audio_signal_detected"] = bool(result.get("audio_signal_detected", 0))
    audio_path = Path(result.pop("audio_path", ""))
    if audio_path and not audio_path.is_absolute():
        audio_path = DB_PATH.parent / audio_path
    result["audio_available"] = audio_path.is_file()
    result["tasks"] = tasks or []
    return result
