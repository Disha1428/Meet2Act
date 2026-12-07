"""Groq Whisper transcription client for browser-recorded meeting audio."""

import asyncio
import logging
import re

from fastapi import HTTPException
from groq import APIConnectionError, APIStatusError, Groq

from app.config import GROQ_BASE_URL, GROQ_TRANSCRIPTION_MODEL, get_groq_api_key

logger = logging.getLogger(__name__)


def _safe_provider_error(error: APIStatusError, api_key: str) -> tuple[str, str]:
    """Extract a short Groq error description while redacting credential-like text."""
    error_data = error.body if isinstance(error.body, dict) else {}
    nested_error = error_data.get("error", error_data)
    if isinstance(nested_error, dict):
        message = str(nested_error.get("message", error.message))
        code = str(nested_error.get("code", ""))
    else:
        message, code = str(nested_error or error.message), ""

    message = message.replace(api_key, "[redacted]")
    message = re.sub(r"(?i)gsk_[A-Za-z0-9_-]+|sk-[A-Za-z0-9_-]{12,}", "[redacted]", message)
    message = re.sub(r"(?i)Bearer\s+\S+", "Bearer [redacted]", message)
    message = " ".join(message.split())[:300]
    code = re.sub(r"[^A-Za-z0-9_.-]", "", code)[:80]
    logger.warning(
        "Groq transcription failed: HTTP %s; provider_code=%s; message=%s",
        error.status_code,
        code or "unspecified",
        message or "no structured provider message",
    )
    return code, message


def _whisper_request(audio: bytes, filename: str, content_type: str, language: str) -> str:
    api_key = get_groq_api_key()
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="Audio transcription is not configured. Set GROQ_API_KEY in backend/.env and restart the API. No transcript was generated.",
        )

    safe_filename = re.sub(r"[^A-Za-z0-9._-]", "_", filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1])
    # The Groq SDK appends /openai/v1 to its base URL automatically.
    sdk_base_url = GROQ_BASE_URL.removesuffix("/openai/v1")
    client = Groq(api_key=api_key, base_url=sdk_base_url, timeout=180, max_retries=0)
    try:
        response = client.audio.transcriptions.create(
            file=(safe_filename, audio, content_type),
            model=GROQ_TRANSCRIPTION_MODEL,
            language=language,
            response_format="json",
        )
        transcript = response.text.strip()
        if not transcript or not any(character.isalnum() for character in transcript):
            raise HTTPException(
                status_code=422,
                detail="Groq did not return recognizable spoken text. Check that the recording contains audible speech.",
            )
        return transcript
    except APIStatusError as error:
        provider_code, provider_message = _safe_provider_error(error, api_key)
        provider_suffix = f" Provider message: {provider_message}" if provider_message else ""
        status_code = error.status_code
        if status_code == 401:
            detail = "Groq returned HTTP 401: the API key is invalid, missing, or revoked. Verify GROQ_API_KEY in backend/.env." + provider_suffix
        elif status_code == 403:
            detail = "Groq returned HTTP 403: access or permission denied. Check the key's organization/project permissions and model access." + provider_suffix
        elif status_code == 404:
            detail = "Groq returned HTTP 404: verify the transcription endpoint and model name." + provider_suffix
        elif status_code == 429:
            quota_error = provider_code == "insufficient_quota" or any(
                marker in provider_message.casefold() for marker in ("quota", "credits", "billing")
            )
            if quota_error:
                detail = "Groq returned HTTP 429: account quota or credits are exhausted. Review Groq usage and billing." + provider_suffix
            else:
                detail = "Groq returned HTTP 429: request rate limit reached. Wait briefly and retry." + provider_suffix
        elif status_code == 413:
            detail = "Groq returned HTTP 413: the audio is too large for the provider. Record a shorter segment." + provider_suffix
        elif status_code == 400:
            detail = "Groq returned HTTP 400: the audio or request format was rejected. Verify the media type and model." + provider_suffix
        elif status_code >= 500:
            detail = f"Groq returned HTTP {status_code}: transcription is temporarily unavailable. The uploaded audio is preserved; retry shortly." + provider_suffix
        else:
            detail = f"Groq returned HTTP {status_code}. The uploaded audio is preserved for retry." + provider_suffix
        raise HTTPException(status_code=502, detail=detail) from error
    except APIConnectionError as error:
        logger.warning("Groq transcription connection failed: %s", type(error).__name__)
        raise HTTPException(
            status_code=502,
            detail="Could not reach Groq transcription. The uploaded audio is preserved; check the network and retry.",
        ) from error
    finally:
        client.close()


async def transcribe_audio(audio: bytes, filename: str, content_type: str, language: str) -> str:
    """Transcribe audio without blocking the FastAPI event loop."""
    return await asyncio.to_thread(_whisper_request, audio, filename, content_type, language)
