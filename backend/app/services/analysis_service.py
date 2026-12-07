"""Transcript analysis using Groq when configured, with a transparent local fallback."""

import json
import logging
import re
from typing import Any

from fastapi import HTTPException
from groq import APIConnectionError, APIStatusError, Groq

from app.config import GROQ_BASE_URL, GROQ_LLM_MODEL, get_groq_api_key

logger = logging.getLogger(__name__)

OUTPUT_FIELDS = {"summary", "key_points", "decisions", "action_items"}
ACTION_CUES = (
    "will ", "should ", "must ", "need to ", "action item", "follow up",
    "assign", "complete", "prepare", "send ", "review ", "submit ",
    "करना है", "करनी है", "करने हैं", "करेंगे", "जिम्मेदारी", "भेजें", "तैयार करें", "पूरा करें",
    "करायचे", "करणार", "जबाबदारी", "पाठवा", "तयार करा", "पूर्ण करा",
)
DECISION_CUES = (
    "decided", "decision", "agreed", "approved", "finalized", "will proceed",
    "निर्णय", "तय किया", "सहमति", "मंजूर", "निश्चित",
)
DEADLINE_PATTERN = re.compile(
    r"\b(?:by|before|due(?:\s+on)?|deadline(?:\s+is)?)\s+"
    r"((?:\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?)|"
    r"(?:today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"(?:\d{1,2}\s+[a-zA-Z]+(?:\s+\d{4})?))\b",
    re.IGNORECASE,
)
ASSIGNEE_PATTERN = re.compile(
    r"\b(?:assigned to|owner|responsible to|responsibility of)\s+"
    r"([A-Z][\w.-]*(?:\s+[A-Z][\w.-]*){0,2})"
)
LEADING_ASSIGNEE_PATTERN = re.compile(r"^([A-Z][a-z]+)\s+(?:will|should|must|needs? to)\b")
HINDI_ASSIGNEE_PATTERN = re.compile(r"^([\u0900-\u097f]{2,})\s+को\s+.+(?:करना है|करनी है|करने हैं|भेजें|तैयार करें)")


def _sentences(transcript: str) -> list[str]:
    return [part.strip(" \t-•") for part in re.split(r"(?<=[.!?।])\s+|\n+", transcript) if part.strip()]


def _valid_result(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict) or not OUTPUT_FIELDS.issubset(data):
        raise ValueError("The analyzer response is missing required fields.")
    for key in ("key_points", "decisions", "action_items"):
        if not isinstance(data[key], list):
            raise ValueError(f"The analyzer field '{key}' must be a list.")
    if not isinstance(data["summary"], str) or not data["summary"].strip():
        raise ValueError("The analyzer summary must contain text.")

    for key in ("key_points", "decisions"):
        if any(not isinstance(point, str) or not point.strip() for point in data[key]):
            raise ValueError(f"The analyzer field '{key}' contains an invalid entry.")

    actions: list[dict[str, str]] = []
    for item in data["action_items"]:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("task"), str)
            or not item["task"].strip()
            or not isinstance(item.get("assigned_to", ""), str)
            or not isinstance(item.get("deadline", ""), str)
        ):
            raise ValueError("The analyzer returned an invalid action item.")
        actions.append({
            "task": item["task"].strip(),
            "assigned_to": item.get("assigned_to", "").strip() or "Unassigned",
            "deadline": item.get("deadline", "").strip(),
        })
    return {
        "summary": data["summary"].strip(),
        "key_points": [point.strip() for point in data["key_points"]],
        "decisions": [point.strip() for point in data["decisions"]],
        "action_items": actions,
    }


def _analyze_with_groq(transcript: str, language: str) -> dict[str, Any]:
    api_key = get_groq_api_key()
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="Groq MoM generation is not configured. Set GROQ_API_KEY in backend/.env and restart the API.",
        )

    prompt = (
        "Analyze this meeting transcript and return only valid JSON with keys: summary (string), "
        "key_points (string array), decisions (string array), action_items (array of objects with "
        "task, assigned_to, deadline). Preserve the transcript language. Include only discussion "
        "points, decisions, and actions directly supported by the transcript. Do not infer or invent "
        "commitments, people, due dates, or decisions. Use empty strings for unknown assignees or "
        "deadlines. Keep the summary concise and meaningful. "
        f"Selected language: {language}. Transcript:\n{transcript}"
    )
    client = Groq(
        api_key=api_key,
        base_url=GROQ_BASE_URL.removesuffix("/openai/v1"),
        timeout=90,
        max_retries=0,
    )
    try:
        response = client.chat.completions.create(
            model=GROQ_LLM_MODEL,
            messages=[
                {
                    "role": "system",
                    "content": "You create faithful, evidence-based meeting minutes. Return a JSON object only.",
                },
                {"role": "user", "content": prompt},
            ],
            response_format={"type": "json_object"},
            temperature=0.1,
        )
        content = response.choices[0].message.content
        if not content:
            raise ValueError("Groq returned an empty MoM response.")
        return _valid_result(json.loads(content))
    except APIStatusError as error:
        status_code = error.status_code
        if status_code == 401:
            detail = "Groq MoM generation failed with HTTP 401: the API key is invalid, missing, or revoked. Verify GROQ_API_KEY in backend/.env."
        elif status_code == 403:
            detail = "Groq MoM generation failed with HTTP 403: access or permission denied. Check the key's organization/project permissions and model access."
        elif status_code == 404:
            detail = f"Groq MoM generation failed with HTTP 404. Verify GROQ_LLM_MODEL ({GROQ_LLM_MODEL}) is available to this account."
        elif status_code == 429:
            detail = "Groq MoM generation failed with HTTP 429: request rate limit or account quota reached. Review Groq usage and billing."
        elif status_code >= 500:
            detail = f"Groq MoM generation failed with HTTP {status_code}: the provider is temporarily unavailable."
        else:
            detail = f"Groq MoM generation failed with HTTP {status_code}. The transcript is preserved; retry MoM generation."
        logger.warning("Groq MoM generation failed: HTTP %s", status_code)
        raise HTTPException(status_code=502, detail=detail) from error
    except APIConnectionError as error:
        logger.warning("Groq MoM generation connection failed: %s", type(error).__name__)
        raise HTTPException(
            status_code=502,
            detail="Could not reach Groq MoM generation. The transcript is preserved; check the network and retry.",
        ) from error
    except (IndexError, TypeError, json.JSONDecodeError, ValueError) as error:
        logger.warning("Groq returned an invalid MoM response: %s", type(error).__name__)
        raise HTTPException(
            status_code=502,
            detail="Groq returned an invalid or incomplete MoM response. The transcript is preserved; retry MoM generation.",
        ) from error
    finally:
        client.close()


def _analyze_locally(transcript: str, language: str) -> dict[str, Any]:
    sentences = _sentences(transcript)
    if not sentences:
        raise HTTPException(status_code=422, detail="Transcript must contain readable text.")

    key_points = sentences[:6]
    decisions = [
        sentence for sentence in sentences
        if any(cue in sentence.casefold() for cue in DECISION_CUES)
    ][:8]

    action_items = []
    for sentence in sentences:
        lowered = sentence.casefold()
        if not any(cue in lowered for cue in ACTION_CUES):
            continue
        deadline_match = DEADLINE_PATTERN.search(sentence)
        assignee_match = (
            ASSIGNEE_PATTERN.search(sentence)
            or LEADING_ASSIGNEE_PATTERN.search(sentence)
            or HINDI_ASSIGNEE_PATTERN.search(sentence)
        )
        action_items.append({
            "task": sentence,
            "assigned_to": assignee_match.group(1).strip() if assignee_match else "Unassigned",
            "deadline": deadline_match.group(1).strip() if deadline_match else "",
        })

    summary = " ".join(sentences[:3])
    return _valid_result({
        "summary": summary,
        "key_points": key_points,
        "decisions": decisions,
        "action_items": action_items,
    })


def analyze_transcript(transcript: str, language: str) -> tuple[dict[str, Any], str]:
    """Return validated analysis and the honest source label."""
    if not transcript.strip():
        raise HTTPException(status_code=422, detail="Transcript cannot be empty.")
    if get_groq_api_key():
        return _analyze_with_groq(transcript, language), "groq"
    return _analyze_locally(transcript, language), "rule_based"
