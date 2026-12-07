CREATE TABLE IF NOT EXISTS meetings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    meeting_date TEXT NOT NULL,
    participants_json TEXT NOT NULL DEFAULT '[]',
    language TEXT NOT NULL DEFAULT 'en',
    transcript TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    key_points_json TEXT NOT NULL DEFAULT '[]',
    decisions_json TEXT NOT NULL DEFAULT '[]',
    analysis_source TEXT NOT NULL DEFAULT '',
    audio_filename TEXT NOT NULL DEFAULT '',
    audio_content_type TEXT NOT NULL DEFAULT '',
    audio_size_bytes INTEGER NOT NULL DEFAULT 0,
    audio_sha256 TEXT NOT NULL DEFAULT '',
    audio_path TEXT NOT NULL DEFAULT '',
    audio_signal_detected INTEGER NOT NULL DEFAULT 0,
    audio_track_count INTEGER NOT NULL DEFAULT 0,
    audio_track_state TEXT NOT NULL DEFAULT 'unknown',
    recording_duration_seconds REAL NOT NULL DEFAULT 0,
    audio_duration_seconds REAL NOT NULL DEFAULT 0,
    transcription_response_length INTEGER NOT NULL DEFAULT 0,
    processing_status TEXT NOT NULL DEFAULT 'created',
    processing_error TEXT NOT NULL DEFAULT '',
    client_request_id TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    task TEXT NOT NULL,
    assigned_to TEXT NOT NULL DEFAULT 'Unassigned',
    deadline TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Pending' CHECK (status IN ('Pending', 'Completed')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_tasks_meeting_id ON tasks(meeting_id);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
