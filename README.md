# Meet2Act

Meet2Act turns meeting transcripts into structured minutes, decisions, and trackable action items. It supports manually supplied transcripts and browser-captured Google Meet tab audio, with English, Hindi, and Whisper-supported Marathi transcription.

## Run on Windows

Use Python 3.10-3.13 and Node.js 20.19+ or 22.12+.

Install the backend dependencies from the project root:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
Copy-Item .env.example backend\.env
```

Open one PowerShell terminal for the backend:

```powershell
Set-Location backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

Open a second terminal for the frontend:

```powershell
Set-Location frontend
npm install
npm run dev
```

Open http://localhost:5173. SQLite tables and the local database file are created automatically at `backend/data/meet2act.sqlite3`.

## AI configuration

Live audio transcription and AI-generated MoM both use Groq. Add `GROQ_API_KEY` to `backend/.env`; transcription uses `whisper-large-v3-turbo`, while `GROQ_LLM_MODEL` configures the chat model (default `qwen/qwen3.8-27b`). Both use `https://api.groq.com/openai/v1`. The key stays on the backend. If the key is not configured, manual transcript analysis uses the clearly labeled local rule-based fallback; provider errors are reported and do not silently fall back.

## Try the workflow

1. Select **Create meeting** and click **Load sample** (or paste/upload a `.txt` transcript).
2. Enter a meeting title, date, participants, and language, then generate the MoM.
3. Review discussion points, decisions, responsibilities, and deadlines.
4. Download the MoM as a text file; update or remove tasks from **Action items**.
5. Reopen saved meetings from **Meetings**.

For live audio, open Google Meet in a separate Chrome tab, select **Live Meeting**, enter the title/participants/language, then click **Start recording**. Meet2Act requests `getDisplayMedia({ video: true, audio: true })`; in Chrome's share dialog select the Meet tab and enable **Share tab audio**. MediaRecorder records only the live audio tracks from that selected tab; it does not use a microphone fallback. Before upload, the completed recording is decoded and checked for valid media data and duration, then played locally. A recording with less than 10% measurable non-silent audio is blocked as too sparse. You must listen to the complete recording and confirm you can hear the actual meeting conversation; the energy meter and decoded signal levels do not prove speech. Silent, undecodable, sparse, or timer-mismatched recordings are blocked from upload. Only the Chrome share picker can grant tab audio. Clips shorter than three seconds are rejected and clips under ten seconds are flagged. A recording at least 30 seconds long that yields fewer than six transcript words is held as **Transcription needs review**; it is not sent to MoM until transcription is retried successfully. Meeting details include playback of the exact retained audio file, its decoded duration, file size, track count/state, and Groq response-text length. Recordings stay available until their meeting is deleted. Use localhost in Chrome; browser display capture requires a secure context. Recordings are limited to 25 MB (long meetings should be split manually).

## Verify

```powershell
Set-Location backend
..\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Frontend checks:

```powershell
Set-Location frontend
npm run lint
npm run build
```

API docs: http://localhost:8000/docs · Health: http://localhost:8000/api/health

Meeting transcripts and generated results are stored locally in SQLite. Live recording captures only audio shared by the user from a Chrome tab; Meet2Act does not join or control Google Meet.
