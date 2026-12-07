# Meet2Act API

All application endpoints are under `/api`. Interactive API documentation is available at `/docs`.

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/api/health` | Check backend availability |
| GET | `/api/meetings` | List meeting history and action-item counts |
| POST | `/api/meetings` | Save title, date, participants, language, and transcript |
| GET | `/api/meetings/{id}` | Get a meeting, transcript, MoM, and tasks |
| GET | `/api/meetings/{id}/audio` | Play the exact retained audio file |
| DELETE | `/api/meetings/{id}` | Delete a meeting and its tasks |
| POST | `/api/meetings/{id}/process` | Analyze transcript and persist MoM and tasks |
| POST | `/api/meetings/{id}/audio` | Upload a browser recording; Whisper transcription runs in the background |
| POST | `/api/meetings/{id}/transcribe` | Alias for the audio upload/transcription endpoint |
| GET | `/api/meetings/{id}/transcript` | Read transcript, duration, audio metadata, and processing state/error |
| GET | `/api/meetings/{id}/mom` | Get generated minutes |
| GET | `/api/tasks` | List all tasks with meeting context |
| PATCH | `/api/tasks/{id}` | Set status to `Pending` or `Completed` |
| DELETE | `/api/tasks/{id}` | Delete an action item |

Meeting creation accepts a JSON `participants` array and `language` of `en`, `hi`, or `mr`. Clients may include a `client_request_id` to make repeated meeting-creation requests idempotent; audio upload retries reuse the same meeting rather than creating duplicates. Analysis results include `analysis_source` (`groq` or `rule_based`) so local fallback output is not presented as AI output. Groq failures are stored in `processing_error`, do not silently trigger local analysis, and can be retried against the saved transcript.

Audio upload uses multipart form fields `file`, `recording_duration_seconds`, `audio_duration_seconds`, `audio_signal_detected`, `audio_track_count`, and `audio_track_state`. Supported containers include WebM, WAV, MP3, M4A, MP4, MPEG, and OGG, up to 25 MB. The frontend decodes and validates the recording and requires the user to listen and confirm the conversation before uploading. The backend verifies the persisted file size and SHA-256; audio bytes are retained until meeting deletion and are served without conversion by `GET /api/meetings/{id}/audio`. `transcription_response_length` is the character count of Groq's returned transcript text. For recordings at least 30 seconds long, fewer than six words is treated as a suspiciously sparse transcription: the transcript is retained as a draft, `processing_status` is `transcription_failed`, and MoM generation is not started. The backend returns `202 Accepted`; poll the transcript endpoint until its `processing_status` is `completed`, `transcription_failed`, or `analysis_failed`. Transcription uses Groq Whisper (`whisper-large-v3-turbo`) and MoM generation uses the Groq chat model configured by `GROQ_LLM_MODEL`. After a transcript is saved, `/process` can retry MoM generation without uploading or transcribing again.
