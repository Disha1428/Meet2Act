"""End-to-end tests for the local transcript-to-MoM workflow."""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient
from groq import APIStatusError, Groq

from app.database import database
from app.config import GROQ_LLM_MODEL
from app.main import app
from app.services.analysis_service import analyze_transcript
from app.services.transcription_service import _whisper_request


def groq_status_error(status_code: int, message: str, code: str = "") -> APIStatusError:
    body = {"error": {"message": message, "code": code}}
    response = httpx.Response(
        status_code,
        request=httpx.Request("POST", "https://api.groq.com/openai/v1/audio/transcriptions"),
        json=body,
    )
    return APIStatusError("Groq test response", response=response, body=body)


class MeetingWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_override = patch.object(database, "DB_PATH", Path(self.temp_dir.name) / "test.sqlite3")
        self.db_override.start()
        self.key_override = patch.dict(os.environ, {"GROQ_API_KEY": ""})
        self.key_override.start()
        self.client = TestClient(app)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self.key_override.stop()
        self.db_override.stop()
        self.temp_dir.cleanup()

    def test_create_analyze_revisit_complete_and_delete_meeting(self) -> None:
        self.assertEqual(self.client.get("/api/health").status_code, 200)
        created = self.client.post("/api/meetings", json={
            "title": "Prototype review",
            "meeting_date": "2026-12-07",
            "participants": ["Ravi", "Maya"],
            "language": "en",
            "transcript": (
                "The team decided to approve the prototype. "
                "Ravi will prepare the report by 12/20/2026."
            ),
        })
        self.assertEqual(created.status_code, 201, created.text)
        meeting_id = created.json()["id"]

        processed = self.client.post(f"/api/meetings/{meeting_id}/process")
        self.assertEqual(processed.status_code, 200, processed.text)
        meeting = processed.json()
        self.assertEqual(meeting["analysis_source"], "rule_based")
        self.assertIn("decided", meeting["decisions"][0])
        self.assertEqual(meeting["tasks"][0]["assigned_to"], "Ravi")
        self.assertEqual(meeting["tasks"][0]["deadline"], "12/20/2026")

        self.assertEqual(self.client.get(f"/api/meetings/{meeting_id}/mom").status_code, 200)
        history = self.client.get("/api/meetings").json()
        self.assertEqual(history[0]["id"], meeting_id)
        task_id = meeting["tasks"][0]["id"]
        updated = self.client.patch(f"/api/tasks/{task_id}", json={"status": "Completed"})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["status"], "Completed")
        self.assertEqual(self.client.get("/api/tasks").json()[0]["status"], "Completed")

        self.assertEqual(self.client.delete(f"/api/meetings/{meeting_id}").status_code, 204)
        self.assertEqual(self.client.get(f"/api/meetings/{meeting_id}").status_code, 404)
        self.assertEqual(self.client.get("/api/tasks").json(), [])

    def test_create_meeting_retry_reuses_client_request_id(self) -> None:
        payload = {
            "title": "Retry-safe audio upload",
            "meeting_date": "2026-12-07",
            "participants": [],
            "language": "en",
            "transcript": "",
            "client_request_id": "19c0e0cb-78ed-4dbf-8fc9-30193c3e21b0",
        }

        first = self.client.post("/api/meetings", json=payload)
        retried = self.client.post("/api/meetings", json=payload)

        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(retried.status_code, 201, retried.text)
        self.assertEqual(first.json()["id"], retried.json()["id"])
        self.assertEqual(len(self.client.get("/api/meetings").json()), 1)

    def test_hindi_transcript_is_saved_and_analyzed(self) -> None:
        created = self.client.post("/api/meetings", json={
            "title": "Hindi discussion",
            "meeting_date": "2026-12-07",
            "participants": [],
            "language": "hi",
            "transcript": "टीम ने बजट तय किया। सीमा को रिपोर्ट तैयार करनी है।",
        })
        meeting_id = created.json()["id"]
        processed = self.client.post(f"/api/meetings/{meeting_id}/process")
        self.assertEqual(processed.status_code, 200, processed.text)
        meeting = processed.json()
        self.assertEqual(meeting["analysis_source"], "rule_based")
        self.assertTrue(meeting["decisions"])
        self.assertEqual(meeting["tasks"][0]["assigned_to"], "सीमा")

    def test_deadline_is_not_mistaken_for_an_assignee(self) -> None:
        analysis, source = analyze_transcript(
            "The team should review the draft by Friday.", "en"
        )
        self.assertEqual(source, "rule_based")
        self.assertEqual(analysis["action_items"][0]["assigned_to"], "Unassigned")
        self.assertEqual(analysis["action_items"][0]["deadline"], "Friday")

    def test_audio_upload_reports_missing_whisper_key_without_faking_transcript(self) -> None:
        created = self.client.post("/api/meetings", json={
            "title": "Audio permission check",
            "meeting_date": "2026-12-07",
            "participants": [],
            "language": "en",
            "transcript": "",
        })
        meeting_id = created.json()["id"]
        response = self.client.post(
            f"/api/meetings/{meeting_id}/audio",
            files={"file": ("meeting.webm", b"r" * 20_000, "audio/webm")},
            data={"recording_duration_seconds": "42"},
        )
        self.assertEqual(response.status_code, 202, response.text)
        transcript = self.client.get(f"/api/meetings/{meeting_id}/transcript").json()
        self.assertEqual(transcript["processing_status"], "transcription_failed")
        self.assertEqual(transcript["transcript"], "")
        self.assertIn("GROQ_API_KEY", transcript["processing_error"])
        self.assertEqual(transcript["audio_filename"], "meeting.webm")
        self.assertEqual(transcript["recording_duration_seconds"], 42)

    def test_audio_upload_rejects_unsupported_and_empty_files(self) -> None:
        meeting = self.client.post("/api/meetings", json={
            "title": "Audio validation",
            "meeting_date": "2026-12-07",
            "participants": [],
            "language": "en",
            "transcript": "",
        }).json()
        unsupported = self.client.post(
            f"/api/meetings/{meeting['id']}/audio",
            files={"file": ("recording.txt", b"not audio", "text/plain")},
        )
        self.assertEqual(unsupported.status_code, 415)
        empty = self.client.post(
            f"/api/meetings/{meeting['id']}/audio",
            files={"file": ("recording.webm", b"", "audio/webm")},
        )
        self.assertEqual(empty.status_code, 422)
        short = self.client.post(
            f"/api/meetings/{meeting['id']}/audio",
            files={"file": ("recording.webm", b"non-empty audio", "audio/webm")},
            data={"recording_duration_seconds": "2.5"},
        )
        self.assertEqual(short.status_code, 422)
        self.assertIn("too short", short.json()["detail"])
        small_compressed_clip = self.client.post(
            f"/api/meetings/{meeting['id']}/audio",
            files={"file": ("recording.webm", b"x" * 3_000, "audio/webm")},
            data={"recording_duration_seconds": "8"},
        )
        self.assertEqual(small_compressed_clip.status_code, 202, small_compressed_clip.text)

    def test_whisper_rejects_non_speech_transcript_responses(self) -> None:
        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk-test-do-not-echo"}):
            with patch("app.services.transcription_service.Groq") as groq_client:
                groq_client.return_value.audio.transcriptions.create.return_value.text = "…"
                with self.assertRaises(HTTPException) as raised:
                    _whisper_request(b"audio bytes", "recording.webm", "audio/webm", "en")
        self.assertEqual(raised.exception.status_code, 422)
        self.assertIn("recognizable spoken text", raised.exception.detail)

    def test_invalid_key_error_does_not_echo_credential(self) -> None:
        test_key = "gsk-test-do-not-echo"
        provider_error = groq_status_error(401, f"Invalid credential {test_key}")
        with patch.dict(os.environ, {"GROQ_API_KEY": test_key}):
            with patch(
                "app.services.transcription_service.Groq"
            ) as groq_client:
                groq_client.return_value.audio.transcriptions.create.side_effect = provider_error
                with self.assertLogs("app.services.transcription_service", level="WARNING") as logged:
                    with self.assertRaises(HTTPException) as raised:
                        _whisper_request(b"audio bytes", "recording.webm", "audio/webm", "en")
        self.assertEqual(raised.exception.status_code, 502)
        self.assertIn("HTTP 401", raised.exception.detail)
        self.assertNotIn(test_key, raised.exception.detail)
        self.assertNotIn(test_key, "\n".join(logged.output))

    def test_groq_request_uses_required_endpoint_and_model(self) -> None:
        test_key = "gsk-test-do-not-echo"
        audio_bytes = b"meeting audio payload:" + bytes(range(256)) * 164
        captured_request = {}

        def capture_request(request: httpx.Request) -> httpx.Response:
            captured_request["url"] = str(request.url)
            captured_request["authorization"] = request.headers.get("authorization", "")
            captured_request["content_type"] = request.headers.get("content-type", "")
            captured_request["body"] = request.read()
            return httpx.Response(
                401,
                json={"error": {"message": "Unauthorized"}},
                request=request,
            )

        with patch.dict(os.environ, {"GROQ_API_KEY": test_key, "GROQ_TRANSCRIPTION_MODEL": "whisper-large-v3-turbo"}):
            with patch(
                "app.services.transcription_service.Groq"
            ) as groq_client:
                client = Groq(
                    api_key=test_key,
                    base_url="https://api.groq.com",
                    http_client=httpx.Client(transport=httpx.MockTransport(capture_request)),
                )
                groq_client.return_value = client
                with self.assertRaises(HTTPException):
                    _whisper_request(audio_bytes, "recording.webm", "audio/webm", "en")
        self.assertEqual(groq_client.call_args.kwargs["api_key"], test_key)
        self.assertEqual(groq_client.call_args.kwargs["base_url"], "https://api.groq.com")
        self.assertEqual(captured_request["url"], "https://api.groq.com/openai/v1/audio/transcriptions")
        self.assertEqual(captured_request["authorization"], f"Bearer {test_key}")
        self.assertTrue(captured_request["content_type"].startswith("multipart/form-data; boundary="))
        self.assertIn(b"whisper-large-v3-turbo", captured_request["body"])
        self.assertIn(b"filename=\"recording.webm\"", captured_request["body"])
        self.assertIn(audio_bytes, captured_request["body"])
        self.assertIn(b'name="language"\r\n\r\nen', captured_request["body"])
        self.assertIn(b'name="response_format"\r\n\r\njson', captured_request["body"])

    def test_groq_access_quota_and_temporary_errors_are_actionable(self) -> None:
        cases = {
            403: "HTTP 403: access or permission denied",
            404: "HTTP 404: verify the transcription endpoint and model",
            413: "HTTP 413: the audio is too large",
            429: "HTTP 429: request rate limit reached",
            503: "HTTP 503: transcription is temporarily unavailable",
        }
        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk-test-do-not-echo"}):
            for status_code, expected_message in cases.items():
                with self.subTest(status_code=status_code):
                    with patch(
                        "app.services.transcription_service.Groq"
                    ) as groq_client:
                        groq_client.return_value.audio.transcriptions.create.side_effect = groq_status_error(status_code, "Provider error")
                        with self.assertRaises(HTTPException) as raised:
                            _whisper_request(b"audio bytes", "recording.webm", "audio/webm", "en")
                    self.assertIn(expected_message, raised.exception.detail)

    def test_failed_audio_is_retained_and_can_be_retried(self) -> None:
        meeting = self.client.post("/api/meetings", json={
            "title": "Retry recorded audio",
            "meeting_date": "2026-12-07",
            "participants": [],
            "language": "en",
            "transcript": "",
        }).json()
        audio_bytes = b"captured tab audio bytes"
        with patch(
            "app.api.routes.meetings.transcribe_audio",
            new_callable=AsyncMock,
            side_effect=HTTPException(status_code=502, detail="Groq temporarily unavailable."),
        ):
            upload = self.client.post(
                f"/api/meetings/{meeting['id']}/audio",
                files={"file": ("retry.webm", audio_bytes, "audio/webm")},
            )
            self.assertEqual(upload.status_code, 202)
            failed = self.client.get(f"/api/meetings/{meeting['id']}/transcript").json()
            self.assertEqual(failed["processing_status"], "transcription_failed")
            self.assertTrue(failed["audio_available"])

            with database.get_connection() as connection:
                stored_path = connection.execute(
                    "SELECT audio_path FROM meetings WHERE id = ?", (meeting["id"],)
                ).fetchone()["audio_path"]
            audio_path = database.DB_PATH.parent / stored_path
            self.assertEqual(audio_path.read_bytes(), audio_bytes)

            retry = self.client.post(f"/api/meetings/{meeting['id']}/transcribe")
            self.assertEqual(retry.status_code, 202, retry.text)
            retried = self.client.get(f"/api/meetings/{meeting['id']}/transcript").json()
            self.assertEqual(retried["processing_status"], "transcription_failed")
            self.assertTrue(retried["audio_available"])
            self.assertEqual(audio_path.read_bytes(), audio_bytes)

    def test_successful_transcription_automatically_generates_mom_and_tasks(self) -> None:
        meeting = self.client.post("/api/meetings", json={
            "title": "Auto analysis after Groq",
            "meeting_date": "2026-12-07",
            "participants": ["Ravi"],
            "language": "en",
            "transcript": "",
        }).json()
        transcript = "The team decided to approve the plan. Ravi will prepare the report by Friday."
        with patch("app.api.routes.meetings.transcribe_audio", new_callable=AsyncMock, return_value=transcript):
            response = self.client.post(
                f"/api/meetings/{meeting['id']}/audio",
                files={"file": ("meeting.webm", b"x" * 30_000, "audio/webm")},
                data={"recording_duration_seconds": "18"},
            )
        self.assertEqual(response.status_code, 202, response.text)
        result = self.client.get(f"/api/meetings/{meeting['id']}").json()
        self.assertEqual(result["processing_status"], "completed")
        self.assertEqual(result["transcript"], transcript)
        self.assertEqual(result["analysis_source"], "rule_based")
        self.assertEqual(result["tasks"][0]["assigned_to"], "Ravi")
        self.assertTrue(result["audio_available"])

    def test_long_recording_with_tiny_transcript_is_not_marked_successful(self) -> None:
        meeting = self.client.post("/api/meetings", json={
            "title": "Long recording transcript review",
            "meeting_date": "2026-12-07",
            "participants": [],
            "language": "en",
            "transcript": "",
        }).json()
        audio_bytes = bytes(range(256)) * 164
        with patch(
            "app.api.routes.meetings.transcribe_audio",
            new_callable=AsyncMock,
            return_value="Thank you. Thank you.",
        ) as transcription:
            with patch("app.api.routes.meetings._analyze_and_store") as analysis:
                response = self.client.post(
                    f"/api/meetings/{meeting['id']}/audio",
                    files={"file": ("meeting.webm", audio_bytes, "audio/webm;codecs=opus")},
                    data={
                        "recording_duration_seconds": "52",
                        "audio_track_count": "1",
                        "audio_track_state": "live/enabled/unmuted",
                    },
                )
        self.assertEqual(response.status_code, 202, response.text)
        transcription.assert_awaited_once_with(
            audio_bytes, "meeting.webm", "audio/webm", "en"
        )
        analysis.assert_not_called()
        result = self.client.get(f"/api/meetings/{meeting['id']}").json()
        self.assertEqual(result["processing_status"], "transcription_failed")
        self.assertEqual(result["transcript"], "Thank you. Thank you.")
        self.assertEqual(result["transcription_response_length"], len("Thank you. Thank you."))
        self.assertIn("only 4 words", result["processing_error"])
        self.assertEqual(result["audio_track_count"], 1)
        self.assertEqual(result["audio_track_state"], "live/enabled/unmuted")
        self.assertTrue(result["audio_available"])
        playback = self.client.get(f"/api/meetings/{meeting['id']}/audio")
        self.assertEqual(playback.status_code, 200)
        self.assertEqual(playback.content, audio_bytes)
        self.assertEqual(playback.headers["content-type"], "audio/webm")

    def test_successful_audio_remains_playable_until_meeting_is_deleted(self) -> None:
        meeting = self.client.post("/api/meetings", json={
            "title": "Retained recording",
            "meeting_date": "2026-12-07",
            "participants": [],
            "language": "en",
            "transcript": "",
        }).json()
        audio_bytes = b"complete saved WebM bytes"
        transcript = "We agreed to review the plan with the team next week."
        with patch(
            "app.api.routes.meetings.transcribe_audio",
            new_callable=AsyncMock,
            return_value=transcript,
        ):
            response = self.client.post(
                f"/api/meetings/{meeting['id']}/audio",
                files={"file": ("meeting.webm", audio_bytes, "audio/webm;codecs=opus")},
                data={
                    "recording_duration_seconds": "52",
                    "audio_duration_seconds": "51.97",
                    "audio_track_count": "1",
                },
            )
        self.assertEqual(response.status_code, 202, response.text)
        result = self.client.get(f"/api/meetings/{meeting['id']}").json()
        self.assertEqual(result["processing_status"], "completed")
        self.assertEqual(result["transcription_response_length"], len(transcript))
        self.assertAlmostEqual(result["audio_duration_seconds"], 51.97)
        self.assertTrue(result["audio_available"])
        self.assertEqual(result["audio_sha256"], hashlib.sha256(audio_bytes).hexdigest())
        self.assertEqual(
            self.client.get(f"/api/meetings/{meeting['id']}/audio").content,
            audio_bytes,
        )
        self.assertEqual(self.client.delete(f"/api/meetings/{meeting['id']}").status_code, 204)
        self.assertEqual(self.client.get(f"/api/meetings/{meeting['id']}/audio").status_code, 404)

    def test_groq_llm_uses_configured_chat_endpoint_and_model(self) -> None:
        test_key = "gsk-test-do-not-echo"
        result_json = json.dumps({
            "summary": "The team approved a launch plan and assigned a report.",
            "key_points": ["Launch plan was reviewed."],
            "decisions": ["The team approved the launch plan."],
            "action_items": [{
                "task": "Prepare the report by Friday.",
                "assigned_to": "Ravi",
                "deadline": "Friday",
            }],
        })
        captured_request = {}

        def capture_request(request: httpx.Request) -> httpx.Response:
            captured_request["url"] = str(request.url)
            captured_request["authorization"] = request.headers.get("authorization", "")
            captured_request["body"] = json.loads(request.read())
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 1,
                    "model": GROQ_LLM_MODEL,
                    "choices": [{
                        "index": 0,
                        "message": {"role": "assistant", "content": result_json},
                        "finish_reason": "stop",
                    }],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                },
                request=request,
            )

        groq_client = Groq(
            api_key=test_key,
            base_url="https://api.groq.com",
            http_client=httpx.Client(transport=httpx.MockTransport(capture_request)),
        )
        with patch.dict(os.environ, {"GROQ_API_KEY": test_key}):
            with patch("app.services.analysis_service.Groq", return_value=groq_client):
                result, source = analyze_transcript(
                    "The team approved the launch plan. Ravi will prepare the report by Friday.",
                    "en",
                )

        self.assertEqual(source, "groq")
        self.assertIn("approved", result["decisions"][0])
        self.assertEqual(result["action_items"][0]["assigned_to"], "Ravi")
        self.assertEqual(captured_request["url"], "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(captured_request["authorization"], f"Bearer {test_key}")
        self.assertEqual(captured_request["body"]["model"], GROQ_LLM_MODEL)
        self.assertEqual(captured_request["body"]["response_format"], {"type": "json_object"})

    def test_groq_failure_does_not_silently_fall_back_to_local_rules(self) -> None:
        test_key = "gsk-test-do-not-echo"
        failure = groq_status_error(429, f"Provider error with {test_key}")
        with patch.dict(os.environ, {"GROQ_API_KEY": test_key}):
            with patch("app.services.analysis_service.Groq") as groq_client:
                groq_client.return_value.chat.completions.create.side_effect = failure
                with self.assertLogs("app.services.analysis_service", level="WARNING") as logged:
                    with self.assertRaises(HTTPException) as raised:
                        analyze_transcript("The team reviewed the plan.", "en")
        self.assertIn("HTTP 429", raised.exception.detail)
        self.assertNotIn(test_key, raised.exception.detail)
        self.assertNotIn(test_key, "\n".join(logged.output))

    def test_complete_groq_audio_pipeline_persists_structured_mom_and_dashboard_rows(self) -> None:
        meeting = self.client.post("/api/meetings", json={
            "title": "Quarterly planning",
            "meeting_date": "2026-12-07",
            "participants": ["Ravi", "Maya"],
            "language": "en",
            "transcript": "",
        }).json()
        transcript = (
            "The team agreed to launch the pilot next month. "
            "Maya will prepare the rollout plan by Friday. "
            "Ravi will confirm the budget."
        )
        mom = {
            "summary": "The team agreed to launch a pilot next month. Maya owns the rollout plan; Ravi will confirm the budget.",
            "key_points": ["Pilot launch is planned for next month.", "Budget confirmation is outstanding."],
            "decisions": ["The team agreed to launch the pilot next month."],
            "action_items": [
                {"task": "Prepare the rollout plan.", "assigned_to": "Maya", "deadline": "Friday"},
                {"task": "Confirm the budget.", "assigned_to": "Ravi", "deadline": ""},
            ],
        }
        fake_groq_client = Mock()
        fake_groq_client.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(mom)))]
        )
        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk-test-do-not-echo"}):
            with patch(
                "app.api.routes.meetings.transcribe_audio",
                new_callable=AsyncMock,
                return_value=transcript,
            ) as transcription:
                with patch("app.services.analysis_service.Groq", return_value=fake_groq_client):
                    response = self.client.post(
                        f"/api/meetings/{meeting['id']}/audio",
                        files={"file": ("meeting.webm", b"x" * 30_000, "audio/webm")},
                        data={"recording_duration_seconds": "28"},
                    )

        self.assertEqual(response.status_code, 202, response.text)
        transcription.assert_awaited_once()
        result = self.client.get(f"/api/meetings/{meeting['id']}").json()
        self.assertEqual(result["processing_status"], "completed")
        self.assertEqual(result["transcript"], transcript)
        self.assertEqual(result["analysis_source"], "groq")
        self.assertIn("launch a pilot", result["summary"])
        self.assertEqual(len(result["key_points"]), 2)
        self.assertEqual(result["tasks"][0]["assigned_to"], "Maya")
        self.assertEqual(result["tasks"][0]["deadline"], "Friday")
        self.assertEqual(result["tasks"][1]["deadline"], "")
        self.assertEqual(self.client.get("/api/meetings").json()[0]["id"], meeting["id"])
        self.assertEqual(len(self.client.get("/api/tasks").json()), 2)

    def test_short_valid_transcript_is_analyzed_and_unconfirmed_audio_is_retained(self) -> None:
        meeting = self.client.post("/api/meetings", json={
            "title": "Short transcript review",
            "meeting_date": "2026-12-07",
            "participants": [],
            "language": "en",
            "transcript": "",
        }).json()
        with patch(
            "app.api.routes.meetings.transcribe_audio",
            new_callable=AsyncMock,
            return_value="Thank you.",
        ):
            with patch.dict(os.environ, {"GROQ_API_KEY": ""}):
                uploaded = self.client.post(
                    f"/api/meetings/{meeting['id']}/audio",
                    files={"file": ("meeting.webm", b"x" * 4_000, "audio/webm")},
                    data={
                        "recording_duration_seconds": "8",
                        "audio_signal_detected": "false",
                    },
                )

        self.assertEqual(uploaded.status_code, 202, uploaded.text)
        saved = self.client.get(f"/api/meetings/{meeting['id']}").json()
        self.assertEqual(saved["transcript"], "Thank you.")
        self.assertEqual(saved["processing_status"], "completed")
        self.assertEqual(saved["processing_error"], "")
        self.assertEqual(saved["analysis_source"], "rule_based")
        self.assertTrue(saved["summary"])
        self.assertFalse(saved["audio_signal_detected"])
        self.assertTrue(saved["audio_available"])

    def test_database_migration_clears_legacy_audio_meter_warning(self) -> None:
        meeting = self.client.post("/api/meetings", json={
            "title": "Legacy meter warning",
            "meeting_date": "2026-12-07",
            "participants": [],
            "language": "en",
            "transcript": "Thank you.",
        }).json()
        with database.get_connection() as connection:
            connection.execute(
                "UPDATE meetings SET processing_error = ? WHERE id = ?",
                (
                    "The browser audio meter did not detect a clear signal. The recording is retained.",
                    meeting["id"],
                ),
            )

        database.initialize_database()

        refreshed = self.client.get(f"/api/meetings/{meeting['id']}").json()
        self.assertEqual(refreshed["processing_error"], "")

    def test_analysis_retry_reuses_transcript_and_saved_audio(self) -> None:
        meeting = self.client.post("/api/meetings", json={
            "title": "Retry MoM only",
            "meeting_date": "2026-12-07",
            "participants": [],
            "language": "en",
            "transcript": "",
        }).json()
        transcript = "The team decided to proceed. Maya will send the notes by Friday."
        mom = {
            "summary": "The team decided to proceed. Maya will send the notes by Friday.",
            "key_points": ["The team will proceed."],
            "decisions": ["The team decided to proceed."],
            "action_items": [{"task": "Send the notes.", "assigned_to": "Maya", "deadline": "Friday"}],
        }
        fake_groq_client = Mock()
        fake_groq_client.chat.completions.create.side_effect = [
            groq_status_error(429, "Rate limit"),
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(mom)))]),
        ]
        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk-test-do-not-echo"}):
            with patch(
                "app.api.routes.meetings.transcribe_audio",
                new_callable=AsyncMock,
                return_value=transcript,
            ) as transcription:
                with patch("app.services.analysis_service.Groq", return_value=fake_groq_client):
                    upload = self.client.post(
                        f"/api/meetings/{meeting['id']}/audio",
                        files={"file": ("retry.webm", b"x" * 12_000, "audio/webm")},
                        data={"recording_duration_seconds": "20"},
                    )
                    self.assertEqual(upload.status_code, 202, upload.text)
                    failed = self.client.get(f"/api/meetings/{meeting['id']}").json()
                    self.assertEqual(failed["processing_status"], "analysis_failed")
                    self.assertTrue(failed["audio_available"])
                    self.assertIn("HTTP 429", failed["processing_error"])

                    retried = self.client.post(f"/api/meetings/{meeting['id']}/process")

        self.assertEqual(retried.status_code, 200, retried.text)
        self.assertEqual(retried.json()["id"], meeting["id"])
        self.assertEqual(retried.json()["analysis_source"], "groq")
        self.assertEqual(retried.json()["transcript"], transcript)
        transcription.assert_awaited_once()
        self.assertTrue(retried.json()["audio_available"])

if __name__ == "__main__":
    unittest.main()
