"""Meeting creation, transcript analysis, history, and MoM endpoints."""

import asyncio
import hashlib
import json
import re
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse

from app.database import database
from app.database.database import get_connection, meeting_from_row
from app.models.meeting import MeetingCreate
from app.services.analysis_service import analyze_transcript
from app.services.transcription_service import transcribe_audio

router = APIRouter(prefix="/api/meetings", tags=["meetings"])
MAX_AUDIO_BYTES = 25 * 1024 * 1024
MIN_AUDIO_DURATION_SECONDS = 3
ALLOWED_AUDIO_TYPES = {
    ".webm": {"audio/webm", "video/webm"},
    ".wav": {"audio/wav", "audio/x-wav", "audio/wave"},
    ".mp3": {"audio/mpeg", "audio/mp3"},
    ".m4a": {"audio/mp4", "audio/x-m4a", "audio/m4a"},
    ".mp4": {"audio/mp4", "video/mp4"},
    ".mpeg": {"audio/mpeg"},
    ".mpga": {"audio/mpeg"},
    ".ogg": {"audio/ogg", "application/ogg"},
}


def _meeting_details(connection, meeting_id: int) -> dict:
    row = connection.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Meeting not found.")
    task_rows = connection.execute(
        "SELECT * FROM tasks WHERE meeting_id = ? ORDER BY id", (meeting_id,)
    ).fetchall()
    return meeting_from_row(row, [dict(task) for task in task_rows])


def _recording_path(stored_path: str) -> Path:
    path = Path(stored_path)
    return path if path.is_absolute() else database.DB_PATH.parent / path


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as audio_file:
        for chunk in iter(lambda: audio_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@router.get("")
def list_meetings() -> list[dict]:
    """Return meeting history, newest first, with real task counts."""
    with get_connection() as connection:
        rows = connection.execute(
            """SELECT m.*, COUNT(t.id) AS task_count,
                      COALESCE(SUM(CASE WHEN t.status = 'Completed' THEN 1 ELSE 0 END), 0) AS completed_task_count
               FROM meetings m LEFT JOIN tasks t ON t.meeting_id = m.id
               GROUP BY m.id ORDER BY m.meeting_date DESC, m.id DESC"""
        ).fetchall()
        return [meeting_from_row(row) for row in rows]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_meeting(payload: MeetingCreate) -> dict:
    """Save meeting metadata and its transcript in SQLite."""
    with get_connection() as connection:
        if payload.client_request_id:
            connection.execute(
                """INSERT INTO meetings (
                       title, meeting_date, participants_json, language, transcript,
                       processing_status, client_request_id
                   ) VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(client_request_id) DO NOTHING""",
                (
                    payload.title,
                    payload.meeting_date,
                    json.dumps(payload.participants, ensure_ascii=False),
                    payload.language,
                    payload.transcript.strip(),
                    "transcript_ready" if payload.transcript.strip() else "created",
                    payload.client_request_id,
                ),
            )
            row = connection.execute(
                "SELECT id FROM meetings WHERE client_request_id = ?",
                (payload.client_request_id,),
            ).fetchone()
            return _meeting_details(connection, row["id"])
        cursor = connection.execute(
            """INSERT INTO meetings (title, meeting_date, participants_json, language, transcript, processing_status)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (payload.title, payload.meeting_date, json.dumps(payload.participants, ensure_ascii=False),
             payload.language, payload.transcript.strip(),
             "transcript_ready" if payload.transcript.strip() else "created"),
        )
        return _meeting_details(connection, cursor.lastrowid)


@router.post("/{meeting_id}/process")
def process_meeting(meeting_id: int) -> dict:
    """Analyze a saved transcript and persist its MoM and tasks."""
    with get_connection() as connection:
        row = connection.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Meeting not found.")
        if not row["transcript"].strip():
            raise HTTPException(status_code=422, detail="Add a transcript before generating the MoM.")
        if row["processing_status"] == "completed" and row["analysis_source"]:
            return _meeting_details(connection, meeting_id)

        transcript = row["transcript"]
        language = row["language"]
        connection.execute(
            "UPDATE meetings SET processing_status = 'analyzing', processing_error = '' WHERE id = ?",
            (meeting_id,),
        )

    try:
        _analyze_and_store(meeting_id, transcript, language)
    except HTTPException as error:
        with get_connection() as connection:
            connection.execute(
                "UPDATE meetings SET processing_status = 'analysis_failed', processing_error = ? WHERE id = ?",
                (str(error.detail), meeting_id),
            )
        raise

    with get_connection() as connection:
        return _meeting_details(connection, meeting_id)


def _analyze_and_store(meeting_id: int, transcript: str, language: str) -> None:
    """Reuse the existing analyzer and persist the MoM and tasks atomically."""
    result, source = analyze_transcript(transcript, language)
    with get_connection() as connection:
        if connection.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail="Meeting not found.")
        connection.execute(
            """UPDATE meetings SET summary = ?, key_points_json = ?, decisions_json = ?, analysis_source = ?,
                       processing_status = 'completed', processing_error = ''
               WHERE id = ?""",
            (result["summary"], json.dumps(result["key_points"], ensure_ascii=False),
             json.dumps(result["decisions"], ensure_ascii=False), source, meeting_id),
        )
        connection.execute("DELETE FROM tasks WHERE meeting_id = ?", (meeting_id,))
        connection.executemany(
            """INSERT INTO tasks (meeting_id, task, assigned_to, deadline)
               VALUES (?, ?, ?, ?)""",
            [(meeting_id, item["task"], item["assigned_to"], item["deadline"])
             for item in result["action_items"]],
        )


async def _transcribe_and_store_audio(
    meeting_id: int,
    audio: bytes,
    filename: str,
    content_type: str,
    language: str,
    recording_duration_seconds: float,
) -> None:
    """Run Whisper after upload response and persist only its transcript."""
    try:
        transcript = await transcribe_audio(audio, filename, content_type, language)
    except HTTPException as error:
        with get_connection() as connection:
            connection.execute(
                "UPDATE meetings SET processing_status = 'transcription_failed', processing_error = ? WHERE id = ?",
                (str(error.detail), meeting_id),
            )
        return
    except Exception:
        with get_connection() as connection:
            connection.execute(
                """UPDATE meetings SET processing_status = 'transcription_failed',
                          processing_error = 'Transcription request failed. Check the API connection and try again.'
                   WHERE id = ?""",
                (meeting_id,),
            )
        return

    response_length = len(transcript)
    word_count = len(re.findall(r"\b[\w']+\b", transcript, flags=re.UNICODE))
    sparse_transcript = recording_duration_seconds >= 30 and word_count < 6
    processing_error = (
        f"Groq returned only {word_count} words for a "
        f"{recording_duration_seconds:.0f}-second recording. The transcript is retained "
        "as a draft and was not marked successful or sent to MoM. Listen to the saved "
        "audio and retry transcription."
        if sparse_transcript
        else ""
    )
    with get_connection() as connection:
        connection.execute(
            """UPDATE meetings SET transcript = ?, transcription_response_length = ?,
                       processing_status = ?, processing_error = ?
               WHERE id = ? AND processing_status = 'transcribing'""",
            (
                transcript,
                response_length,
                "transcription_failed" if sparse_transcript else "analyzing",
                processing_error,
                meeting_id,
            ),
        )
    if sparse_transcript:
        return
    try:
        await asyncio.to_thread(_analyze_and_store, meeting_id, transcript, language)
    except HTTPException as error:
        with get_connection() as connection:
            connection.execute(
                "UPDATE meetings SET processing_status = 'analysis_failed', processing_error = ? WHERE id = ?",
                (str(error.detail), meeting_id),
            )
    except Exception:
        with get_connection() as connection:
            connection.execute(
                """UPDATE meetings SET processing_status = 'analysis_failed',
                          processing_error = 'MoM generation failed. Retry transcript analysis from the meeting details.'
                   WHERE id = ?""",
                (meeting_id,),
            )
            return


@router.post("/{meeting_id}/audio", status_code=status.HTTP_202_ACCEPTED)
async def upload_and_transcribe_audio(
    meeting_id: int,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    recording_duration_seconds: float = Form(default=0, ge=0, le=86400),
    audio_duration_seconds: float = Form(default=0, ge=0, le=86400),
    audio_signal_detected: bool = Form(default=True),
    audio_track_count: int = Form(default=0, ge=0, le=8),
    audio_track_state: str = Form(default="unknown", max_length=200),
) -> dict:
    """Transcribe a browser recording and save its transcript to the meeting."""
    with get_connection() as connection:
        row = connection.execute(
            "SELECT id, language, processing_status FROM meetings WHERE id = ?", (meeting_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Meeting not found.")
        language = row["language"]

    filename = Path(file.filename or "recording.webm").name
    extension = Path(filename).suffix.lower()
    content_type = (file.content_type or "").split(";", 1)[0].strip().lower()
    accepted_types = ALLOWED_AUDIO_TYPES.get(extension)
    if accepted_types is None or content_type not in accepted_types:
        await file.close()
        raise HTTPException(
            status_code=415,
            detail="Unsupported audio type. Upload WebM/Opus, WAV, MP3, M4A, MP4, MPEG, or OGG audio.",
        )

    audio = await file.read(MAX_AUDIO_BYTES + 1)
    await file.close()
    if not audio:
        raise HTTPException(status_code=422, detail="The recording is empty.")
    if len(audio) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="Audio exceeds the 25 MB transcription limit.")
    if 0 < recording_duration_seconds < MIN_AUDIO_DURATION_SECONDS:
        raise HTTPException(
            status_code=422,
            detail=f"Recording is too short ({recording_duration_seconds:.1f} seconds). Record at least {MIN_AUDIO_DURATION_SECONDS} seconds so the audio can be checked reliably.",
        )
    audio_hash = hashlib.sha256(audio).hexdigest()
    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM meetings WHERE id = ?", (meeting_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Meeting not found.")
        if row["processing_status"] in {"transcribing", "analyzing"}:
            raise HTTPException(status_code=409, detail="This meeting is already being processed.")
        if row["audio_sha256"] == audio_hash and row["processing_status"] in {"transcript_ready", "completed"}:
            return _meeting_details(connection, meeting_id)
        saved_path = _recording_path(row["audio_path"]) if row["audio_sha256"] == audio_hash and row["audio_path"] else None
        if saved_path is None or not saved_path.is_file():
            saved_path = database.DB_PATH.parent / "recordings" / f"meeting-{meeting_id}-{audio_hash[:20]}{extension}"
            saved_path.parent.mkdir(parents=True, exist_ok=True)
            saved_path.write_bytes(audio)
        relative_path = saved_path.relative_to(database.DB_PATH.parent).as_posix()
        connection.execute(
            """UPDATE meetings SET audio_filename = ?, audio_content_type = ?, audio_size_bytes = ?,
                       audio_sha256 = ?, audio_path = ?, audio_signal_detected = ?, audio_track_count = ?,
                       audio_track_state = ?, recording_duration_seconds = ?, audio_duration_seconds = ?,
                       transcription_response_length = 0, processing_status = 'transcribing',
                       processing_error = '' WHERE id = ?""",
            (
                filename, content_type, len(audio), audio_hash, relative_path,
                int(audio_signal_detected), audio_track_count, audio_track_state,
                recording_duration_seconds, audio_duration_seconds, meeting_id,
            ),
        )
        if saved_path.stat().st_size != len(audio) or _file_sha256(saved_path) != audio_hash:
            raise HTTPException(
                status_code=500,
                detail="The saved recording failed its byte-integrity check. The audio was not sent for transcription.",
            )

    background_tasks.add_task(
        _transcribe_and_store_audio,
        meeting_id,
        audio,
        filename,
        content_type,
        language,
        recording_duration_seconds,
    )
    with get_connection() as connection:
        return _meeting_details(connection, meeting_id)


@router.post("/{meeting_id}/transcribe", status_code=status.HTTP_202_ACCEPTED)
def retry_saved_transcription(meeting_id: int, background_tasks: BackgroundTasks) -> dict:
    """Retry Whisper using the securely retained audio from a failed attempt."""
    with get_connection() as connection:
        row = connection.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Meeting not found.")
        if row["processing_status"] in {"transcribing", "analyzing"}:
            raise HTTPException(status_code=409, detail="This meeting is already being processed.")
        if not row["audio_path"]:
            raise HTTPException(status_code=409, detail="No retained audio is available for retry. Upload a new recording.")
        audio_path = _recording_path(row["audio_path"])
        if not audio_path.is_file():
            raise HTTPException(status_code=410, detail="The retained recording file is missing. Upload a new recording.")
        audio = audio_path.read_bytes()
        if not audio or len(audio) > MAX_AUDIO_BYTES:
            raise HTTPException(status_code=422, detail="The retained recording is empty or exceeds the current upload limit.")
        if (
            len(audio) != row["audio_size_bytes"]
            or hashlib.sha256(audio).hexdigest() != row["audio_sha256"]
        ):
            raise HTTPException(status_code=500, detail="The retained recording failed its integrity check and cannot be retried.")
        filename = row["audio_filename"] or audio_path.name
        content_type = row["audio_content_type"]
        language = row["language"]
        recording_duration_seconds = row["recording_duration_seconds"]
        connection.execute(
            """UPDATE meetings SET processing_status = 'transcribing', processing_error = '',
                      transcription_response_length = 0 WHERE id = ?""",
            (meeting_id,),
        )
    background_tasks.add_task(
        _transcribe_and_store_audio,
        meeting_id,
        audio,
        filename,
        content_type,
        language,
        recording_duration_seconds,
    )
    with get_connection() as connection:
        return _meeting_details(connection, meeting_id)


@router.get("/{meeting_id}/transcript")
def get_meeting_transcript(meeting_id: int) -> dict:
    """Return the transcript, recording metadata, and current processing status."""
    with get_connection() as connection:
        row = connection.execute(
            """SELECT id, title, meeting_date, language, transcript, audio_filename, audio_path,
                      audio_content_type, audio_size_bytes, recording_duration_seconds,
                      audio_duration_seconds,
                      audio_signal_detected, audio_track_count, audio_track_state,
                      transcription_response_length, processing_status, processing_error
               FROM meetings WHERE id = ?""",
            (meeting_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Meeting not found.")
        result = dict(row)
        result["audio_available"] = bool(result.pop("audio_path") and _recording_path(row["audio_path"]).is_file())
        return result


@router.get("/{meeting_id}/audio")
def get_meeting_audio(meeting_id: int) -> FileResponse:
    """Stream the exact retained audio file for playback in the meeting details."""
    with get_connection() as connection:
        row = connection.execute(
            "SELECT audio_path, audio_content_type, audio_size_bytes, audio_sha256 FROM meetings WHERE id = ?",
            (meeting_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Meeting not found.")
        if not row["audio_path"]:
            raise HTTPException(status_code=404, detail="No retained audio is available for this meeting.")
        audio_path = _recording_path(row["audio_path"])
        if not audio_path.is_file():
            raise HTTPException(status_code=410, detail="The retained recording file is missing.")
        if (
            audio_path.stat().st_size != row["audio_size_bytes"]
            or _file_sha256(audio_path) != row["audio_sha256"]
        ):
            raise HTTPException(status_code=500, detail="The retained recording failed its integrity check and cannot be played.")
        media_type = row["audio_content_type"] or "application/octet-stream"
    return FileResponse(
        audio_path,
        media_type=media_type,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/{meeting_id}/mom")
def get_meeting_mom(meeting_id: int) -> dict:
    """Return the generated MoM and its associated tasks."""
    with get_connection() as connection:
        meeting = _meeting_details(connection, meeting_id)
        if not meeting["analysis_source"]:
            raise HTTPException(status_code=409, detail="This meeting has not been analyzed yet.")
        return meeting


@router.get("/{meeting_id}")
def get_meeting(meeting_id: int) -> dict:
    """Return a meeting with transcript, MoM, and tasks."""
    with get_connection() as connection:
        return _meeting_details(connection, meeting_id)


@router.delete("/{meeting_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_meeting(meeting_id: int) -> None:
    """Delete a meeting, its tasks, and its retained recording."""
    audio_path = None
    with get_connection() as connection:
        row = connection.execute(
            "SELECT audio_path FROM meetings WHERE id = ?", (meeting_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Meeting not found.")
        cursor = connection.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))
        if cursor.rowcount and row["audio_path"]:
            audio_path = _recording_path(row["audio_path"])
    if audio_path:
        audio_path.unlink(missing_ok=True)
