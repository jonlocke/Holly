from flask import Flask, render_template, request, Response, jsonify, session, make_response, g
from ollama import Client
import base64
import json
import logging
import os
from pathlib import Path
import queue
import secrets
import shutil
import subprocess  # nosec B404 - subprocess is required for git clone; calls are constrained and validated.
import tempfile
import threading
import time
import ipaddress
import re
import socket
import uuid
from datetime import datetime, timedelta
import xml.etree.ElementTree as ET
from urllib.parse import urlparse, urlencode
from urllib import request as urllib_request
from urllib import error as urllib_error
from typing import Any, Callable
from zoneinfo import ZoneInfo

from werkzeug.middleware.proxy_fix import ProxyFix
from math import sqrt, isfinite

from identity_store import IdentityStore
from plugin_system import PLUGIN_API_VERSION, PluginManager

app = Flask(__name__)
# Honor reverse-proxy headers (X-Forwarded-Proto, X-Forwarded-Prefix, etc.)
# so url_for() generates prefix-aware routes when mounted under /test.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
_configured_secret = os.environ.get("FLASK_SECRET_KEY", "").strip()
app.secret_key = _configured_secret or secrets.token_hex(32)

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

if not _configured_secret:
    logger.warning(
        "FLASK_SECRET_KEY is not set; using a random in-memory secret. "
        "If you run multiple workers or restart often, Flask sessions will rotate and appear as new sessions."
    )

DEFAULT_LOCAL_OLLAMA_API_BASE = "http://localhost:11434"
DEFAULT_LOCAL_OLLAMA_MODEL = "qwen3:4b-16k"
DEFAULT_LOCAL_OLLAMA_EMBED_MODEL = "nomic-embed-text"
ALLOWED_OUTBOUND_SCHEMES = {"http", "https"}
ALLOWED_GIT_URL_SCHEMES = {"http", "https"}
HOSTNAME_PATTERN = re.compile(r"^(?=.{1,253}$)(?!-)[a-zA-Z0-9.-]+(?<!-)$")
GIT_EXECUTABLE = shutil.which("git")
PROMPTS_DIR = Path(__file__).with_name("prompts")
TOOL_SELECTION_PROMPT_PATH = PROMPTS_DIR / "tool_selection_prompt.txt"
TOOL_RESULT_PROMPT_PATH = PROMPTS_DIR / "tool_result_prompt.txt"


# Holly persona (Jon, 14 Dec 2026): warmer Holly who knows a little about Jon and
# does not volunteer "just an AI" disclaimers. Placed in front of the user turn
# (a leading system message was ignored by the backend model in testing).
# Looked up in order: HOLLY_PERSONA_PATH, prompts/holly_persona.txt beside main.py
# (in the image once rebuilt), then holly_persona.txt in the /data volume.
def _holly_persona_candidates() -> list[Path]:
    paths: list[Path] = []
    env_path = os.environ.get("HOLLY_PERSONA_PATH", "").strip()
    if env_path:
        paths.append(Path(env_path))
    paths.append(PROMPTS_DIR / "holly_persona.txt")
    paths.append(Path(HOLLY_PERSONA_PATH_DATA))
    return paths


HOLLY_PERSONA_PATH_DATA = "/data/holly_persona.txt"
_HOLLY_PERSONA_CACHE: dict[str, Any] = {"key": None, "text": ""}


def _holly_persona_text() -> str:
    """Return the persona text from the first readable candidate, re-reading on change."""
    for path in _holly_persona_candidates():
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        key = (str(path), mtime)
        if _HOLLY_PERSONA_CACHE["key"] != key:
            try:
                _HOLLY_PERSONA_CACHE["text"] = path.read_text(encoding="utf-8").strip()
                _HOLLY_PERSONA_CACHE["key"] = key
            except OSError:
                continue
        return str(_HOLLY_PERSONA_CACHE["text"] or "")
    return ""


def _holly_chat_messages(prompt: str, persona: bool = True) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []
    if persona:
        text = _holly_persona_text()
        if text:
            prompt = (
                text
                + "\n\nNow reply in character as Holly to this message from the user:\n"
                + prompt
            )
    messages.append({"role": "user", "content": prompt})
    return messages


def _strip_wrapping_quotes(value: str) -> str:
    cleaned = (value or "").strip()
    quote_pairs = {('"', '"'), ("'", "'")}
    while len(cleaned) >= 2 and (cleaned[0], cleaned[-1]) in quote_pairs:
        cleaned = cleaned[1:-1].strip()
    return cleaned


def is_local_development() -> bool:
    env = os.environ.get("APP_ENV") or os.environ.get("FLASK_ENV") or ""
    return env.lower() in {"dev", "development", "local"}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _load_chat_request_timeout_seconds() -> float:
    minimum_timeout = 120.0
    raw = os.environ.get("CHAT_REQUEST_TIMEOUT_SECONDS", "420").strip()

    try:
        configured_timeout = float(raw)
    except ValueError:
        logger.warning(
            "Invalid CHAT_REQUEST_TIMEOUT_SECONDS=%r; using %.1fs.",
            raw,
            minimum_timeout,
        )
        return minimum_timeout

    if configured_timeout < minimum_timeout:
        logger.warning(
            "CHAT_REQUEST_TIMEOUT_SECONDS=%.2fs is below minimum %.1fs; using minimum.",
            configured_timeout,
            minimum_timeout,
        )
        return minimum_timeout

    return configured_timeout


app.config.update(
    SESSION_COOKIE_SECURE=_env_bool("SESSION_COOKIE_SECURE", not is_local_development()),
    SESSION_COOKIE_HTTPONLY=_env_bool("SESSION_COOKIE_HTTPONLY", True),
    SESSION_COOKIE_SAMESITE=os.environ.get("SESSION_COOKIE_SAMESITE", "Lax"),
)


def _validate_ollama_api_base(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _is_valid_hostname(hostname: str) -> bool:
    if not hostname:
        return False
    try:
        ipaddress.ip_address(hostname)
        return True
    except ValueError:
        return bool(HOSTNAME_PATTERN.fullmatch(hostname))


def _validate_outbound_http_url(url: str) -> str:
    target = (url or "").strip()
    if not target:
        raise ValueError("Outbound URL is empty.")

    parsed = urlparse(target)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_OUTBOUND_SCHEMES:
        raise ValueError(f"Outbound URL scheme '{parsed.scheme}' is not allowed.")

    hostname = parsed.hostname
    if not _is_valid_hostname(hostname or ""):
        raise ValueError(f"Outbound URL host '{hostname}' is invalid.")

    if parsed.username or parsed.password:
        raise ValueError("Outbound URL userinfo is not allowed.")

    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Outbound URL port is invalid: {exc}") from exc

    return target


def _resolve_hostname_ips(hostname: str) -> list[ipaddress._BaseAddress]:
    resolved: list[ipaddress._BaseAddress] = []
    for _, _, _, _, sockaddr in socket.getaddrinfo(hostname, None):
        if not sockaddr:
            continue
        ip_str = sockaddr[0]
        try:
            resolved.append(ipaddress.ip_address(ip_str))
        except ValueError:
            continue
    return resolved


def _is_blocked_network_address(ip: ipaddress._BaseAddress) -> bool:
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _validate_git_repo_url_format(repo_url: str) -> str:
    target = (repo_url or "").strip()
    if not target:
        raise ValueError("Repository URL is empty.")

    parsed = urlparse(target)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_GIT_URL_SCHEMES:
        raise ValueError(
            f"Unsupported repository URL scheme '{parsed.scheme}'. "
            "Use one of: http, https."
        )

    if not _is_valid_hostname(parsed.hostname or ""):
        raise ValueError("Repository URL host is invalid.")

    if parsed.username or parsed.password:
        raise ValueError("Repository URL must not include embedded credentials.")

    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Repository URL port is invalid: {exc}") from exc

    return target


def _validate_git_repo_url_network(repo_url: str) -> str:
    target = _validate_git_repo_url_format(repo_url)
    parsed = urlparse(target)

    try:
        resolved_ips = _resolve_hostname_ips(parsed.hostname or "")
    except socket.gaierror as exc:
        raise RuntimeError(f"Unable to resolve repository hostname '{parsed.hostname}'.") from exc

    if not resolved_ips:
        raise RuntimeError(f"Unable to resolve repository hostname '{parsed.hostname}'.")

    for ip in resolved_ips:
        if _is_blocked_network_address(ip):
            raise ValueError(f"Repository URL resolves to blocked network address: {ip}")

    return target


def load_ollama_config() -> tuple[str, str, str]:
    api_base = os.environ.get("OLLAMA_API_BASE", "").strip()
    model = os.environ.get("OLLAMA_MODEL", "").strip()
    embed_model = os.environ.get("OLLAMA_EMBED_MODEL", "").strip()

    if is_local_development():
        if not api_base:
            api_base = DEFAULT_LOCAL_OLLAMA_API_BASE
            logger.warning(
                "OLLAMA_API_BASE is missing; defaulting to local development value '%s'.",
                api_base,
            )
        if not model:
            model = DEFAULT_LOCAL_OLLAMA_MODEL
            logger.warning(
                "OLLAMA_MODEL is missing; defaulting to local development value '%s'.",
                model,
            )
        if not embed_model:
            embed_model = DEFAULT_LOCAL_OLLAMA_EMBED_MODEL
            logger.warning(
                "OLLAMA_EMBED_MODEL is missing; defaulting to local development value '%s'.",
                embed_model,
            )

    errors = []
    if not api_base:
        errors.append(
            "OLLAMA_API_BASE is required. Set it to your Ollama host URL (e.g. http://localhost:11434)."
        )
    elif not _validate_ollama_api_base(api_base):
        errors.append(
            f"OLLAMA_API_BASE '{api_base}' is invalid. Use a full URL such as http://localhost:11434."
        )

    if not model:
        errors.append(
            "OLLAMA_MODEL is required. Set it to an available model name (e.g. qwen3:4b-16k)."
        )

    if not embed_model:
        embed_model = DEFAULT_LOCAL_OLLAMA_EMBED_MODEL
        logger.info(
            "OLLAMA_EMBED_MODEL is missing; defaulting to '%s' for retrieval.",
            embed_model,
        )

    if errors:
        for error in errors:
            logger.error(error)
        raise RuntimeError("Invalid Ollama configuration. See startup errors above.")

    logger.info(
        "Using OLLAMA_API_BASE=%s, OLLAMA_MODEL=%s, and OLLAMA_EMBED_MODEL=%s",
        api_base,
        model,
        embed_model,
    )
    return api_base, model, embed_model


OLLAMA_API_BASE, OLLAMA_MODEL, OLLAMA_EMBED_MODEL = load_ollama_config()
OLLAMA_BEARER_TOKEN = os.environ.get("OLLAMA_BEARER_TOKEN", "").strip()
CHAT_REQUEST_TIMEOUT_SECONDS = _load_chat_request_timeout_seconds()

_client_options = {"host": OLLAMA_API_BASE, "timeout": CHAT_REQUEST_TIMEOUT_SECONDS}
if OLLAMA_BEARER_TOKEN:
    _client_options["headers"] = {
        "Authorization": f"Bearer {OLLAMA_BEARER_TOKEN}",
    }
    logger.info("Using bearer token authentication for Ollama API requests.")

client = Client(**_client_options)


def _active_chat_model() -> str:
    return OPENCLAW_AGENT_MODEL if OLLAMA_BEARER_TOKEN else OLLAMA_MODEL


def _openai_chat_completions_url() -> str:
    base = OLLAMA_API_BASE.rstrip("/")
    if base.endswith("/v1"):
        return f"{base}/chat/completions"
    return f"{base}/v1/chat/completions"


OPENCLAW_AGENT_MODEL = (
    os.environ.get("OPENCLAW_AGENT_MODEL", "").strip()
    or OLLAMA_MODEL
)
OPENCLAW_AGENT_ID = os.environ.get("OPENCLAW_AGENT_ID", "holly").strip() or "holly"
OPENCLAW_SESSION_HEADER = (
    os.environ.get("OPENCLAW_SESSION_HEADER", "x-openclaw-session-key").strip()
    or "x-openclaw-session-key"
)


def _resolve_qwen_tts_endpoint_path() -> str:
    explicit = _strip_wrapping_quotes(os.environ.get("QWEN_TTS_ENDPOINT", ""))
    if explicit:
        return explicit if explicit.startswith("/") else f"/{explicit}"

    style = os.environ.get("QWEN_TTS_ENDPOINT_STYLE", "quick").strip().lower()
    if style == "openai":
        return "/v1/audio/speech"
    if style in {"legacy", "text-to-speech", "text_to_speech"}:
        return "/text-to-speech"
    # quick/default: direct speak endpoint
    return "/speak?return_audio=true&play=false"


def _resolve_qwen_tts_url() -> str | None:
    base = _strip_wrapping_quotes(os.environ.get("QWEN_TTS_API_BASE", "")).rstrip("/")
    if not base:
        return None
    endpoint_path = _resolve_qwen_tts_endpoint_path()
    return f"{base}{endpoint_path}"


def _resolve_qwen_tts_health_url() -> str | None:
    base = _strip_wrapping_quotes(os.environ.get("QWEN_TTS_API_BASE", "")).rstrip("/")
    if not base:
        return None
    return f"{base}/health"


def _resolve_qwen_tts_voices_url() -> str | None:
    base = _strip_wrapping_quotes(os.environ.get("QWEN_TTS_API_BASE", "")).rstrip("/")
    if not base:
        return None
    endpoint_path = _strip_wrapping_quotes(os.environ.get("QWEN_TTS_VOICES_ENDPOINT", "/voices"))
    if not endpoint_path:
        endpoint_path = "/voices"
    if not endpoint_path.startswith("/"):
        endpoint_path = f"/{endpoint_path}"
    return f"{base}{endpoint_path}"


def _resolve_qwen3_tts_speak_url() -> str | None:
    base = _strip_wrapping_quotes(os.environ.get("QWEN_TTS_API_BASE", "")).rstrip("/")
    if not base:
        return None
    return f"{base}/speak?return_audio=true&play=false"


def _resolve_qwen3_tts_stream_url() -> str | None:
    base = _strip_wrapping_quotes(os.environ.get("QWEN_TTS_API_BASE", "")).rstrip("/")
    if not base:
        return None
    return f"{base}/speak?stream_audio_chunks=1&play=0&chunk=1&paragraph_chunking=1"



TTS_STREAM_CHUNK_TARGET_CHARS = 240
_BULLET_PREFIX_PATTERN = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
_SENTENCE_SPLIT_PATTERN = re.compile(r"(?<=[.!?])\s+")


def _is_bullet_line(text: str) -> bool:
    return bool(_BULLET_PREFIX_PATTERN.match((text or "").strip()))


def _split_long_text_for_tts(text: str, max_chars: int, preserve_sentences: bool = True) -> list[str]:
    if not text:
        return []
    normalized = re.sub(r"\s+", " ", text).strip()
    if not normalized:
        return []

    if preserve_sentences:
        segments = [part.strip() for part in _SENTENCE_SPLIT_PATTERN.split(normalized) if part.strip()]
    else:
        segments = [normalized]

    if not segments:
        return [normalized]

    chunks: list[str] = []
    current = ""

    for segment in segments:
        candidate = segment if not current else f"{current} {segment}"
        if len(candidate) <= max_chars:
            current = candidate
            continue

        if current:
            chunks.append(current)
            current = ""

        if len(segment) <= max_chars:
            current = segment
            continue

        words = segment.split(" ")
        word_chunk = ""
        for word in words:
            candidate_word_chunk = word if not word_chunk else f"{word_chunk} {word}"
            if len(candidate_word_chunk) <= max_chars:
                word_chunk = candidate_word_chunk
                continue

            if word_chunk:
                chunks.append(word_chunk)
                word_chunk = ""

            if len(word) <= max_chars:
                word_chunk = word
                continue

            start = 0
            while start < len(word):
                end = min(start + max_chars, len(word))
                chunks.append(word[start:end].strip())
                start = end

        if word_chunk:
            current = word_chunk

    if current:
        chunks.append(current)

    return [chunk for chunk in chunks if chunk]


_SPEECH_UNIT_RE = re.compile(
    r"(?i)(?:(?<=\d)\s*|(?<![A-Za-z0-9]))(?P<unit>km\/hr|km\/h|kmh|kph|mph|m\/s)\b"
)
_SPEECH_UNIT_WORDS = {
    "km/hr": "kilometres per hour",
    "km/h": "kilometres per hour",
    "kmh": "kilometres per hour",
    "kph": "kilometres per hour",
    "mph": "miles per hour",
    "m/s": "metres per second",
}
_SPEECH_TEMP_RE = re.compile(
    r"(?i)(?<=\d)\s*(?:℃|℉|[°º]\s*[CF]\b|°)"
)


# Pronunciation dictionary for spoken text only (Jon, 14 Dec 2026: Holly said "Ava" as
# "ARR-va"; it should be "AY-va", rhyming with "say"). Keys are matched as whole words,
# case-insensitively; a trailing possessive ('s or ’s) is kept. Add more names here as needed.
# Display text is never passed through this.
_SPEECH_PRONUNCIATIONS = {
    "ava": "Aiva",
}
_SPEECH_PRONUNCIATION_RE = re.compile(
    r"(?<![A-Za-z])(?:"
    + "|".join(re.escape(word) for word in sorted(_SPEECH_PRONUNCIATIONS, key=len, reverse=True))
    + r")(?P<poss>['’]s)?(?![A-Za-z])",
    re.IGNORECASE,
) if _SPEECH_PRONUNCIATIONS else None


def _apply_speech_pronunciations(text: str) -> str:
    """Respell dictionary words for TTS only; do not use this on displayed text."""
    if not text or _SPEECH_PRONUNCIATION_RE is None:
        return text

    def repl(match: re.Match[str]) -> str:
        word = match.group(0)
        poss = match.group("poss") or ""
        base = word[: len(word) - len(poss)] if poss else word
        spoken = _SPEECH_PRONUNCIATIONS.get(base.lower())
        if not spoken:
            return word
        return spoken + poss

    return _SPEECH_PRONUNCIATION_RE.sub(repl, text)


def _normalize_speech_text(text: str) -> str:
    """Expand unit abbreviations for TTS only; do not use this on displayed text."""
    if not text:
        return ""

    def temp_repl(match: re.Match[str]) -> str:
        token = match.group(0)
        if "℃" in token or re.search(r"[°º]\s*C\s*$", token, re.IGNORECASE):
            spoken = "degrees Celsius"
        elif "℉" in token or re.search(r"[°º]\s*F\s*$", token, re.IGNORECASE):
            spoken = "degrees Fahrenheit"
        else:
            spoken = "degrees"
        prefix = " " if match.start() > 0 and not text[match.start() - 1].isspace() else ""
        suffix = " " if match.end() < len(text) and text[match.end()].isalnum() else ""
        return f"{prefix}{spoken}{suffix}"

    text = _SPEECH_TEMP_RE.sub(temp_repl, text)

    def repl(match: re.Match[str]) -> str:
        unit = match.group("unit").lower()
        spoken = _SPEECH_UNIT_WORDS.get(unit)
        if not spoken:
            return match.group(0)
        if match.start() > 0 and not text[match.start() - 1].isspace():
            return f" {spoken}"
        return spoken

    return _SPEECH_UNIT_RE.sub(repl, text)


def _prepare_text_for_streamed_tts(text: str, max_chars: int = TTS_STREAM_CHUNK_TARGET_CHARS) -> str:
    if not text:
        return ""

    sections = [section.strip() for section in re.split(r"\n\s*\n+", text) if section.strip()]
    if not sections:
        return ""

    prepared_chunks: list[str] = []
    for section in sections:
        if _is_bullet_line(section):
            prepared_chunks.extend(_split_long_text_for_tts(section, max_chars, preserve_sentences=False))
            continue

        collapsed = re.sub(r"\s+", " ", section).strip()
        if len(collapsed) <= max_chars:
            prepared_chunks.append(collapsed)
            continue

        prepared_chunks.extend(_split_long_text_for_tts(section, max_chars))

    return "\n\n".join(chunk for chunk in prepared_chunks if chunk)


def _csp_safe_media_source_from_url(url: str) -> str | None:
    candidate = _strip_wrapping_quotes(url)
    if not candidate:
        return None
    parsed = urlparse(candidate)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        return None
    if not parsed.netloc:
        return None
    return f"{scheme}://{parsed.netloc}"


def _build_content_security_policy() -> str:
    media_sources = ["'self'", "blob:", "data:"]
    for upstream_url in (QWEN_TTS_URL, _resolve_qwen3_tts_speak_url()):
        source = _csp_safe_media_source_from_url(upstream_url or "")
        if source and source not in media_sources:
            media_sources.append(source)

    return (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        f"media-src {' '.join(media_sources)}; "
        "font-src 'self' data:; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "frame-ancestors 'none'; "
        "form-action 'self'"
    )


def _load_tts_upstream_total_timeout_seconds() -> float:
    default_timeout = 20.0
    timeout_var_names = ["QWEN_TTS_TIMEOUT_SECONDS", "TTS_UPSTREAM_TOTAL_TIMEOUT_SECONDS"]
    configured_var_name = next((name for name in timeout_var_names if os.environ.get(name)), None)
    raw = os.environ.get(configured_var_name or timeout_var_names[-1], str(default_timeout)).strip()
    try:
        value = float(raw)
    except ValueError:
        logger.warning(
            "Invalid %s=%r; using %.1fs default.",
            configured_var_name or timeout_var_names[-1],
            raw,
            default_timeout,
        )
        return default_timeout

    if value <= 0:
        logger.warning(
            "Non-positive %s=%r; using %.1fs default.",
            configured_var_name or timeout_var_names[-1],
            raw,
            default_timeout,
        )
        return default_timeout

    if configured_var_name == "QWEN_TTS_TIMEOUT_SECONDS":
        logger.info(
            "Using QWEN_TTS_TIMEOUT_SECONDS=%.2fs for TTS upstream timeout.",
            value,
        )
    return value


def _load_stt_upstream_total_timeout_seconds() -> float:
    default_timeout = 60.0
    raw = os.environ.get("STT_UPSTREAM_TOTAL_TIMEOUT_SECONDS", str(default_timeout)).strip()
    try:
        value = float(raw)
    except ValueError:
        logger.warning(
            "Invalid STT_UPSTREAM_TOTAL_TIMEOUT_SECONDS=%r; using %.1fs default.",
            raw,
            default_timeout,
        )
        return default_timeout

    if value <= 0:
        logger.warning(
            "Non-positive STT_UPSTREAM_TOTAL_TIMEOUT_SECONDS=%r; using %.1fs default.",
            raw,
            default_timeout,
        )
        return default_timeout

    return value


TTS_MODE = os.environ.get("TTS_MODE", "").strip().lower()
QWEN_TTS_URL = _resolve_qwen_tts_url()
QWEN_TTS_HEALTH_URL = _resolve_qwen_tts_health_url()
TTS_UPSTREAM_TOTAL_TIMEOUT_SECONDS = _load_tts_upstream_total_timeout_seconds()
TTS_BUSY_RETRY_ATTEMPTS = max(1, int(os.environ.get("TTS_BUSY_RETRY_ATTEMPTS", "3").strip() or "3"))
TTS_BUSY_RETRY_DELAY_SECONDS = max(0.0, float(os.environ.get("TTS_BUSY_RETRY_DELAY_SECONDS", "0.25").strip() or "0.25"))
FRONTEND_TTS_AUTOPLAY = os.environ.get("FRONTEND_TTS_AUTOPLAY", "0").strip().lower() in {"1", "true", "yes", "on"}
WHISPER_CPP_STT_ENDPOINT = _strip_wrapping_quotes(
    os.environ.get("WHISPER_CPP_STT_ENDPOINT", "http://127.0.0.1:9000/inference")
)
STT_UPSTREAM_TOTAL_TIMEOUT_SECONDS = _load_stt_upstream_total_timeout_seconds()
STT_UPSTREAM_FILE_FIELD = (
    _strip_wrapping_quotes(os.environ.get("STT_UPSTREAM_FILE_FIELD", "file"))
    or "file"
)
if QWEN_TTS_URL:
    logger.info("QWEN TTS proxy enabled: %s", QWEN_TTS_URL)
if WHISPER_CPP_STT_ENDPOINT:
    logger.info("Whisper.cpp STT proxy enabled: %s", WHISPER_CPP_STT_ENDPOINT)


def _list_available_models() -> list[str]:
    if OLLAMA_BEARER_TOKEN:
        base = OLLAMA_API_BASE.rstrip("/")
        candidate_endpoints = [
            f"{base}/models" if base.endswith("/v1") else f"{base}/v1/models",
            f"{base}/models",
        ]

        last_error: Exception | None = None
        for endpoint in candidate_endpoints:
            safe_endpoint = _validate_outbound_http_url(endpoint)
            req = urllib_request.Request(
                safe_endpoint,
                method="GET",
                headers={"Authorization": f"Bearer {OLLAMA_BEARER_TOKEN}"},
            )

            try:
                with urllib_request.urlopen(req, timeout=30) as response:  # nosec B310 - URL is validated by _validate_outbound_http_url.
                    payload = json.loads(response.read().decode("utf-8", errors="ignore") or "{}")
            except Exception as exc:
                last_error = exc
                continue

            models = []
            for item in payload.get("data", []):
                model_id = item.get("id")
                if isinstance(model_id, str) and model_id.strip():
                    models.append(model_id.strip())

            return sorted(set(models))

        if last_error:
            raise RuntimeError(f"model listing failed: {last_error}") from last_error
        return []

    try:
        listing = client.list()
    except Exception:
        listing = {"models": []}

    models = []
    for item in listing.get("models", []):
        if isinstance(item, dict):
            name = item.get("model") or item.get("name")
            if isinstance(name, str) and name.strip():
                models.append(name.strip())

    if models:
        return sorted(set(models))

    # Fallback for older Ollama client/server combinations.
    tags_url = _validate_outbound_http_url(f"{OLLAMA_API_BASE.rstrip('/')}/api/tags")
    req = urllib_request.Request(tags_url, method="GET")
    with urllib_request.urlopen(req, timeout=30) as response:  # nosec B310 - URL is validated by _validate_outbound_http_url.
        payload = json.loads(response.read().decode("utf-8", errors="ignore") or "{}")

    for item in payload.get("models", []):
        if isinstance(item, dict):
            name = item.get("model") or item.get("name")
            if isinstance(name, str) and name.strip():
                models.append(name.strip())

    return sorted(set(models))


def _normalize_tts_voice_entries(payload: Any) -> list[str]:
    if payload is None:
        return []

    if isinstance(payload, str):
        cleaned = payload.strip()
        return [cleaned] if cleaned else []

    if isinstance(payload, list):
        entries: list[str] = []
        for item in payload:
            entries.extend(_normalize_tts_voice_entries(item))
        return entries

    if isinstance(payload, dict):
        for key in ("voices", "data", "items", "results", "speakers"):
            if key in payload:
                return _normalize_tts_voice_entries(payload.get(key))

        for key in ("name", "id", "voice", "speaker"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return [value.strip()]

    return []


def _list_available_tts_voices() -> tuple[str | None, list[str]]:
    voices_url = _resolve_qwen_tts_voices_url()
    configured_voice = _strip_wrapping_quotes(os.environ.get("QWEN_TTS_VOICE", ""))

    if not voices_url:
        raise RuntimeError("QWEN_TTS_API_BASE is not configured.")

    try:
        safe_url = _validate_outbound_http_url(voices_url)
    except ValueError as exc:
        raise RuntimeError(f"Invalid QWEN TTS voices URL: {exc}") from exc

    req = urllib_request.Request(
        safe_url,
        method="GET",
        headers={"Accept": "application/json"},
    )

    try:
        with urllib_request.urlopen(req, timeout=10) as response:  # nosec B310 - URL is validated by _validate_outbound_http_url.
            raw_payload = response.read().decode("utf-8", errors="ignore")
    except urllib_error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"TTS voices endpoint returned HTTP {exc.code}: {body or exc.reason}") from exc
    except Exception as exc:
        raise RuntimeError(f"Unable to reach TTS voices endpoint: {exc}") from exc

    try:
        parsed_payload = json.loads(raw_payload) if raw_payload.strip() else []
    except json.JSONDecodeError as exc:
        raise RuntimeError("TTS voices endpoint did not return valid JSON.") from exc

    normalized_voices = sorted(set(_normalize_tts_voice_entries(parsed_payload)), key=str.lower)
    return configured_voice or None, normalized_voices


def _coerce_stream_text(value: Any) -> str:
    if isinstance(value, str):
        return value

    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
                continue
            if not isinstance(item, dict):
                continue
            for key in ("text", "content", "reasoning_content", "thinking"):
                text_value = item.get(key)
                if isinstance(text_value, str) and text_value:
                    parts.append(text_value)
                    break
        return "".join(parts)

    if isinstance(value, dict):
        for key in ("text", "content", "reasoning_content", "thinking"):
            text_value = value.get(key)
            if isinstance(text_value, str) and text_value:
                return text_value

    return ""


def _stream_chat_events(prompt: str, session_id: str | None = None, persona: bool = True):
    if OLLAMA_BEARER_TOKEN:
        endpoint = _validate_outbound_http_url(_openai_chat_completions_url())
        logger.info("Chat request -> POST %s (bearer auth)", endpoint)

        body = json.dumps(
            {
                "model": OPENCLAW_AGENT_MODEL,
                "stream": True,
                "messages": _holly_chat_messages(prompt, persona),
            }
        ).encode("utf-8")

        request_headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {OLLAMA_BEARER_TOKEN}",
            "X-OpenClaw-Agent-Id": OPENCLAW_AGENT_ID,
        }

        if session_id:
            request_headers[OPENCLAW_SESSION_HEADER] = session_id

        logger.info(
            "OpenClaw chat request session debug: flask_session_id=%s header=%s value=%s",
            _short_session(session_id),
            OPENCLAW_SESSION_HEADER,
            _short_session(request_headers.get(OPENCLAW_SESSION_HEADER)),
        )

        req = urllib_request.Request(
            endpoint,
            data=body,
            method="POST",
            headers=request_headers,
        )

        try:
            with urllib_request.urlopen(req, timeout=CHAT_REQUEST_TIMEOUT_SECONDS) as response:  # nosec B310 - URL is validated by _validate_outbound_http_url.
                for raw_line in response:
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[len("data:") :].strip()
                    if payload == "[DONE]":
                        break
                    if not payload:
                        continue
                    chunk = json.loads(payload)
                    for choice in chunk.get("choices", []):
                        delta = choice.get("delta") or {}
                        reasoning = (
                            _coerce_stream_text(delta.get("reasoning_content"))
                            or _coerce_stream_text(delta.get("reasoning"))
                            or _coerce_stream_text(delta.get("thinking"))
                        )
                        if reasoning:
                            yield {"type": "thinking", "content": reasoning}

                        review = delta.get("review")
                        if isinstance(review, dict) and review:
                            event = {"type": "review"}
                            event.update(review)
                            yield event

                        content = _coerce_stream_text(delta.get("content"))
                        if content:
                            yield {"type": "token", "content": content}
        except urllib_error.HTTPError as exc:
            details = exc.read().decode("utf-8", errors="ignore")
            if exc.code == 401:
                raise RuntimeError("Gateway: Unauthorized") from exc
            raise RuntimeError(
                f"Gateway chat request to {endpoint} failed ({exc.code}): {details or exc.reason}"
            ) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise RuntimeError("Gateway chat request timed out.") from exc
        except urllib_error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise RuntimeError("Gateway chat request timed out.") from exc
            raise RuntimeError(f"Unable to reach gateway chat endpoint {endpoint}: {exc}") from exc
        return

    logger.info(
        "Chat request -> Ollama client host=%s model=%s",
        OLLAMA_API_BASE,
        OLLAMA_MODEL,
    )
    stream = client.chat(
        model=OLLAMA_MODEL,
        messages=_holly_chat_messages(prompt, persona),
        stream=True,
    )
    for chunk in stream:
        if "message" in chunk:
            message = chunk["message"] or {}
            reasoning = (
                _coerce_stream_text(message.get("thinking"))
                or _coerce_stream_text(message.get("reasoning"))
                or _coerce_stream_text(message.get("reasoning_content"))
            )
            if reasoning:
                yield {"type": "thinking", "content": reasoning}

            content = _coerce_stream_text(message.get("content"))
            if content:
                yield {"type": "token", "content": content}


def _stream_chat_tokens(prompt: str, session_id: str | None = None, persona: bool = True):
    for event in _stream_chat_events(prompt, session_id=session_id, persona=persona):
        if event.get("type") == "token":
            yield str(event.get("content") or "")



STREAM_KEEPALIVE_SECONDS = 15.0


def _iter_events_with_keepalives(events):
    """Yield upstream events, plus keepalive markers if the stream is silent too long."""
    out: queue.Queue = queue.Queue()

    def worker() -> None:
        try:
            for event in events:
                out.put(("event", event))
            out.put(("done", None))
        except Exception as exc:  # noqa: BLE001 - re-raised in the generator
            out.put(("error", exc))

    thread = threading.Thread(target=worker, daemon=True, name="holly-stream-keepalive")
    thread.start()
    while True:
        try:
            kind, value = out.get(timeout=STREAM_KEEPALIVE_SECONDS)
        except queue.Empty:
            yield {"type": "keepalive"}
            continue
        if kind == "done":
            return
        if kind == "error":
            raise value
        yield value


MAX_MESSAGE_LENGTH = 16000
MAX_STREAM_BODY_BYTES = 64 * 1024
MAX_FILE_SIZE_BYTES = 2 * 1024 * 1024
MAX_FILE_TEXT_LENGTH = 100000
CHUNK_SIZE = 900
CHUNK_OVERLAP = 150
EMBED_MODEL = OLLAMA_EMBED_MODEL
RAG_RESULTS = 4
MAX_GIT_FILES = 1000
MAX_GIT_FILE_SIZE_BYTES = 512 * 1024
MAX_GIT_TOTAL_TEXT_BYTES = 2 * 1024 * 1024
GIT_ENDPOINT_TOKEN = os.environ.get("GIT_ENDPOINT_TOKEN", "").strip()

HELP_MESSAGE = """Available commands:
- /help: Show available slash commands and what they do.
- /models: List currently available models.
- /voice: List available remote TTS voices and current session selection.
- /voice <name>: Set the session TTS voice used for playback requests.
- /clear: Clear uploaded knowledge/context for your current session.
- /vectordb: Show in-memory vector database statistics.
- /git <repository-url>: Clone and index a repository for RAG queries in this session.
- unlock <six-digit code> (or /unlock <code>): Unlock Holly's gated tools, such as Ask Sam and Ask Tess, for 15 minutes. "lock" (or /lock) locks them again.
- /sam <message>: Send a message to Sam on AImaster (or just say "ask Sam ..."); "/sam end" says goodbye.
- /tess <message>: Send a message to Tess (or just say "ask Tess ..."); "/tess end" says goodbye.
- /tess chat <topic> [for N turns]: Holly has a back-and-forth chat with Tess about the topic (default 4 turns, 2-8 if you say); same for /sam chat, /helena chat and "have a chat with Tess/Helena about ...". "Stop the chat" wraps up after the current turn.
- /helena <message>: Send a message to Helena (or just say "ask Helena ..."); "/helena end" says goodbye.
- /weather <location>: Get live weather for a location through the weather plugin.
- /face-enroll <token>: Enroll step-up token for sensitive commands.
- /face-verify <token>: Activate step-up window for sensitive commands.
- /face-status: Show current face-verify status.
- /face-clear: Remove enrolled face-verify state for this session."""

GIT_TEXT_EXTENSIONS = {
    ".txt", ".md", ".rst", ".adoc", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".env", ".xml", ".csv", ".tsv", ".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs",
    ".java", ".kt", ".swift", ".c", ".cc", ".cpp", ".h", ".hpp", ".m", ".mm", ".rb",
    ".php", ".sh", ".bash", ".zsh", ".ps1", ".sql", ".html", ".htm", ".css", ".scss",
    ".sass", ".less", ".vue", ".svelte", ".dockerfile", ".gitignore", ".gitattributes",
    ".lock", ".properties",
}

_vector_store_lock = threading.Lock()
_session_vector_store: dict[str, list[dict]] = {}
_question_history_lock = threading.Lock()
QUESTION_HISTORY_LIMIT = 200
QUESTION_HISTORY_FILE = Path(
    os.environ.get("QUESTION_HISTORY_FILE", Path(__file__).with_name("question_history.json"))
)
DEFAULT_IDENTITY_STORE_PATH = Path(
    os.environ.get("HOLLY_IDENTITY_STORE_PATH", str(Path(__file__).with_name("identity_store.json")))
)
PLUGIN_TRUSTED_ALLOWLIST = {
    plugin_id.strip()
    for plugin_id in os.environ.get("PLUGIN_TRUSTED_ALLOWLIST", "weather,face_verify,acl_rbac").split(",")
    if plugin_id.strip()
}
HOLLY_PLUGIN_CONFIG = {
    "plugins": {
        "weather": {
            "provider": os.environ.get("HOLLY_WEATHER_PROVIDER", "open-meteo").strip() or "open-meteo",
        },
        "face_verify": {
            "store_path": os.environ.get(
                "HOLLY_FACE_VERIFY_STORE_PATH",
                str(Path(__file__).with_name("face_verify_store.json")),
            ).strip() or str(Path(__file__).with_name("face_verify_store.json")),
            "provider": os.environ.get("HOLLY_FACE_VERIFY_PROVIDER", "insightface").strip() or "insightface",
            "verify_ttl_seconds": int(os.environ.get("HOLLY_FACE_VERIFY_TTL_SECONDS", "120")),
            "sensitive_commands": [
                part.strip()
                for part in os.environ.get("HOLLY_FACE_VERIFY_SENSITIVE_COMMANDS", "/git").split(",")
                if part.strip()
            ]
            or ["/git"],
        },
        "acl_rbac": {
            "policy_file_path": os.environ.get("HOLLY_ACL_RBAC_POLICY_FILE_PATH", "policy-inline").strip() or "policy-inline",
            "default_role": os.environ.get("HOLLY_ACL_RBAC_DEFAULT_ROLE", "user").strip() or "user",
            "fail_closed": os.environ.get("HOLLY_ACL_RBAC_FAIL_CLOSED", "1").strip().lower() in {"1", "true", "yes", "on"},
        },
    }
}
HOLLY_APP_CONTEXT = {
    "app": app,
    "config": HOLLY_PLUGIN_CONFIG,
    "logger": logger,
    "validate_outbound_http_url": _validate_outbound_http_url,
}
PLUGIN_MANAGER = PluginManager(
    Path(__file__).with_name("plugins"),
    HOLLY_APP_CONTEXT,
    trusted_plugins=PLUGIN_TRUSTED_ALLOWLIST,
)
HOLLY_APP_CONTEXT["plugin_manager"] = PLUGIN_MANAGER
LOADED_PLUGINS = PLUGIN_MANAGER.load_all_enabled()
logger.info("Loaded %d plugin(s): %s", len(LOADED_PLUGINS), ", ".join(LOADED_PLUGINS) or "none")
_rate_limit_lock = threading.Lock()
_rate_limit_events: dict[str, dict[str, list[float]]] = {
    "stream": {},
    "upload": {},
    "git": {},
    "announce": {},
}
RATE_LIMIT_STREAM_MAX = int(os.environ.get("RATE_LIMIT_STREAM_MAX", "30"))
RATE_LIMIT_STREAM_WINDOW_SECONDS = int(os.environ.get("RATE_LIMIT_STREAM_WINDOW_SECONDS", "60"))
RATE_LIMIT_UPLOAD_MAX = int(os.environ.get("RATE_LIMIT_UPLOAD_MAX", "10"))
RATE_LIMIT_UPLOAD_WINDOW_SECONDS = int(os.environ.get("RATE_LIMIT_UPLOAD_WINDOW_SECONDS", "60"))
RATE_LIMIT_GIT_MAX = int(os.environ.get("RATE_LIMIT_GIT_MAX", "3"))
RATE_LIMIT_GIT_WINDOW_SECONDS = int(os.environ.get("RATE_LIMIT_GIT_WINDOW_SECONDS", "600"))
RATE_LIMIT_ANNOUNCE_MAX = int(os.environ.get("RATE_LIMIT_ANNOUNCE_MAX", "20"))
RATE_LIMIT_ANNOUNCE_WINDOW_SECONDS = int(os.environ.get("RATE_LIMIT_ANNOUNCE_WINDOW_SECONDS", "60"))
AUTH_SESSION_TTL_SECONDS = int(os.environ.get("HOLLY_AUTH_SESSION_TTL_SECONDS", "1800"))
STEP_UP_TTL_SECONDS = int(os.environ.get("HOLLY_STEP_UP_TTL_SECONDS", "120"))
ADMIN_SESSION_TTL_SECONDS = int(os.environ.get("HOLLY_ADMIN_SESSION_TTL_SECONDS", "3600"))
IDENTITY_STORE = IdentityStore(
    str(DEFAULT_IDENTITY_STORE_PATH)
)
BOOTSTRAP_ADMIN_USERNAME = os.environ.get("HOLLY_BOOTSTRAP_ADMIN_USERNAME", "admin").strip() or "admin"
BOOTSTRAP_ADMIN_PASSWORD = os.environ.get("HOLLY_BOOTSTRAP_ADMIN_PASSWORD", "adminpass123").strip() or "adminpass123"
if is_local_development() or os.environ.get("HOLLY_ENABLE_BOOTSTRAP_ADMIN", "1").strip().lower() in {"1", "true", "yes", "on"}:
    try:
        bootstrap_admin = IDENTITY_STORE.ensure_bootstrap_admin(BOOTSTRAP_ADMIN_USERNAME, BOOTSTRAP_ADMIN_PASSWORD)
        logger.info("Bootstrap admin available as username=%s", bootstrap_admin["username"])
    except ValueError as exc:
        logger.warning("Unable to ensure bootstrap admin: %s", exc)
logger.info(
    "Persistent stores configured: identity_store=%s face_verify_store=%s",
    str(DEFAULT_IDENTITY_STORE_PATH),
    os.environ.get("HOLLY_FACE_VERIFY_STORE_PATH", str(Path(__file__).with_name("face_verify_store.json"))),
)


def _load_question_history() -> dict[str, list[str]]:
    if not QUESTION_HISTORY_FILE.exists():
        return {}

    try:
        with QUESTION_HISTORY_FILE.open("r", encoding="utf-8") as history_file:
            payload = json.load(history_file)
    except (OSError, json.JSONDecodeError):
        logger.warning("Unable to read question history file '%s'.", QUESTION_HISTORY_FILE)
        return {}

    if not isinstance(payload, dict):
        return {}

    history: dict[str, list[str]] = {}
    for session_id, entries in payload.items():
        if not isinstance(session_id, str) or not isinstance(entries, list):
            continue

        valid_entries = [entry for entry in entries if isinstance(entry, str) and entry.strip()]
        if valid_entries:
            history[session_id] = valid_entries[-QUESTION_HISTORY_LIMIT:]

    return history


def _save_question_history(history: dict[str, list[str]]) -> None:
    QUESTION_HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    with QUESTION_HISTORY_FILE.open("w", encoding="utf-8") as history_file:
        json.dump(history, history_file, ensure_ascii=False, indent=2)
    try:
        os.chmod(QUESTION_HISTORY_FILE, 0o600)
    except OSError:
        logger.warning("Unable to set owner-only permissions on '%s'.", QUESTION_HISTORY_FILE)


def _append_question_history(session_id: str, question: str) -> None:
    cleaned_question = question.strip()
    if not cleaned_question:
        return

    with _question_history_lock:
        history = _load_question_history()
        session_history = history.get(session_id, [])

        if session_history and session_history[-1] == cleaned_question:
            return

        session_history.append(cleaned_question)
        history[session_id] = session_history[-QUESTION_HISTORY_LIMIT:]
        _save_question_history(history)


def _get_question_history(session_id: str) -> list[str]:
    with _question_history_lock:
        history = _load_question_history()
        return history.get(session_id, [])


def _client_rate_limit_key() -> str:
    x_forwarded_for = request.headers.get("X-Forwarded-For", "")
    if x_forwarded_for:
        first_ip = x_forwarded_for.split(",")[0].strip()
        if first_ip:
            return first_ip
    return request.remote_addr or "unknown"


def _check_rate_limit(scope: str, key: str, max_requests: int, window_seconds: int) -> tuple[bool, int]:
    now = time.time()
    with _rate_limit_lock:
        scope_events = _rate_limit_events.setdefault(scope, {})
        events = [ts for ts in scope_events.get(key, []) if now - ts < window_seconds]

        if len(events) >= max_requests:
            retry_after = max(1, int(window_seconds - (now - events[0])))
            scope_events[key] = events
            return True, retry_after

        events.append(now)
        scope_events[key] = events
        return False, 0


def _extract_git_auth_token() -> str:
    header_token = (request.headers.get("X-Holly-Git-Token") or "").strip()
    if header_token:
        return header_token

    auth_header = (request.headers.get("Authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()

    return ""


def _extract_bearer_token() -> str:
    auth_header = (request.headers.get("Authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return ""


LONDON_TZ = ZoneInfo("Europe/London")
PAPER_SOURCES = {"paper", "paper-trades", "paper_trades"}
ANNOUNCE_SEVERITIES = {"info", "watch", "alert"}
ANNOUNCE_SOURCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,62}$")
HOLLY_ANNOUNCE_KEY_FILE = Path(
    os.environ.get("HOLLY_ANNOUNCE_KEY_FILE", "") or "/run/holly/announce.key"
)
_announce_lock = threading.Lock()
_announce_subscribers: list[queue.Queue] = []
_announce_seen: dict[str, float] = {}
_ANNOUNCE_DEDUP_SECONDS = 600
_ANNOUNCE_QUEUE_SIZE = 32
_ANNOUNCE_HEARTBEAT_SECONDS = 15
_ANNOUNCE_TEXT_MAX = 500


def _london_now() -> tuple[str, str]:
    now = datetime.now(LONDON_TZ)
    label = now.strftime("%d %b %Y %H:%M %Z").lstrip("0")
    return now.isoformat(), label


def _load_announce_key() -> str:
    path = HOLLY_ANNOUNCE_KEY_FILE
    try:
        if not path.is_file():
            return ""
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        logger.warning("Announce key file is unreadable.")
        return ""


def _announce_authorized(provided: str) -> bool:
    configured = _load_announce_key()
    if not configured or not provided:
        if configured:
            secrets.compare_digest(configured, configured)
        return False
    if len(provided) != len(configured):
        secrets.compare_digest(configured, configured)
        return False
    return secrets.compare_digest(provided, configured)


def _touch_authenticated_session() -> bool:
    user = _current_authenticated_user()
    if not user:
        return False
    session["auth_expires_at"] = _current_epoch_seconds() + AUTH_SESSION_TTL_SECONDS
    if _is_admin_session_active():
        session["admin_expires_at"] = _current_epoch_seconds() + ADMIN_SESSION_TTL_SECONDS
    return True


def _subscribe_announce() -> queue.Queue:
    subscriber: queue.Queue = queue.Queue(maxsize=_ANNOUNCE_QUEUE_SIZE)
    with _announce_lock:
        _announce_subscribers.append(subscriber)
    return subscriber


def _unsubscribe_announce(subscriber: queue.Queue) -> None:
    with _announce_lock:
        if subscriber in _announce_subscribers:
            _announce_subscribers.remove(subscriber)


def _listener_count() -> int:
    with _announce_lock:
        return len(_announce_subscribers)


def _publish_announce(event: dict[str, Any]) -> int:
    delivered = 0
    with _announce_lock:
        subscribers = list(_announce_subscribers)
        stale: list[queue.Queue] = []
        for subscriber in subscribers:
            try:
                subscriber.put_nowait(event)
                delivered += 1
            except queue.Full:
                try:
                    subscriber.get_nowait()
                except queue.Empty:
                    pass
                try:
                    subscriber.put_nowait(event)
                    delivered += 1
                except queue.Full:
                    stale.append(subscriber)
        for subscriber in stale:
            if subscriber in _announce_subscribers:
                _announce_subscribers.remove(subscriber)
    return delivered


def _remember_announce_id(event_id: str) -> bool:
    """Return True if this id is new."""
    now = time.time()
    with _announce_lock:
        cutoff = now - _ANNOUNCE_DEDUP_SECONDS
        stale = [key for key, seen_at in _announce_seen.items() if seen_at < cutoff]
        for key in stale:
            _announce_seen.pop(key, None)
        if event_id in _announce_seen:
            return False
        _announce_seen[event_id] = now
        return True


def _sanitize_announce_text(value: Any, fallback: str = "") -> str:
    text = " ".join(str(value or "").split()).strip()
    if not text:
        text = fallback
    if len(text) > _ANNOUNCE_TEXT_MAX:
        text = text[:_ANNOUNCE_TEXT_MAX].rstrip() + "…"
    return text


_URL_RE = re.compile(r"https?://\S+", re.I)


def _strip_urls(value: str) -> str:
    return " ".join(_URL_RE.sub(" ", value or "").split()).strip()


_TRADE_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*(?::[A-Za-z0-9_]+){3}$")


def _sanitize_trade_id(value: Any) -> str:
    text = str(value or "").strip()
    if text and _TRADE_ID_RE.match(text) and len(text) <= 80:
        return text
    return ""


def _sanitize_announce_link(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    if parsed.username or parsed.password:
        return ""
    if len(raw) > 2000:
        return ""
    return raw


def _default_speak(source: str, provided: Any) -> bool:
    if provided is not None:
        if isinstance(provided, bool):
            return provided
        if isinstance(provided, (int, float)) and provided in (0, 1):
            return bool(provided)
        if isinstance(provided, str):
            lowered = provided.strip().lower()
            if lowered in {"1", "true", "yes", "on"}:
                return True
            if lowered in {"0", "false", "no", "off"}:
                return False
    return source.strip().lower() not in PAPER_SOURCES


def _has_session_cookie() -> bool:
    session_cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
    return bool(request.cookies.get(session_cookie_name))


def _vector_store_stats() -> dict:
    with _vector_store_lock:
        sessions = {
            sid: len(docs)
            for sid, docs in _session_vector_store.items()
            if docs
        }

    total_chunks = sum(sessions.values())
    return {
        "total_chunks": total_chunks,
        "open_sessions": len(sessions),
        "session_chunk_counts": sessions,
    }


def _get_session_id() -> str:
    session_id = session.get("session_id")
    if not session_id:
        session_id = secrets.token_hex(16)
        session["session_id"] = session_id
        logger.info("Created new Flask session_id=%s", session_id)
    return session_id


def _current_epoch_seconds() -> int:
    return int(time.time())


def _current_authenticated_user() -> dict[str, str | int] | None:
    expires_at = int(session.get("auth_expires_at") or 0)
    if expires_at <= _current_epoch_seconds():
        for key in ("auth_user_id", "auth_username", "auth_display_name", "auth_role", "auth_has_password", "auth_expires_at", "step_up_expires_at", "login_greeting_pending"):
            session.pop(key, None)
        return None

    user_id = session.get("auth_user_id")
    username = session.get("auth_username")
    role = session.get("auth_role")
    if not user_id or not username or not role:
        return None
    return {
        "user_id": str(user_id),
        "username": str(username),
        "display_name": str(session.get("auth_display_name") or username),
        "role": str(role),
        "has_password": bool(session.get("auth_has_password", False)),
        "expires_at": expires_at,
    }


def _current_step_up_expires_at() -> int:
    expires_at = int(session.get("step_up_expires_at") or 0)
    if expires_at <= _current_epoch_seconds():
        session.pop("step_up_expires_at", None)
        return 0
    return expires_at


def _current_tts_voice() -> str | None:
    voice = str(session.get("tts_voice") or "").strip()
    return voice or None


def _set_tts_voice(voice: str | None) -> None:
    cleaned = str(voice or "").strip().lower()
    if cleaned:
        session["tts_voice"] = cleaned
    else:
        session.pop("tts_voice", None)


def _set_authenticated_user(user: dict[str, Any], issue_greeting: bool = False) -> None:
    expires_at = _current_epoch_seconds() + AUTH_SESSION_TTL_SECONDS
    session["auth_user_id"] = user["user_id"]
    session["auth_username"] = user["username"]
    session["auth_display_name"] = user["display_name"]
    session["auth_role"] = user["role"]
    session["auth_has_password"] = bool(user.get("has_password", False))
    session["auth_expires_at"] = expires_at
    session["step_up_expires_at"] = 0
    if issue_greeting:
        session["login_greeting_pending"] = True


def _set_step_up_verified() -> int:
    expires_at = _current_epoch_seconds() + STEP_UP_TTL_SECONDS
    session["step_up_expires_at"] = expires_at
    return expires_at


def _clear_authenticated_user() -> None:
    for key in ("auth_user_id", "auth_username", "auth_display_name", "auth_role", "auth_has_password", "auth_expires_at", "step_up_expires_at", "login_greeting_pending"):
        session.pop(key, None)


def _is_admin_session_active() -> bool:
    expires_at = int(session.get("admin_expires_at") or 0)
    if expires_at <= _current_epoch_seconds():
        session.pop("admin_user_id", None)
        session.pop("admin_username", None)
        session.pop("admin_expires_at", None)
        return False
    return True


def _set_admin_session(user: dict[str, Any]) -> None:
    session["admin_user_id"] = user["user_id"]
    session["admin_username"] = user["username"]
    session["admin_expires_at"] = _current_epoch_seconds() + ADMIN_SESSION_TTL_SECONDS


def _auth_status_payload() -> dict[str, Any]:
    user = _current_authenticated_user()
    step_up_expires_at = _current_step_up_expires_at()
    return {
        "authenticated": bool(user),
        "user": user,
        "stepUpActive": step_up_expires_at > _current_epoch_seconds(),
        "stepUpExpiresAt": step_up_expires_at,
        "adminAuthenticated": _is_admin_session_active(),
        "voice": _get_user_voice_pref(str(user["user_id"])) if user else None,
    }



_WEATHER_CODE_LABELS = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snow",
    73: "Moderate snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}

_LONDON_TZ = ZoneInfo("Europe/London")
_WEATHER_ONLY_RE = (
    re.compile(r"^(yes[, ]+)?(please[, ]+)?((the|some|current)\s+)?weather( please)?$"),
    re.compile(r"^(what(?:'s|s| is)|how(?:'s|s| is))\s+(the\s+)?weather(?: like)?(?: now| today| please)?$"),
    re.compile(r"^(?:can i (?:have|get)|i(?:'d| would) like|give me|tell me)(?:\s+(?:the|some|current))?\s+weather(?: please)?$"),
)



DEFAULT_VOICE_PREFS_PATH = Path(
    os.environ.get("HOLLY_VOICE_PREFS_PATH", "/data/user_voice_prefs.json")
)
_voice_prefs_lock = threading.Lock()


def _voice_prefs_path() -> Path:
    raw = os.environ.get("HOLLY_VOICE_PREFS_PATH", "").strip()
    return Path(raw) if raw else DEFAULT_VOICE_PREFS_PATH


def _read_voice_prefs() -> dict[str, Any]:
    path = _voice_prefs_path()
    if not path.is_file():
        return {"users": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.warning("Unable to read the voice preference store.")
        return {"users": {}}
    users = payload.get("users") if isinstance(payload, dict) else None
    if not isinstance(users, dict):
        return {"users": {}}
    return {"users": users}


def _write_voice_prefs(payload: dict[str, Any]) -> None:
    path = _voice_prefs_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=True, indent=2)
    if path.exists():
        with path.open("r+", encoding="utf-8") as handle:
            handle.write(text)
            handle.truncate()
    else:
        path.write_text(text, encoding="utf-8")


def _sanitize_voice_pref(provider: Any, voice: Any) -> dict[str, str] | None:
    provider_name = _normalize_tts_provider(provider)
    if not provider_name:
        return None
    raw_voice = str(voice or "").strip().lower()
    if not raw_voice:
        return None
    if provider_name == TTS_PROVIDER_PIPER:
        canonical = _normalize_piper_voice(raw_voice)
        if not canonical:
            return None
        return {"provider": provider_name, "voice": canonical}
    if provider_name == TTS_PROVIDER_CHATTERBOX:
        known = {item.lower() for item in CHATTERBOX_VOICE_ORDER}
        if raw_voice not in known:
            return None
        return {"provider": provider_name, "voice": raw_voice}
    return None


def _get_user_voice_pref(user_id: str | None) -> dict[str, str] | None:
    if not user_id:
        return None
    with _voice_prefs_lock:
        stored = _read_voice_prefs()["users"].get(str(user_id))
    if not isinstance(stored, dict):
        return None
    return _sanitize_voice_pref(stored.get("provider"), stored.get("voice"))


def _set_user_voice_pref(user_id: str, provider: Any, voice: Any) -> dict[str, str]:
    cleaned = _sanitize_voice_pref(provider, voice)
    if not cleaned:
        raise ValueError("Unknown voice selection.")
    with _voice_prefs_lock:
        store = _read_voice_prefs()
        store["users"][str(user_id)] = {
            "provider": cleaned["provider"],
            "voice": cleaned["voice"],
            "updated_at": _current_epoch_seconds(),
        }
        _write_voice_prefs(store)
    return cleaned


DEFAULT_SESSION_STORE_PATH = Path(
    os.environ.get("HOLLY_SESSION_STORE_PATH", "/data/user_sessions.json")
)
_user_session_lock = threading.Lock()
_USER_SESSION_MAX_MESSAGES = 12
_USER_SESSION_TEXT_MAX = 500
_SECRETISH_RE = re.compile(r"(password|token|secret|api[_-]?key|authorization)\s*[:=]\s*\S+", re.I)
_COORD_RE = re.compile(r"\b-?\d{1,3}\.\d{1,2}\s*,\s*-?\d{1,3}\.\d{1,2}\b")


def _user_session_path() -> Path:
    raw = os.environ.get("HOLLY_SESSION_STORE_PATH", "").strip()
    return Path(raw) if raw else DEFAULT_SESSION_STORE_PATH


def _read_user_sessions() -> dict[str, Any]:
    path = _user_session_path()
    if not path.is_file():
        return {"users": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.warning("Unable to read the user session store.")
        return {"users": {}}
    users = payload.get("users") if isinstance(payload, dict) else None
    if not isinstance(users, dict):
        return {"users": {}}
    return {"users": users}


def _write_user_sessions(payload: dict[str, Any]) -> None:
    path = _user_session_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=True, indent=2)
    if path.exists():
        with path.open("r+", encoding="utf-8") as handle:
            handle.write(text)
            handle.truncate()
    else:
        path.write_text(text, encoding="utf-8")


def _sanitize_session_text(value: Any) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    text = _SECRETISH_RE.sub("[redacted]", text)
    text = _COORD_RE.sub("[location]", text)
    if len(text) > _USER_SESSION_TEXT_MAX:
        text = text[:_USER_SESSION_TEXT_MAX].rstrip() + "…"
    return text


def _session_topic(messages: list[dict[str, str]], trade_id: str = "") -> str:
    if trade_id:
        return f"Trade {trade_id}"
    for item in reversed(messages):
        if item.get("role") == "user" and item.get("content"):
            return str(item["content"])[:80]
    return "Previous conversation"


def _session_summary(messages: list[dict[str, str]], trade_id: str = "") -> str:
    topic = _session_topic(messages, trade_id)
    last_assistant = next((item.get("content") or "" for item in reversed(messages) if item.get("role") == "assistant"), "")
    if last_assistant:
        snippet = last_assistant[:70]
        return f"{topic} — {snippet}"
    return topic


def _public_user_session(record: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(record, dict):
        return None
    messages = []
    for item in record.get("messages") or []:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = _sanitize_session_text(item.get("content"))
        if role in {"user", "assistant"} and content:
            messages.append({"role": role, "content": content})
    if not messages:
        return None
    trade_id = _sanitize_trade_id(record.get("trade_id"))
    return {
        "updated_at": int(record.get("updated_at") or 0),
        "summary": _session_summary(messages, trade_id)[:120],
        "topic": _session_topic(messages, trade_id)[:80],
        "trade_id": trade_id or None,
        "messages": messages[-_USER_SESSION_MAX_MESSAGES:],
    }


def _get_user_session(user_id: str | None) -> dict[str, Any] | None:
    if not user_id:
        return None
    with _user_session_lock:
        record = _read_user_sessions()["users"].get(str(user_id))
    return _public_user_session(record)


def _remember_user_session(
    user: dict[str, Any] | None,
    user_text: str,
    assistant_text: str,
    trade_id: str = "",
) -> None:
    if not user or str(user_text or "").startswith("/"):
        return
    user_content = _sanitize_session_text(user_text)
    assistant_content = _sanitize_session_text(assistant_text)
    if not user_content and not assistant_content:
        return
    user_id = str(user.get("user_id") or "")
    if not user_id:
        return
    with _user_session_lock:
        store = _read_user_sessions()
        current = store["users"].get(user_id) or {}
        messages = list((_public_user_session(current) or {}).get("messages") or [])
        if user_content:
            messages.append({"role": "user", "content": user_content})
        if assistant_content:
            messages.append({"role": "assistant", "content": assistant_content})
        messages = messages[-_USER_SESSION_MAX_MESSAGES:]
        stored_trade = _sanitize_trade_id(trade_id) or _sanitize_trade_id(current.get("trade_id"))
        store["users"][user_id] = {
            "updated_at": _current_epoch_seconds(),
            "messages": messages,
            "trade_id": stored_trade,
            "summary": _session_summary(messages, stored_trade),
            "topic": _session_topic(messages, stored_trade),
        }
        _write_user_sessions(store)


def _resumed_chat_prefix(messages: Any = None) -> str:
    if messages is None:
        messages = session.get("resumed_chat") or []
    if not isinstance(messages, list) or not messages:
        return ""
    lines: list[str] = []
    for item in messages[-8:]:
        if not isinstance(item, dict):
            continue
        content = _sanitize_session_text(item.get("content"))
        if not content:
            continue
        role = "User" if item.get("role") == "user" else "Holly"
        lines.append(f"{role}: {content}")
    if not lines:
        return ""
    return "The user resumed a previous conversation. Recent context:\n" + "\n".join(lines)

def _round_coord(value: Any, lo: float, hi: float) -> float:
    number = float(value)
    if not isfinite(number) or number < lo or number > hi:
        raise ValueError("coordinate out of range")
    return round(number, 2)


def _weather_default_location() -> dict[str, Any]:
    def _parse(name: str, default: float, lo: float, hi: float) -> float:
        raw = os.environ.get(name, "").strip()
        try:
            number = float(raw) if raw else default
        except ValueError:
            logger.warning("Ignoring invalid %s and using the default weather location.", name)
            number = default
        try:
            return _round_coord(number, lo, hi)
        except ValueError:
            logger.warning("Ignoring out-of-range %s and using the default weather location.", name)
            return round(default, 2)

    label = os.environ.get("HOLLY_WEATHER_DEFAULT_LABEL", "Cheshire (Northwich)").strip() or "Cheshire (Northwich)"
    if len(label) > 40:
        label = label[:40].rstrip()
    return {
        "lat": _parse("HOLLY_WEATHER_DEFAULT_LAT", 53.26, -90.0, 90.0),
        "lon": _parse("HOLLY_WEATHER_DEFAULT_LON", -2.52, -180.0, 180.0),
        "label": label,
    }


def _day_period(when: datetime | None = None) -> str:
    current = when.astimezone(_LONDON_TZ) if when is not None else datetime.now(_LONDON_TZ)
    hour = current.hour
    if hour < 12:
        return "morning"
    if hour < 18:
        return "afternoon"
    return "evening"


def _login_greeting_text(display_name: str, when: datetime | None = None) -> str:
    name = " ".join(str(display_name or "").split()) or "there"
    if len(name) > 40:
        name = name[:40].rstrip()
    return f"Good {_day_period(when)} {name}. Would you like the market news, prices, or the weather?"


def _parse_weather_coords(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, dict):
        return None
    try:
        return (
            _round_coord(value.get("lat"), -90.0, 90.0),
            _round_coord(value.get("lon"), -180.0, 180.0),
        )
    except (TypeError, ValueError):
        return None


def _is_weather_only_message(text: str) -> bool:
    cleaned = re.sub(r"[?.!]+$", "", " ".join(str(text or "").split()), flags=re.S).strip().lower()
    return any(pattern.fullmatch(cleaned) for pattern in _WEATHER_ONLY_RE)


def _weather_place_label(lat: float, lon: float) -> str:
    default = _weather_default_location()
    if lat == default["lat"] and lon == default["lon"]:
        return str(default["label"])
    return "Your location"


def _lookup_forecast(lat: float, lon: float) -> dict[str, Any]:
    query = urlencode(
        {
            "latitude": f"{lat:.2f}",
            "longitude": f"{lon:.2f}",
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
            "timezone": "auto",
            "forecast_days": 1,
        }
    )
    forecast_url = _validate_outbound_http_url(f"https://api.open-meteo.com/v1/forecast?{query}")
    request = urllib_request.Request(
        forecast_url,
        method="GET",
        headers={
            "Accept": "application/json",
            "User-Agent": "HollyWeatherLookup/1.0",
        },
    )
    try:
        with urllib_request.urlopen(request, timeout=3.5) as response:  # nosec B310 - URL is validated by _validate_outbound_http_url.
            payload = json.loads(response.read().decode("utf-8", errors="ignore") or "{}")
    except Exception as exc:
        raise RuntimeError("Unable to fetch the weather right now.") from exc

    current = payload.get("current") or {}
    units = payload.get("current_units") or {}
    if not current:
        raise RuntimeError("Weather provider did not return current conditions.")

    try:
        weather_code = int(current.get("weather_code", -1))
    except (TypeError, ValueError):
        weather_code = -1

    place = _weather_place_label(lat, lon)
    humidity = current.get("relative_humidity_2m")
    summary = (
        f"{place}: {_WEATHER_CODE_LABELS.get(weather_code, 'Unknown conditions')}, "
        f"{current.get('temperature_2m')}{units.get('temperature_2m', 'C')} "
        f"(feels like {current.get('apparent_temperature')}{units.get('temperature_2m', 'C')}). "
        f"Humidity {humidity}{units.get('relative_humidity_2m', '%')}, "
        f"wind {current.get('wind_speed_10m')} {units.get('wind_speed_10m', 'km/h')}."
    )
    return {
        "ok": True,
        "content": summary,
        "label": place,
    }


# --- weather alerts (evaluation) ---

MET_OFFICE_NW_FEED = (
    "https://www.metoffice.gov.uk/public/data/PWSCache/WarningsRSS/Region/nw"
)
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
USER_AGENT = "HollyWeatherLookup/1.0"

POLL_SECONDS = 600
FETCH_TIMEOUT_SECONDS = 8
QUIET_START_HOUR = 22
QUIET_END_HOUR = 7
RAIN_PROBABILITY_PERCENT = 50
RAIN_AMOUNT_MM = 0.2
ALREADY_RAINING_MM = 0.1
RAIN_COOLDOWN_MINUTES = 90
FROST_AIR_C = 0.0
FROST_APPARENT_C = 0.0
FROST_GROUND_AIR_MAX_C = 2.0
WIND_GUST_MPH = 40.0
WIND_GUST_RISE_MPH = 10.0
WIND_COOLDOWN_MINUTES = 360
THUNDER_CODES = {95, 96, 99}
FROST_ANNOUNCE_FROM_HOUR = 16
OVERNIGHT_START_HOUR = 18
OVERNIGHT_END_HOUR = 8
SOURCE_WEATHER = "Weather"
SOURCE_MET_OFFICE = "Met Office"
DEFAULT_LABEL = "Cheshire"

_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_VALID_RE = re.compile(
    r"valid from\s+(\d{4})\s+([A-Za-z]{3})\s+(\d{1,2})\s+([A-Za-z]{3})"
    r"\s+to\s+(\d{4})\s+([A-Za-z]{3})\s+(\d{1,2})\s+([A-Za-z]{3})",
    re.I,
)
_WARNING_COLOUR_RE = re.compile(r"\b(yellow|amber|red)\b", re.I)
_WARNING_HAZARD_RE = re.compile(
    r"\b(rain|snow|ice|fog|wind|thunderstorms?|thunder|lightning|rain and thunderstorms)\b",
    re.I,
)
_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")


def london_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(LONDON_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=LONDON_TZ)
    return now.astimezone(LONDON_TZ)


def is_quiet_hours(now: datetime | None = None) -> bool:
    current = london_now(now)
    hour = current.hour
    return hour >= QUIET_START_HOUR or hour < QUIET_END_HOUR


def _local_tag(tag: str | None) -> str:
    return (tag or "").split("}")[-1].lower()


def _child_text(parent: ET.Element, *names: str) -> str:
    want = {name.lower() for name in names}
    for child in list(parent):
        if _local_tag(child.tag) in want:
            text = _SPACE_RE.sub(" ", _TAG_RE.sub(" ", "".join(child.itertext()))).strip()
            if text:
                return text
            href = (child.attrib.get("href") or "").strip()
            if href:
                return href
    return ""


def _parse_clock(hhmm: str, day: int, month: int, year: int) -> datetime:
    hour = int(hhmm[:2])
    minute = int(hhmm[2:])
    if hour == 24:
        hour = 0
        return datetime(year, month, day, 0, 0, tzinfo=LONDON_TZ) + timedelta(days=1)
    if hour == 23 and minute == 59:
        return datetime(year, month, day, 23, 59, tzinfo=LONDON_TZ)
    return datetime(year, month, day, hour, minute, tzinfo=LONDON_TZ)


def _resolve_year(month: int, day: int, now: datetime) -> int:
    year = now.year
    candidate = datetime(year, month, day, tzinfo=LONDON_TZ)
    # If the date is more than 5 months in the past, it belongs to next year.
    if (now.replace(tzinfo=LONDON_TZ) - candidate) > timedelta(days=150):
        return year + 1
    return year


def parse_valid_window(description: str, now: datetime | None = None) -> tuple[datetime | None, datetime | None]:
    current = london_now(now)
    match = _VALID_RE.search(description or "")
    if not match:
        return None, None
    start_clock, start_wk, start_day, start_mon, end_clock, end_wk, end_day, end_mon = match.groups()
    start_month = _MONTHS[start_mon.lower()[:3]]
    end_month = _MONTHS[end_mon.lower()[:3]]
    start_year = _resolve_year(start_month, int(start_day), current)
    end_year = _resolve_year(end_month, int(end_day), current)
    if end_month < start_month and end_year == start_year:
        end_year += 1
    start = _parse_clock(start_clock, int(start_day), start_month, start_year)
    end = _parse_clock(end_clock, int(end_day), end_month, end_year)
    return start, end


def _format_clock(when: datetime) -> str:
    hour = when.hour
    minute = when.minute
    if hour == 0 and minute == 0:
        return "midnight"
    if hour == 23 and minute == 59:
        return "midnight"
    suffix = " in the morning" if hour < 12 else (" this afternoon" if hour < 18 else " tonight")
    display_hour = hour % 12 or 12
    if minute == 0:
        return f"{display_hour}{suffix}"
    return f"{display_hour}:{minute:02d}{suffix}"


def format_temperature_c(value: float) -> str:
    number = int(round(value))
    if number == 0:
        return "0 degrees"
    unit = "degree" if abs(number) == 1 else "degrees"
    if number < 0:
        return f"minus {abs(number)} {unit}"
    return f"{number} {unit}"


def format_mph(value: float) -> str:
    number = int(round(value))
    return f"{number} miles an hour"


def parse_met_office_feed(xml_bytes: bytes, now: datetime | None = None) -> list[dict[str, Any]]:
    current = london_now(now)
    if not xml_bytes:
        return []
    root = ET.fromstring(xml_bytes)
    warnings: list[dict[str, Any]] = []
    for el in root.iter():
        if _local_tag(el.tag) not in {"item", "entry"}:
            continue
        title = _child_text(el, "title")
        if not title:
            continue
        description = _child_text(el, "description", "summary", "content")
        link = _child_text(el, "link")
        guid = _child_text(el, "guid", "id") or link or title
        colour_match = _WARNING_COLOUR_RE.search(title) or _WARNING_COLOUR_RE.search(description)
        hazard_match = _WARNING_HAZARD_RE.search(title) or _WARNING_HAZARD_RE.search(description)
        colour = (colour_match.group(1).lower() if colour_match else "yellow")
        hazard = (hazard_match.group(1).lower() if hazard_match else "severe weather")
        if hazard in {"thunderstorm", "thunder", "lightning"}:
            hazard = "thunderstorms"
        valid_from, valid_to = parse_valid_window(description, current)
        warning_id = guid
        id_match = re.search(r"[?&]id=([0-9a-f-]{8,})", link or guid or "", re.I)
        if id_match:
            warning_id = id_match.group(1)
        warnings.append(
            {
                "id": warning_id,
                "title": title,
                "description": description,
                "link": link,
                "colour": colour,
                "hazard": hazard,
                "valid_from": valid_from,
                "valid_to": valid_to,
            }
        )
    return warnings


def official_warning_message(warning: dict[str, Any]) -> str:
    colour = str(warning.get("colour") or "yellow")
    hazard = str(warning.get("hazard") or "severe weather")
    valid_from = warning.get("valid_from")
    valid_to = warning.get("valid_to")
    article = "an" if colour[:1].lower() in {"a", "e", "i", "o", "u"} else "a"
    text = (
        f"The Met Office has issued {article} {colour} warning of {hazard} "
        "for North West England, including Cheshire"
    )
    if isinstance(valid_from, datetime) and isinstance(valid_to, datetime):
        if valid_from.date() == valid_to.date():
            text += f", in force from {_format_clock(valid_from)} until {_format_clock(valid_to)}"
        else:
            text += (
                f", in force from {_format_clock(valid_from)} "
                f"on {valid_from.strftime('%-d %B')} until {_format_clock(valid_to)} "
                f"on {valid_to.strftime('%-d %B')}"
            )
    text += "."
    return text


def official_severity(colour: str) -> str:
    return "watch" if (colour or "").lower() == "yellow" else "alert"


def _parse_local_time(value: str, now: datetime) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed.replace(tzinfo=now.tzinfo or LONDON_TZ)
        except ValueError:
            continue
    return None


def _series(block: dict[str, Any], key: str) -> list[Any]:
    values = (block or {}).get(key)
    return list(values) if isinstance(values, list) else []


def _timed_rows(block: dict[str, Any], now: datetime, *keys: str) -> list[dict[str, Any]]:
    times = _series(block, "time")
    rows: list[dict[str, Any]] = []
    columns = {key: _series(block, key) for key in keys}
    for index, raw in enumerate(times):
        when = _parse_local_time(str(raw), now)
        if when is None:
            continue
        row: dict[str, Any] = {"time": when}
        for key, values in columns.items():
            row[key] = values[index] if index < len(values) else None
        rows.append(row)
    return rows


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number


def overnight_window(now: datetime) -> tuple[datetime, datetime, str]:
    """Return start, end, and the night key (morning date) for the relevant overnight period."""
    current = london_now(now)
    if current.hour < OVERNIGHT_END_HOUR:
        end = current.replace(hour=OVERNIGHT_END_HOUR, minute=0, second=0, microsecond=0)
        start = (end - timedelta(days=1)).replace(hour=OVERNIGHT_START_HOUR)
    else:
        start = current.replace(hour=OVERNIGHT_START_HOUR, minute=0, second=0, microsecond=0)
        end = (start + timedelta(days=1)).replace(hour=OVERNIGHT_END_HOUR, minute=0, second=0, microsecond=0)
    return start, end, end.date().isoformat()


def frost_announce_allowed(now: datetime) -> bool:
    current = london_now(now)
    if is_quiet_hours(current):
        return False
    if current.hour >= FROST_ANNOUNCE_FROM_HOUR:
        return True
    # Morning residual window after quiet hours, until overnight ends.
    return current.hour < OVERNIGHT_END_HOUR


def _min_values(rows: list[dict[str, Any]], start: datetime, end: datetime, key: str) -> float | None:
    values = []
    for row in rows:
        when = row["time"]
        if start <= when <= end:
            number = _as_float(row.get(key))
            if number is not None:
                values.append(number)
    return min(values) if values else None


def evaluate_frost(hourly_rows: list[dict[str, Any]], now: datetime) -> dict[str, Any] | None:
    start, end, night_key = overnight_window(now)
    air_min = _min_values(hourly_rows, start, end, "temperature_2m")
    apparent_min = _min_values(hourly_rows, start, end, "apparent_temperature")
    if air_min is None and apparent_min is None:
        return None
    air = air_min if air_min is not None else 99.0
    apparent = apparent_min if apparent_min is not None else 99.0
    ground_frost = apparent <= FROST_APPARENT_C and air <= FROST_GROUND_AIR_MAX_C
    air_frost = air <= FROST_AIR_C
    if not air_frost and not ground_frost:
        return None
    lowest = min(v for v in (air_min, apparent_min) if v is not None)
    if air_frost:
        body = (
            f"Frost or ice is likely overnight in {DEFAULT_LABEL}. "
            f"Temperatures could fall to {format_temperature_c(air)}."
        )
    else:
        body = (
            f"A ground frost is likely overnight in {DEFAULT_LABEL}. "
            f"The air temperature stays around {format_temperature_c(air)}, "
            f"but it could feel like {format_temperature_c(apparent)}."
        )
    return {
        "kind": "frost",
        "key": f"frost:{night_key}",
        "source": SOURCE_WEATHER,
        "severity": "watch",
        "body": body,
        "lowest": lowest,
        "expires_at": end.timestamp(),
        "official": False,
    }


def _current_precip(forecast: dict[str, Any]) -> float:
    current = forecast.get("current") or {}
    amount = _as_float(current.get("precipitation"))
    return amount if amount is not None else 0.0


def evaluate_rain(forecast: dict[str, Any], now: datetime) -> dict[str, Any] | None:
    current = london_now(now)
    if _current_precip(forecast) >= ALREADY_RAINING_MM:
        return None
    horizon = current + timedelta(hours=1)
    minutely = _timed_rows(
        forecast.get("minutely_15") or {},
        current,
        "precipitation",
        "precipitation_probability",
        "weather_code",
    )
    hourly = _timed_rows(
        forecast.get("hourly") or {},
        current,
        "precipitation",
        "precipitation_probability",
        "weather_code",
    )
    rows = minutely or hourly
    start_row = None
    for row in rows:
        when = row["time"]
        if when <= current:
            continue
        if when > horizon:
            break
        amount = _as_float(row.get("precipitation")) or 0.0
        probability = _as_float(row.get("precipitation_probability")) or 0.0
        if amount >= RAIN_AMOUNT_MM and probability >= RAIN_PROBABILITY_PERCENT:
            start_row = row
            break
    if start_row is None:
        return None
    when = start_row["time"]
    body = f"Rain is due to start in {DEFAULT_LABEL} within the hour, around {_format_clock(when)}."
    return {
        "kind": "rain",
        "key": "rain",
        "source": SOURCE_WEATHER,
        "severity": "watch",
        "body": body,
        "expires_at": (when + timedelta(minutes=RAIN_COOLDOWN_MINUTES)).timestamp(),
        "official": False,
    }


def evaluate_wind_or_storm(forecast: dict[str, Any], now: datetime) -> dict[str, Any] | None:
    current = london_now(now)
    horizon = current + timedelta(hours=3)
    current_block = forecast.get("current") or {}
    current_gust = _as_float(current_block.get("wind_gusts_10m")) or 0.0
    try:
        current_code = int(current_block.get("weather_code", -1))
    except (TypeError, ValueError):
        current_code = -1
    hourly = _timed_rows(
        forecast.get("hourly") or {},
        current,
        "wind_gusts_10m",
        "weather_code",
    )
    peak_gust = current_gust
    thunder_at = current if current_code in THUNDER_CODES else None
    gust_at = current if current_gust >= WIND_GUST_MPH else None
    for row in hourly:
        when = row["time"]
        if when < current:
            continue
        if when > horizon:
            break
        gust = _as_float(row.get("wind_gusts_10m")) or 0.0
        if gust > peak_gust:
            peak_gust = gust
            if gust >= WIND_GUST_MPH and gust_at is None:
                gust_at = when
        try:
            code = int(row.get("weather_code", -1))
        except (TypeError, ValueError):
            code = -1
        if code in THUNDER_CODES and thunder_at is None:
            thunder_at = when
    if thunder_at is None and (gust_at is None and peak_gust < WIND_GUST_MPH):
        return None
    if thunder_at is not None and peak_gust >= WIND_GUST_MPH:
        kind = "storm"
        body = (
            f"Thunderstorms are likely in {DEFAULT_LABEL}, "
            f"with gusts of around {format_mph(peak_gust)}."
        )
        key = "storm"
    elif thunder_at is not None:
        kind = "storm"
        body = f"Thunderstorms are likely in {DEFAULT_LABEL}."
        key = "storm"
    else:
        kind = "wind"
        body = (
            f"Strong winds are expected in {DEFAULT_LABEL}, "
            f"with gusts of around {format_mph(peak_gust)}."
        )
        key = "wind"
    return {
        "kind": kind,
        "key": key,
        "source": SOURCE_WEATHER,
        "severity": "alert" if kind == "storm" or peak_gust >= 50 else "watch",
        "body": body,
        "gusts": peak_gust,
        "expires_at": (current + timedelta(minutes=WIND_COOLDOWN_MINUTES)).timestamp(),
        "official": False,
    }


def evaluate_official_warnings(
    warnings: list[dict[str, Any]], now: datetime
) -> list[dict[str, Any]]:
    current = london_now(now)
    alerts: list[dict[str, Any]] = []
    for warning in warnings:
        valid_to = warning.get("valid_to")
        if isinstance(valid_to, datetime) and valid_to < current:
            continue
        expires = valid_to.timestamp() if isinstance(valid_to, datetime) else (
            current + timedelta(hours=24)
        ).timestamp()
        alerts.append(
            {
                "kind": "metoffice",
                "key": f"metoffice:{warning.get('id')}",
                "source": SOURCE_MET_OFFICE,
                "severity": official_severity(str(warning.get("colour") or "yellow")),
                "body": official_warning_message(warning),
                "link": warning.get("link") or "",
                "expires_at": expires,
                "official": True,
            }
        )
    return alerts


def _seen_active(state: dict[str, Any], key: str, now_ts: float) -> dict[str, Any] | None:
    seen = state.get("seen") or {}
    item = seen.get(key)
    if not isinstance(item, dict):
        return None
    expires_at = _as_float(item.get("expires_at")) or 0.0
    if expires_at and expires_at <= now_ts:
        return None
    return item


def should_emit(
    candidate: dict[str, Any],
    state: dict[str, Any],
    now: datetime,
    *,
    force: bool = False,
) -> bool:
    if force:
        return True
    current = london_now(now)
    if not candidate.get("official") and is_quiet_hours(current):
        return False
    if candidate.get("kind") == "frost" and not frost_announce_allowed(current) and not candidate.get("official"):
        return False
    now_ts = current.timestamp()
    existing = _seen_active(state, str(candidate.get("key") or ""), now_ts)
    if existing is None:
        return True
    if candidate.get("kind") in {"wind", "storm"}:
        previous_gusts = _as_float(existing.get("gusts")) or 0.0
        new_gusts = _as_float(candidate.get("gusts")) or 0.0
        if new_gusts >= previous_gusts + WIND_GUST_RISE_MPH:
            return True
        if candidate.get("kind") == "storm" and existing.get("kind") == "wind":
            return True
    return False


def remember(state: dict[str, Any], candidate: dict[str, Any], now: datetime) -> dict[str, Any]:
    current = london_now(now)
    seen = dict(state.get("seen") or {})
    now_ts = current.timestamp()
    stale = [
        key
        for key, item in seen.items()
        if not isinstance(item, dict) or (_as_float(item.get("expires_at")) or 0.0) <= now_ts
    ]
    for key in stale:
        seen.pop(key, None)
    seen[str(candidate["key"])] = {
        "kind": candidate.get("kind"),
        "expires_at": candidate.get("expires_at") or (now_ts + 3600),
        "gusts": candidate.get("gusts"),
        "body": candidate.get("body"),
    }
    updated = dict(state)
    updated["seen"] = seen
    updated["updated_at"] = current.isoformat()
    return updated


def evaluate_alerts(
    *,
    now: datetime,
    forecast: dict[str, Any] | None,
    warnings: list[dict[str, Any]] | None,
    state: dict[str, Any] | None = None,
    force_kind: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    current = london_now(now)
    current_state = dict(state or {})
    current_state.setdefault("seen", {})
    candidates: list[dict[str, Any]] = []
    candidates.extend(evaluate_official_warnings(warnings or [], current))
    if forecast:
        rain = evaluate_rain(forecast, current)
        if rain:
            candidates.append(rain)
        frost = evaluate_frost(
            _timed_rows(
                forecast.get("hourly") or {},
                current,
                "temperature_2m",
                "apparent_temperature",
            ),
            current,
        )
        if frost:
            candidates.append(frost)
        wind = evaluate_wind_or_storm(forecast, current)
        if wind:
            candidates.append(wind)

    emitted: list[dict[str, Any]] = []
    for candidate in candidates:
        if force_kind and candidate.get("kind") != force_kind:
            continue
        if should_emit(candidate, current_state, current, force=bool(force_kind)):
            emitted.append(candidate)
            current_state = remember(current_state, candidate, current)
    return emitted, current_state


FORCE_SAMPLES = {
    "metoffice": {
        "kind": "metoffice",
        "source": SOURCE_MET_OFFICE,
        "severity": "watch",
        "body": (
            "The Met Office has issued a yellow warning of wind for North West England, "
            "including Cheshire, in force until 11 tonight."
        ),
        "link": "https://www.metoffice.gov.uk/weather/warnings-and-advice/uk-warnings",
        "official": True,
    },
    "rain": {
        "kind": "rain",
        "source": SOURCE_WEATHER,
        "severity": "watch",
        "body": "Rain is due to start in Cheshire within the hour.",
        "official": False,
    },
    "frost": {
        "kind": "frost",
        "source": SOURCE_WEATHER,
        "severity": "watch",
        "body": (
            "Frost or ice is likely overnight in Cheshire. "
            "Temperatures could fall to minus 1 degree."
        ),
        "official": False,
    },
    "wind": {
        "kind": "wind",
        "source": SOURCE_WEATHER,
        "severity": "watch",
        "body": "Strong winds are expected in Cheshire, with gusts of around 45 miles an hour.",
        "official": False,
    },
    "storm": {
        "kind": "storm",
        "source": SOURCE_WEATHER,
        "severity": "alert",
        "body": (
            "Thunderstorms are likely in Cheshire this afternoon, "
            "with gusts of around 40 miles an hour."
        ),
        "official": False,
    },
}


def force_sample(kind: str) -> dict[str, Any]:
    sample = FORCE_SAMPLES.get((kind or "").strip().lower())
    if not sample:
        raise ValueError("Unknown weather alert type.")
    return dict(sample)


def fetch_url(url: str, timeout: int = FETCH_TIMEOUT_SECONDS) -> bytes:
    request = urllib_request.Request(
        url,
        method="GET",
        headers={
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, application/json, */*",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib_request.urlopen(request, timeout=timeout) as response:  # nosec B310 - URL is a fixed provider.
        if int(response.status) >= 400:
            raise RuntimeError(f"HTTP {response.status}")
        return response.read()


def fetch_met_office_warnings(now: datetime | None = None, opener: Callable[[str], bytes] | None = None) -> list[dict[str, Any]]:
    getter = opener or fetch_url
    body = getter(MET_OFFICE_NW_FEED)
    return parse_met_office_feed(body, now)


def fetch_open_meteo(lat: float, lon: float, opener: Callable[[str], bytes] | None = None) -> dict[str, Any]:
    query = urlencode(
        {
            "latitude": f"{lat:.2f}",
            "longitude": f"{lon:.2f}",
            "current": "temperature_2m,apparent_temperature,weather_code,precipitation,precipitation_probability,wind_speed_10m,wind_gusts_10m",
            "minutely_15": "precipitation,precipitation_probability,weather_code,wind_gusts_10m",
            "hourly": "temperature_2m,apparent_temperature,precipitation,precipitation_probability,weather_code,wind_speed_10m,wind_gusts_10m",
            "forecast_days": 2,
            "forecast_minutely_15": 8,
            "timezone": "Europe/London",
            "wind_speed_unit": "mph",
            "temperature_unit": "celsius",
        }
    )
    url = f"{OPEN_METEO_FORECAST_URL}?{query}"
    getter = opener or fetch_url
    payload = json.loads(getter(url).decode("utf-8", errors="replace") or "{}")
    if not isinstance(payload, dict):
        raise RuntimeError("Open-Meteo returned an unexpected payload.")
    return payload


def poll_weather_alerts(
    *,
    now: datetime | None = None,
    lat: float,
    lon: float,
    state: dict[str, Any] | None = None,
    forecast: dict[str, Any] | None = None,
    warnings: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    current = london_now(now)
    meta: dict[str, Any] = {
        "polled_at": current.isoformat(),
        "quiet_hours": is_quiet_hours(current),
        "errors": [],
    }
    if warnings is None:
        try:
            warnings = fetch_met_office_warnings(current)
        except (OSError, ValueError, RuntimeError, urllib_error.URLError, ET.ParseError) as exc:
            warnings = []
            meta["errors"].append(f"metoffice:{type(exc).__name__}")
            log.warning("Met Office warnings fetch failed: %s", type(exc).__name__)
    if forecast is None:
        try:
            forecast = fetch_open_meteo(lat, lon)
        except (OSError, ValueError, RuntimeError, urllib_error.URLError, json.JSONDecodeError) as exc:
            forecast = {}
            meta["errors"].append(f"open-meteo:{type(exc).__name__}")
            log.warning("Open-Meteo forecast fetch failed: %s", type(exc).__name__)
    alerts, new_state = evaluate_alerts(
        now=current,
        forecast=forecast,
        warnings=warnings,
        state=state,
    )
    meta["warning_count"] = len(warnings or [])
    meta["candidate_kinds"] = [alert["kind"] for alert in alerts]
    new_state["last_poll_at"] = current.isoformat()
    new_state["last_error"] = ", ".join(meta["errors"])
    return alerts, new_state, meta


# --- holly weather alerts wiring (holly-test only) ---

WEATHER_ALERT_STATE_PATH = Path(
    os.environ.get("HOLLY_WEATHER_ALERT_STATE", "/data/weather_alerts_state.json")
)
_weather_alert_lock = threading.Lock()
_weather_alert_thread: threading.Thread | None = None
_weather_alert_last_meta: dict[str, Any] = {}


def _weather_alerts_enabled() -> bool:
    raw = os.environ.get("HOLLY_WEATHER_ALERTS_ENABLED")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    flag_path = Path(os.environ.get("HOLLY_WEATHER_ALERTS_FLAG", "/data/weather_alerts.enabled"))
    try:
        if flag_path.is_file():
            text = flag_path.read_text(encoding="utf-8").strip().splitlines()
            value = text[0].strip().lower() if text else ""
            if value in {"1", "true", "yes", "on"}:
                return True
            if value in {"0", "false", "no", "off"}:
                return False
    except OSError:
        logger.warning("Unable to read the weather alerts enabled flag.")
    return True


def _read_weather_alert_state() -> dict[str, Any]:
    path = WEATHER_ALERT_STATE_PATH
    if not path.is_file():
        return {"seen": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.warning("Unable to read the weather alert state file.")
        return {"seen": {}}
    if not isinstance(payload, dict):
        return {"seen": {}}
    if not isinstance(payload.get("seen"), dict):
        payload["seen"] = {}
    return payload


def _write_weather_alert_state(payload: dict[str, Any]) -> None:
    path = WEATHER_ALERT_STATE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=True, indent=2)
    if not text.endswith("\n"):
        text += "\n"
    if path.exists():
        with path.open("r+", encoding="utf-8") as handle:
            handle.write(text)
            handle.truncate()
        return
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)


def _emit_announce_event(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("JSON object required.")
    source = _sanitize_announce_text(payload.get("source"), "")
    if not source or not ANNOUNCE_SOURCE_RE.match(source):
        raise ValueError("A valid source is required.")
    severity = str(payload.get("severity") or "alert").strip().lower()
    if severity not in ANNOUNCE_SEVERITIES:
        raise ValueError("severity must be info, watch, or alert.")
    title = _sanitize_announce_text(payload.get("title"))
    body = _sanitize_announce_text(
        payload.get("body") or payload.get("text") or payload.get("message") or title
    )
    if not body:
        raise ValueError("A title or body is required.")
    event_id = _sanitize_announce_text(payload.get("id") or uuid.uuid4().hex)
    if not _remember_announce_id(event_id):
        return {"ok": True, "duplicate": True, "id": event_id, "delivered_to": 0}
    speak = _default_speak(source, payload.get("speak"))
    link = _sanitize_announce_link(payload.get("link") or payload.get("url"))
    trade_id = _sanitize_trade_id(payload.get("trade_id"))
    speak_text = _sanitize_announce_text(payload.get("speak_text") or body)
    speak_text = _strip_urls(speak_text)
    time_iso, time_label = _london_now()
    event = {
        "type": "announce",
        "id": event_id,
        "source": source,
        "severity": severity,
        "title": title,
        "body": body,
        "text": speak_text or body,
        "speak_text": speak_text or body,
        "speak": speak,
        "link": link,
        "time": time_iso,
        "time_label": time_label,
    }
    if trade_id:
        event["trade_id"] = trade_id
    delivered = _publish_announce(event)
    logger.info(
        "Announce accepted id=%s source=%s severity=%s speak=%s listeners=%s",
        event_id,
        source,
        severity,
        speak,
        delivered,
    )
    return {
        "ok": True,
        "id": event_id,
        "speak": speak,
        "delivered_to": delivered,
        "link": link,
        "trade_id": trade_id,
        "time": time_iso,
        "time_label": time_label,
        "body": body,
        "source": source,
        "severity": severity,
    }


def _publish_weather_alerts(alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    published: list[dict[str, Any]] = []
    for alert in alerts:
        event_id = str(alert.get("id") or "").strip() or f"weather-{alert.get('kind')}-{uuid.uuid4().hex[:12]}"
        result = _emit_announce_event(
            {
                "id": event_id,
                "source": alert.get("source") or SOURCE_WEATHER,
                "severity": alert.get("severity") or "watch",
                "body": alert.get("body"),
                "speak_text": alert.get("speak_text") or alert.get("body"),
                "speak": True,
                "link": alert.get("link") or "",
            }
        )
        published.append({**alert, "id": result.get("id") or event_id, "announce": result})
    return published


def _run_weather_alert_poll(*, force_kind: str | None = None) -> dict[str, Any]:
    global _weather_alert_last_meta
    if force_kind:
        sample = force_sample(force_kind)
        sample["id"] = f"weather-force-{force_kind}-{uuid.uuid4().hex[:10]}"
        published = _publish_weather_alerts([sample])
        meta = {"forced": force_kind, "emitted": len(published), "quiet_hours": is_quiet_hours()}
        _weather_alert_last_meta = dict(meta)
        return {"ok": True, "alerts": published, "meta": meta}
    location = _weather_default_location()
    with _weather_alert_lock:
        state = _read_weather_alert_state()
        alerts, new_state, meta = poll_weather_alerts(
            lat=location["lat"],
            lon=location["lon"],
            state=state,
        )
        published = _publish_weather_alerts(alerts)
        _write_weather_alert_state(new_state)
        summary = {
            **meta,
            "emitted": len(published),
            "location": location["label"],
        }
        _weather_alert_last_meta = summary
        return {
            "ok": True,
            "alerts": published,
            "meta": summary,
            "state": {
                "last_poll_at": new_state.get("last_poll_at"),
                "last_error": new_state.get("last_error"),
                "seen_count": len(new_state.get("seen") or {}),
            },
        }


def _weather_alert_loop() -> None:
    time.sleep(20)
    while True:
        try:
            if _weather_alerts_enabled():
                result = _run_weather_alert_poll()
                logger.info(
                    "Weather alert poll emitted=%s quiet=%s errors=%s",
                    len(result.get("alerts") or []),
                    (result.get("meta") or {}).get("quiet_hours"),
                    (result.get("meta") or {}).get("errors") or "-",
                )
        except Exception:
            logger.exception("Weather alert poll failed.")
        time.sleep(max(60, POLL_SECONDS))


def _start_weather_alert_thread() -> None:
    global _weather_alert_thread
    if not _weather_alerts_enabled():
        logger.info("Weather alert poller is disabled.")
        return
    if _weather_alert_thread is not None and _weather_alert_thread.is_alive():
        return
    _weather_alert_thread = threading.Thread(
        target=_weather_alert_loop,
        name="holly-weather-alerts",
        daemon=True,
    )
    _weather_alert_thread.start()
    logger.info("Weather alert poller started.")


def _weather_alert_thresholds() -> dict[str, Any]:
    return {
        "rain_probability_percent": RAIN_PROBABILITY_PERCENT,
        "rain_amount_mm": RAIN_AMOUNT_MM,
        "frost_air_c": FROST_AIR_C,
        "frost_apparent_c": FROST_APPARENT_C,
        "wind_gust_mph": WIND_GUST_MPH,
        "thunder_codes": sorted(THUNDER_CODES),
        "quiet_hours": f"{QUIET_START_HOUR:02d}:00-{QUIET_END_HOUR:02d}:00 Europe/London, official warnings excepted",
        "poll_seconds": POLL_SECONDS,
    }


def _dry_run_weather_alerts(*, scenario: str = "live", as_of: datetime | None = None) -> dict[str, Any]:
    """Evaluate weather alerts without publishing or writing state."""
    current = london_now(as_of)
    location = _weather_default_location()
    preview_state: dict[str, Any] = {"seen": {}}
    if scenario == "quiet_hours":
        current = current.replace(hour=23, minute=30, second=0, microsecond=0)
        rain_at = (current + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M")
        frost_at = (current + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M")
        forecast = {
            "current": {
                "precipitation": 0.0,
                "wind_gusts_10m": 41,
                "weather_code": 3,
                "temperature_2m": 4.0,
            },
            "minutely_15": {
                "time": [current.strftime("%Y-%m-%dT%H:%M"), rain_at],
                "precipitation": [0.0, 0.6],
                "precipitation_probability": [10, 80],
            },
            "hourly": {
                "time": [current.strftime("%Y-%m-%dT%H:%M"), frost_at],
                "temperature_2m": [4.0, -1.5],
                "apparent_temperature": [1.0, -3.0],
                "precipitation": [0.0, 0.0],
                "precipitation_probability": [10, 10],
                "weather_code": [3, 3],
                "wind_gusts_10m": [41, 20],
            },
        }
        warnings = parse_met_office_feed(
            (
                '<?xml version="1.0"?><rss version="2.0"><channel>'
                "<item><title>Yellow warning of wind affecting North West England</title>"
                "<link>https://www.metoffice.gov.uk/weather/warnings-and-advice/uk-warnings</link>"
                "<description>Yellow warning of wind affecting North West England: Cheshire "
                "valid from 2200 Tue 24 Nov to 0800 Wed 25 Nov</description>"
                "<guid>dry-run-official-wind</guid></item></channel></rss>"
            ).encode("utf-8"),
            current,
        )
        alerts, _state, meta = poll_weather_alerts(
            now=current,
            lat=location["lat"],
            lon=location["lon"],
            state=preview_state,
            forecast=forecast,
            warnings=warnings,
        )
        meta["scenario"] = "quiet_hours"
        meta["simulated_at"] = current.isoformat()
    else:
        alerts, _state, meta = poll_weather_alerts(
            now=current,
            lat=location["lat"],
            lon=location["lon"],
            state=preview_state,
        )
        meta["scenario"] = "live"
    return {
        "ok": True,
        "published": False,
        "spoke": False,
        "quiet_hours": is_quiet_hours(current),
        "simulated_at": current.isoformat(),
        "scenario": scenario,
        "would_announce": [
            {
                "kind": item.get("kind"),
                "source": item.get("source"),
                "severity": item.get("severity"),
                "body": item.get("body"),
                "official": bool(item.get("official")),
            }
            for item in alerts
        ],
        "would_announce_kinds": [item.get("kind") for item in alerts],
        "official_would_speak": [item.get("kind") for item in alerts if item.get("official")],
        "local_would_speak": [item.get("kind") for item in alerts if not item.get("official")],
        "meta": meta,
        "location": {
            "lat": location["lat"],
            "lon": location["lon"],
            "label": location["label"],
        },
    }


MARKET_API_URL = os.environ.get("MARKET_API_URL", "http://holly-voice:8095").rstrip("/")
MARKET_API_KEY_FILE = os.environ.get("MARKET_API_KEY_FILE", "/data/market-api.key")
_MARKET_API_TIMEOUT_SECONDS = 8


def _load_market_api_key() -> str:
    env_key = (os.environ.get("MARKET_API_KEY") or "").strip()
    if env_key:
        return env_key
    path = Path(MARKET_API_KEY_FILE)
    try:
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    except OSError:
        logger.warning("Market API key file could not be read.")
    return ""


def _market_api_configured() -> bool:
    parsed = urlparse(MARKET_API_URL)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc) and bool(_load_market_api_key())


def _public_amount(value: Any, digits: int = 5) -> float | None:
    if value is None or value == "":
        return None
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


def _public_text(value: Any, limit: int = 80) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        return text[:limit].rstrip()
    return text


def _public_open_positions(payload: dict[str, Any]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for row in payload.get("positions") or []:
        if not isinstance(row, dict):
            continue
        items.append(
            {
                "trade_id": _public_text(row.get("trade_id"), 120),
                "source": _public_text(row.get("source"), 24),
                "deal_id": _public_text(row.get("deal_id"), 80),
                "symbol": _public_text(row.get("symbol"), 32),
                "direction": _public_text(row.get("direction"), 12),
                "size": _public_amount(row.get("size"), 5),
                "level": _public_amount(row.get("level") if row.get("level") is not None else row.get("entry"), 5),
                "entry": _public_amount(row.get("entry"), 5),
                "opened_at": _public_text(row.get("opened_at"), 40),
                "updated_at": _public_text(row.get("updated_at"), 40),
                "mark": _public_amount(row.get("mark"), 5),
                "unrealized_pnl": _public_amount(row.get("unrealized_pnl"), 2),
                "currency": _public_text(row.get("currency"), 8),
                "sync_age_seconds": _public_amount(row.get("sync_age_seconds"), 0),
            }
        )
    sync_age = _public_amount(payload.get("sync_age_seconds"), 0)
    return {"ok": True, "count": len(items), "sync_age_seconds": sync_age, "positions": items}


def _public_recent_closed(payload: dict[str, Any]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for row in payload.get("trades") or []:
        if not isinstance(row, dict):
            continue
        items.append(
            {
                "trade_id": _public_text(row.get("trade_id"), 120),
                "symbol": _public_text(row.get("symbol"), 32),
                "direction": _public_text(row.get("direction"), 12),
                "entry": _public_amount(row.get("entry"), 5),
                "exit": _public_amount(row.get("exit"), 5),
                "realized_pnl": _public_amount(row.get("realized_pnl"), 2),
                "currency": _public_text(row.get("currency"), 8),
                "closed_at": _public_text(row.get("closed_at"), 40),
            }
        )
    limit = _public_amount(payload.get("limit"), 0)
    days = _public_amount(payload.get("days"), 0)
    body = {"ok": True, "count": len(items), "limit": limit, "trades": items}
    if days:
        body["days"] = int(days)
    return body



def _market_api_get_status(path: str, query: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    """GET a market-api path and return (status, payload). Never logs the key or body."""
    if not path.startswith("/v1/"):
        raise RuntimeError("Market API path is invalid.")
    parsed = urlparse(MARKET_API_URL)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RuntimeError("Market API is not configured.")
    key = _load_market_api_key()
    if not key:
        raise RuntimeError("Market API is not configured.")
    url = MARKET_API_URL + path
    if query:
        url = f"{url}?{urlencode(query)}"
    request = urllib_request.Request(
        url,
        method="GET",
        headers={
            "Accept": "application/json",
            "X-API-Key": key,
        },
    )
    try:
        with urllib_request.urlopen(request, timeout=_MARKET_API_TIMEOUT_SECONDS) as response:  # nosec B310 - URL is a configured internal service, not user-supplied.
            raw = response.read().decode("utf-8", errors="replace")
            status = int(response.status)
    except urllib_error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        status = int(exc.code)
    except urllib_error.URLError as exc:
        logger.warning("Market API is unreachable.")
        raise RuntimeError("Market API is unreachable.") from exc
    try:
        payload = json.loads(raw) if raw else {}
    except json.JSONDecodeError as exc:
        logger.warning("Market API returned a non-JSON body (HTTP %s).", status)
        raise RuntimeError("Market API request failed.") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("Market API request failed.")
    return status, payload


def _public_review_chart(payload: dict[str, Any]) -> dict[str, Any]:
    def amount(value: Any, digits: int = 5) -> float | None:
        return _public_amount(value, digits)

    candles: list[dict[str, Any]] = []
    for row in payload.get("candles") or []:
        if not isinstance(row, dict):
            continue
        epoch = amount(row.get("epoch"), 0)
        if epoch is None:
            continue
        candles.append(
            {
                "epoch": int(epoch),
                "o": amount(row.get("o"), 5),
                "h": amount(row.get("h"), 5),
                "l": amount(row.get("l"), 5),
                "c": amount(row.get("c"), 5),
                "v": amount(row.get("v"), 4),
            }
        )
        if len(candles) >= 2000:
            break
    levels: list[dict[str, Any]] = []
    for row in payload.get("levels") or []:
        if not isinstance(row, dict):
            continue
        price = amount(row.get("price"), 5)
        if price is None:
            continue
        item = {
            "id": _public_text(row.get("id"), 40),
            "price": price,
            "label": _public_text(row.get("label"), 80),
            "derived": bool(row.get("derived")),
        }
        if row.get("source"):
            item["source"] = _public_text(row.get("source"), 160)
        levels.append(item)
    window = payload.get("window") if isinstance(payload.get("window"), dict) else {}
    coverage = payload.get("coverage") if isinstance(payload.get("coverage"), dict) else {}
    excursions_in = payload.get("excursions") if isinstance(payload.get("excursions"), dict) else None
    excursions = None
    if excursions_in:
        excursions = {
            "mfe": amount(excursions_in.get("mfe"), 5),
            "mae": amount(excursions_in.get("mae"), 5),
            "mfe_atr": amount(excursions_in.get("mfe_atr"), 3),
            "mae_atr": amount(excursions_in.get("mae_atr"), 3),
            "mfe_london": _public_text(excursions_in.get("mfe_london"), 40),
            "mae_london": _public_text(excursions_in.get("mae_london"), 40),
            "mfe_epoch": int(amount(excursions_in.get("mfe_epoch"), 0) or 0) or None,
            "mae_epoch": int(amount(excursions_in.get("mae_epoch"), 0) or 0) or None,
            "mfe_price": amount(excursions_in.get("mfe_price"), 5),
            "mae_price": amount(excursions_in.get("mae_price"), 5),
        }
    rule_in = payload.get("rule") if isinstance(payload.get("rule"), dict) else None
    rule = None
    if rule_in:
        rule = {
            "id": _public_text(rule_in.get("id"), 32),
            "name": _public_text(rule_in.get("name"), 40),
        }
    range_in = payload.get("range") if isinstance(payload.get("range"), dict) else {}
    range_bands: list[dict[str, Any]] = []
    for row in range_in.get("bands") or []:
        if not isinstance(row, dict):
            continue
        high = amount(row.get("high"), 5)
        low = amount(row.get("low"), 5)
        if high is None and low is None:
            continue
        band = {
            "id": _public_text(row.get("id"), 40),
            "label": _public_text(row.get("label"), 80),
            "derived": bool(row.get("derived")),
        }
        if high is not None:
            band["high"] = high
        if low is not None:
            band["low"] = low
        mid = amount(row.get("mid"), 5)
        if mid is not None:
            band["mid"] = mid
            band["mid_derived"] = bool(row.get("mid_derived"))
            if row.get("mid_source"):
                band["mid_source"] = _public_text(row.get("mid_source"), 160)
        if row.get("from_epoch") is not None:
            band["from_epoch"] = int(amount(row.get("from_epoch"), 0) or 0) or None
        if row.get("to_epoch") is not None:
            band["to_epoch"] = int(amount(row.get("to_epoch"), 0) or 0) or None
        if row.get("from_london"):
            band["from_london"] = _public_text(row.get("from_london"), 40)
        if row.get("to_london"):
            band["to_london"] = _public_text(row.get("to_london"), 40)
        if row.get("source"):
            band["source"] = _public_text(row.get("source"), 160)
        range_bands.append(band)
        if len(range_bands) >= 8:
            break
    body: dict[str, Any] = {
        "ok": True,
        "trade_id": _public_text(payload.get("trade_id"), 120),
        "symbol": _public_text(payload.get("symbol"), 32),
        "strategy": _public_text(payload.get("strategy"), 32),
        "rule": rule,
        "state": _public_text(payload.get("state"), 40),
        "direction": _public_text(payload.get("direction"), 12),
        "entry": amount(payload.get("entry"), 5),
        "exit": amount(payload.get("exit"), 5),
        "entry_time": int(amount(payload.get("entry_time"), 0) or 0) or None,
        "exit_time": int(amount(payload.get("exit_time"), 0) or 0) or None,
        "entry_london": _public_text(payload.get("entry_london"), 40),
        "exit_london": _public_text(payload.get("exit_london"), 40),
        "close_reason": _public_text(payload.get("close_reason"), 40),
        "exit_kind": _public_text(payload.get("exit_kind"), 20),
        "window": {
            "from": int(amount(window.get("from"), 0) or 0) or None,
            "to": int(amount(window.get("to"), 0) or 0) or None,
            "pad_seconds": int(amount(window.get("pad_seconds"), 0) or 0) or None,
            "bar_seconds": int(amount(window.get("bar_seconds"), 0) or 0) or None,
            "from_london": _public_text(window.get("from_london"), 40),
            "to_london": _public_text(window.get("to_london"), 40),
        },
        "candles": candles,
        "levels": levels,
        "range": {"bands": range_bands},
        "coverage": {
            "bar_seconds": int(amount(coverage.get("bar_seconds"), 0) or 0) or None,
            "samples": int(amount(coverage.get("samples"), 0) or 0) if coverage.get("samples") is not None else None,
            "bars": int(amount(coverage.get("bars"), 0) or 0) if coverage.get("bars") is not None else None,
            "expected_bars": int(amount(coverage.get("expected_bars"), 0) or 0) if coverage.get("expected_bars") is not None else None,
            "missing_bars": int(amount(coverage.get("missing_bars"), 0) or 0) if coverage.get("missing_bars") is not None else None,
            "largest_gap_seconds": int(amount(coverage.get("largest_gap_seconds"), 0) or 0) or None,
        },
    }
    if excursions:
        body["excursions"] = excursions
    pnl = amount(payload.get("pnl"), 2)
    if pnl is not None:
        body["pnl"] = pnl
    currency = _public_text(payload.get("pnl_currency") or payload.get("currency"), 8)
    if currency:
        body["pnl_currency"] = currency
    return body


def _market_api_get(path: str, query: dict[str, Any] | None = None) -> dict[str, Any]:
    if not path.startswith("/v1/"):
        raise RuntimeError("Market API path is invalid.")
    parsed = urlparse(MARKET_API_URL)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RuntimeError("Market API is not configured.")
    key = _load_market_api_key()
    if not key:
        raise RuntimeError("Market API is not configured.")
    url = MARKET_API_URL + path
    if query:
        url = f"{url}?{urlencode(query)}"
    request = urllib_request.Request(
        url,
        method="GET",
        headers={
            "Accept": "application/json",
            "X-API-Key": key,
        },
    )
    try:
        with urllib_request.urlopen(request, timeout=_MARKET_API_TIMEOUT_SECONDS) as response:  # nosec B310 - URL is a configured internal service, not user-supplied.
            raw = response.read().decode("utf-8", errors="replace")
            status = int(response.status)
    except urllib_error.HTTPError as exc:
        logger.warning("Market API request failed with HTTP %s.", exc.code)
        raise RuntimeError("Market API request failed.") from exc
    except urllib_error.URLError as exc:
        logger.warning("Market API is unreachable.")
        raise RuntimeError("Market API is unreachable.") from exc
    if status >= 400:
        raise RuntimeError("Market API request failed.")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Market API returned an unexpected payload.") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("Market API returned an unexpected payload.")
    return payload


def _resolved_weather_coords(requested: tuple[float, float] | None) -> tuple[float, float]:
    if requested:
        return requested
    default = _weather_default_location()
    return default["lat"], default["lon"]

def _short_session(session_id: str | None) -> str:
    if not session_id:
        return "none"
    if len(session_id) <= 8:
        return session_id
    return f"{session_id[:8]}..."


def _masked_session_suffix(session_id: str) -> str:
    suffix = session_id[-4:] if len(session_id) >= 4 else session_id
    return f"***{suffix}"


def _chunk_text(text: str) -> list[str]:
    cleaned = " ".join(text.split())
    if not cleaned:
        return []

    chunks = []
    start = 0
    step = CHUNK_SIZE - CHUNK_OVERLAP

    while start < len(cleaned):
        end = min(start + CHUNK_SIZE, len(cleaned))
        chunk = cleaned[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(cleaned):
            break
        start += step

    return chunks


def _embed_texts(chunks: list[str]) -> list[list[float]]:
    embed = getattr(client, "embed", None)
    if callable(embed):
        response = embed(model=EMBED_MODEL, input=chunks)
        return response["embeddings"]

    vectors = []
    for chunk in chunks:
        response = client.embeddings(model=EMBED_MODEL, prompt=chunk)
        vectors.append(response["embedding"])
    return vectors


def _is_embedding_not_supported_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return "support embeddings" in message or "does not support embeddings" in message


def _keyword_overlap_score(query: str, text: str) -> int:
    query_terms = set(query.lower().split())
    if not query_terms:
        return 0
    text_terms = set(text.lower().split())
    return len(query_terms & text_terms)


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    mag_a = sqrt(sum(x * x for x in a))
    mag_b = sqrt(sum(y * y for y in b))
    if mag_a == 0 or mag_b == 0:
        return 0.0
    return dot / (mag_a * mag_b)


def _retrieve_context(session_id: str, user_message: str) -> str:
    with _vector_store_lock:
        docs = _session_vector_store.get(session_id, [])

    if not docs:
        return ""

    query_vector = _embed_texts([user_message])[0]
    ranked = sorted(
        docs,
        key=lambda doc: _cosine_similarity(query_vector, doc["embedding"]),
        reverse=True,
    )
    use_vector_search = all(doc.get("embedding") for doc in docs)

    if use_vector_search:
        try:
            query_vector = client.embeddings(model=EMBED_MODEL, prompt=user_message)["embedding"]
            ranked = sorted(
                docs,
                key=lambda doc: _cosine_similarity(query_vector, doc["embedding"]),
                reverse=True,
            )
        except Exception as exc:
            logger.warning(
                "Falling back to keyword retrieval because embedding lookup failed: %s",
                exc,
            )
            ranked = sorted(
                docs,
                key=lambda doc: _keyword_overlap_score(user_message, doc["text"]),
                reverse=True,
            )
    else:
        ranked = sorted(
            docs,
            key=lambda doc: _keyword_overlap_score(user_message, doc["text"]),
            reverse=True,
        )

    selected = [entry["text"] for entry in ranked[:RAG_RESULTS]]
    if not selected:
        return ""

    return "\n\n".join([f"[Context {idx + 1}] {text}" for idx, text in enumerate(selected)])


def _is_probably_text_file(path: str) -> bool:
    extension = os.path.splitext(path)[1].lower()
    if extension in GIT_TEXT_EXTENSIONS:
        return True

    basename = os.path.basename(path).lower()
    return basename in {"dockerfile", "makefile", "readme", "license"}


def _load_git_repo_texts(repo_path: str) -> tuple[list[str], int, int]:
    texts = []
    total_files = 0
    total_bytes = 0

    for root, dirs, files in os.walk(repo_path):
        dirs[:] = [dir_name for dir_name in dirs if dir_name != ".git"]

        for filename in files:
            if total_files >= MAX_GIT_FILES or total_bytes >= MAX_GIT_TOTAL_TEXT_BYTES:
                return texts, total_files, total_bytes

            absolute_path = os.path.join(root, filename)
            relative_path = os.path.relpath(absolute_path, repo_path)
            total_files += 1

            if not _is_probably_text_file(absolute_path):
                continue

            try:
                file_size = os.path.getsize(absolute_path)
            except OSError:
                continue

            if file_size > MAX_GIT_FILE_SIZE_BYTES:
                continue

            try:
                with open(absolute_path, "r", encoding="utf-8") as repo_file:
                    content = repo_file.read()
            except (UnicodeDecodeError, OSError):
                continue

            content = content.strip()
            if not content:
                continue

            remaining = MAX_GIT_TOTAL_TEXT_BYTES - total_bytes
            if remaining <= 0:
                return texts, total_files, total_bytes

            limited_content = content[:remaining]
            total_bytes += len(limited_content)
            texts.append(f"File: {relative_path}\n\n{limited_content}")

    return texts, total_files, total_bytes


def _index_git_repository(session_id: str, repo_url: str) -> tuple[int, int]:
    if not GIT_EXECUTABLE:
        raise RuntimeError("Git executable not found on PATH.")

    safe_repo_url = _validate_git_repo_url(repo_url)
    with tempfile.TemporaryDirectory(prefix="holly-git-") as clone_parent:
        clone_path = os.path.join(clone_parent, "repo")
        subprocess.run(
            [GIT_EXECUTABLE, "clone", "--depth", "1", safe_repo_url, clone_path],
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
        )  # nosec B603 - shell=False, absolute git path, and validated repo URL scheme/host.

        texts, scanned_files, total_text_bytes = _load_git_repo_texts(clone_path)
        if not texts:
            raise ValueError("No UTF-8 text files were found to index in the repository.")

        chunks = []
        for text in texts:
            chunks.extend(_chunk_text(text))

        if not chunks:
            raise ValueError("Repository files were read but no indexable chunks were produced.")

        try:
            vectors = _embed_texts(chunks)
        except Exception as exc:
            if _is_embedding_not_supported_error(exc):
                logger.warning(
                    "Embedding model '%s' does not support embeddings; indexing repository '%s' without vectors.",
                    EMBED_MODEL,
                    repo_url,
                )
                vectors = [None] * len(chunks)
            else:
                logger.exception("Failed to embed git repository '%s'.", repo_url)
                raise RuntimeError(
                    "Unable to embed cloned repository right now. "
                    f"Embedding service error: {exc}"
                ) from exc

        docs = [{"text": chunk, "embedding": vector} for chunk, vector in zip(chunks, vectors)]

        with _vector_store_lock:
            existing = _session_vector_store.get(session_id, [])
            _session_vector_store[session_id] = existing + docs

    logger.info(
        "Indexed git repository '%s': scanned=%d, text_bytes=%d, chunks=%d",
        repo_url,
        scanned_files,
        total_text_bytes,
        len(chunks),
    )
    return scanned_files, len(chunks)


@app.after_request
def add_security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(self), microphone=(self), geolocation=(self)"
    if getattr(g, "tts_used_fallback", False):
        response.headers["X-Holly-Tts-Fallback"] = "piper"
        response.headers["X-Holly-Tts-Voice"] = "cori"
    response.headers["Content-Security-Policy"] = _build_content_security_policy()
    return response


def _encode_multipart_form_data(fields: dict[str, str], files: list[tuple[str, str, bytes, str]]) -> tuple[bytes, str]:
    boundary = f"----holly-stt-{secrets.token_hex(8)}"
    parts: list[bytes] = []

    for name, value in fields.items():
        parts.extend(
            [
                f"--{boundary}\r\n".encode("utf-8"),
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"),
                str(value).encode("utf-8"),
                b"\r\n",
            ]
        )

    for field_name, filename, content, content_type in files:
        parts.extend(
            [
                f"--{boundary}\r\n".encode("utf-8"),
                (
                    f'Content-Disposition: form-data; name="{field_name}"; '
                    f'filename="{filename}"\r\n'
                ).encode("utf-8"),
                f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"),
                content,
                b"\r\n",
            ]
        )

    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), boundary

_HOLLY_ICON_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAMAAAADACAMAAABlApw1AAAAwFBMVEXi0MHZy7zbxbXlv63Zv63Ov67iuafgtaLWt6PKuKXE"
    "taXdsJzXr5nYqpXNr5rQq5XQp5HCsJ3BqpW8q5i3qJfQoozJoIq7oou0oY3HmIPAln+3l4C3jHauoI+rmoirlYCjlISmj3qo"
    "iXOdjHmXiXmugm6igWuUgW6beWSYb1yHeWmAbl2BZFBuYFJxUkFaTECMLDBLOi00LCUgGxUPDQsICAgIBQUEBAQDAwMCAgIB"
    "AQEBAQABAAAAAQEAAAEAAADMH4TKAABAhUlEQVR42rVdCWPaSLO0iQ+EuSQOiUtCEkYgIVgOSYAd8///1avqGWGczb5N9tsl"
    "jo2POF3T1ef0DHeX33+cL5dTdjjs0lmnVuuYNcPsdCeeH0bRIk5W6812y7fNdre9eez4xXW63qxXSeR2O93OZIJ/V+tO3Gm8"
    "3e12h+KIX/3+/v57wtz9AwAi/mEbT2uPpll7rEEOxxX5kySFmD/Iv1PCy7vNer1OkyTxu2a32510uvjoupPZBgjyoni7XP57"
    "AOdzdsgyyD8xjK5pPNYgxUTkj2Isv6z/Zo01veLA341CsNmkq3SzjqMkcgxTIzDd6WSaAEH2lp8+/mMAYE9xyE7ZfjPrGKDP"
    "I95h/T0vBIAY4guAdbot9YClpU62a0EgBEo3mySKY9cwwR/owaxNphMXNNpnb9npfPmPNZAfTsV+l05NiI7lJ39cz/fDIEog"
    "+JqyKvnFFvj5RiHYlgji1WazCkMwEBZUInAn0Wa3P7zn54//FkCeHQ+Q3zVrpvmo5HcAIJhHq3WaKpavNqX8aQlgA1iilXST"
    "JnGy3qyiMJp2+M9BpK5JBDMiKLLvH/8lgDwv9oddMlHyw37NDuXH+qfpaiUyr1ZKDSR8KgahuAR0eAKQqzgGjdLID8NuzYQ/"
    "6jpiyu4sBYLscP4tGv0egCLP9tku7mLlayJ/TQzA96PVig4UJMJHxR0xWFn7zWar0PBJkq5hAfjhVeh64QSmTBrBkKZ4pPs9"
    "/MPldxD8FoBjnh3y3axrKPkNrD8U4Cr5E8q/whOQB8tNKq0IYyOmDcNYbXb4Vpqs0ziM8WMr33UFATjUEQTuFDooDvl/RaFT"
    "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"
    "YII="
)


@app.route("/manifest.webmanifest")
def web_manifest():
    """Web app manifest so Holly can be added to a home screen as a full-screen app."""
    from flask import url_for
    root = url_for("index")
    resp = jsonify({
        "name": "Holly",
        "short_name": "Holly",
        "start_url": root,
        "scope": root,
        "display": "fullscreen",
        "display_override": ["fullscreen", "standalone"],
        "background_color": "#000000",
        "theme_color": "#000000",
        "icons": [{"src": url_for("holly_icon"), "sizes": "192x192", "type": "image/png", "purpose": "any"}],
    })
    resp.mimetype = "application/manifest+json"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/holly-icon.png")
def holly_icon():
    import base64 as _b64
    resp = Response(_b64.b64decode(_HOLLY_ICON_B64), mimetype="image/png")
    resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp


@app.route("/")
def index():
    response = make_response(
        render_template(
            "index.html",
            frontend_tts_autoplay=FRONTEND_TTS_AUTOPLAY,
            active_chat_model=_active_chat_model(),
            default_weather_lat=_weather_default_location()["lat"],
            default_weather_lon=_weather_default_location()["lon"],
            default_weather_label=_weather_default_location()["label"],
        )
    )
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.route("/auth-status", methods=["GET"])
def auth_status():
    _touch_authenticated_session()
    return jsonify(_auth_status_payload()), 200


@app.route("/session-keepalive", methods=["POST"])
def session_keepalive():
    if not _touch_authenticated_session():
        return jsonify({"ok": False, "authenticated": False, "auth": _auth_status_payload()}), 401
    return jsonify({"ok": True, "authenticated": True, "auth": _auth_status_payload()}), 200


@app.route("/auth/login", methods=["POST"])
def auth_login():
    payload = request.get_json(silent=True) or {}
    username = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")

    try:
        user = IDENTITY_STORE.authenticate_user(username, password)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not user:
        return jsonify({"error": "Invalid username or password."}), 401

    _set_authenticated_user(user, issue_greeting=True)
    return jsonify({"ok": True, "auth": _auth_status_payload()}), 200


@app.route("/auth/login-greeting", methods=["POST"])
def auth_login_greeting():
    user = _current_authenticated_user()
    if not user:
        return jsonify({"error": "Authenticated session required."}), 401
    if not session.get("login_greeting_pending"):
        return jsonify({"ok": True, "greeting": None, "pending": False}), 200
    session["login_greeting_pending"] = False
    return jsonify(
        {
            "ok": True,
            "pending": False,
            "greeting": _login_greeting_text(str(user.get("display_name") or user.get("username") or "")),
            "period": _day_period(),
            "display_name": user.get("display_name") or user.get("username"),
        }
    ), 200


@app.route("/weather-here", methods=["POST"])
def weather_here():
    user = _current_authenticated_user()
    if not user:
        return jsonify({"error": "Authenticated session required."}), 401
    payload = request.get_json(silent=True) or {}
    coords = _parse_weather_coords(payload)
    lat, lon = _resolved_weather_coords(coords)
    try:
        weather = _lookup_forecast(lat, lon)
    except Exception:
        logger.exception("Weather lookup failed.")
        return jsonify({"error": "Unable to fetch the weather right now."}), 502
    return jsonify({"ok": True, "content": weather["content"], "label": weather["label"]}), 200


@app.route("/auth/voice-pref", methods=["GET", "POST"])
def auth_voice_pref():
    user = _current_authenticated_user()
    if not user:
        return jsonify({"error": "Authenticated session required."}), 401
    if request.method == "GET":
        pref = _get_user_voice_pref(str(user["user_id"]))
        return jsonify({"ok": True, "voice": pref}), 200
    payload = request.get_json(silent=True) or {}
    try:
        pref = _set_user_voice_pref(str(user["user_id"]), payload.get("provider"), payload.get("voice"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, "voice": pref}), 200


@app.route("/auth/last-session", methods=["GET"])
def auth_last_session():
    user = _current_authenticated_user()
    if not user:
        return jsonify({"error": "Authenticated session required."}), 401
    return jsonify({"ok": True, "session": _get_user_session(str(user["user_id"]))}), 200


@app.route("/auth/resume-session", methods=["POST"])
def auth_resume_session():
    user = _current_authenticated_user()
    if not user:
        return jsonify({"error": "Authenticated session required."}), 401
    record = _get_user_session(str(user["user_id"]))
    if not record:
        session.pop("resumed_chat", None)
        return jsonify({"ok": False, "session": None, "error": "No previous session to resume."}), 404
    session["resumed_chat"] = record["messages"]
    return jsonify({"ok": True, "session": record}), 200





@app.route("/positions/open", methods=["GET"])
def positions_open_proxy():
    user = _current_authenticated_user()
    if not user:
        return jsonify({"error": "Authenticated session required."}), 401
    if not _market_api_configured():
        return jsonify({"error": "Positions are unavailable right now."}), 503
    try:
        payload = _public_open_positions(_market_api_get("/v1/positions/open"))
    except Exception:
        logger.exception("Open positions lookup failed.")
        return jsonify({"error": "Unable to fetch open positions right now."}), 502
    return jsonify(payload), 200


@app.route("/trades/recent-closed", methods=["GET"])
def trades_recent_closed_proxy():
    user = _current_authenticated_user()
    if not user:
        return jsonify({"error": "Authenticated session required."}), 401
    if not _market_api_configured():
        return jsonify({"error": "Recent closes are unavailable right now."}), 503
    query: dict[str, Any] = {}
    days_raw = request.args.get("days")
    if days_raw is not None and str(days_raw).strip() != "":
        try:
            days = int(days_raw)
        except (TypeError, ValueError):
            days = 10
        query["days"] = min(62, max(1, days))
        default_limit = 200
    else:
        default_limit = 3
    try:
        limit = int(request.args.get("limit", default_limit))
    except (TypeError, ValueError):
        limit = default_limit
    query["limit"] = min(200, max(1, limit))
    try:
        payload = _public_recent_closed(_market_api_get("/v1/trades/recent-closed", query))
    except Exception:
        logger.exception("Recent closed trades lookup failed.")
        return jsonify({"error": "Unable to fetch recent closes right now."}), 502
    return jsonify(payload), 200



def _chart_pnl_from_bundle(trade_id: str) -> dict[str, Any]:
    """Copy only realised P&L fields from the review bundle. Never policy or ranks."""
    try:
        status, bundle = _market_api_get_status("/v1/trades/review-bundle", {"trade_id": trade_id})
    except Exception:
        logger.warning("Trade chart P&L lookup failed.")
        return {}
    if status >= 400 or not isinstance(bundle, dict):
        return {}
    out: dict[str, Any] = {}
    pnl = _public_amount(bundle.get("pnl"), 2)
    if pnl is not None:
        out["pnl"] = pnl
    currency = _public_text(bundle.get("pnl_currency"), 8)
    if currency:
        out["pnl_currency"] = currency
    return out


@app.route("/trades/review-chart", methods=["GET"])
def trades_review_chart_proxy():
    user = _current_authenticated_user()
    if not user:
        return jsonify({"error": "Authenticated session required."}), 401
    trade_id = _sanitize_trade_id(request.args.get("trade_id"))
    if not trade_id:
        return jsonify({"error": "A valid trade_id is required."}), 400
    if not _market_api_configured():
        return jsonify({"error": "Trade charts are unavailable right now."}), 503
    try:
        status, payload = _market_api_get_status("/v1/trades/review-chart", {"trade_id": trade_id})
    except Exception:
        logger.exception("Trade review chart lookup failed.")
        return jsonify({"error": "Unable to fetch the trade chart right now."}), 502
    if status == 404:
        return jsonify({"error": "Trade not found."}), 404
    if status == 400:
        return jsonify({"error": "A valid trade_id is required."}), 400
    if status >= 400 or not payload.get("ok"):
        logger.warning("Trade review chart lookup failed with HTTP %s.", status)
        return jsonify({"error": "Unable to fetch the trade chart right now."}), 502
    if payload.get("pnl") is None:
        payload.update(_chart_pnl_from_bundle(trade_id))
    return jsonify(_public_review_chart(payload)), 200


@app.route("/auth/logout", methods=["POST"])
def auth_logout():
    _clear_authenticated_user()
    return jsonify(_auth_status_payload()), 200


@app.route("/auth/password", methods=["POST"])
def auth_change_password():
    authenticated_user = _current_authenticated_user()
    if not authenticated_user:
        return jsonify({"error": "Authenticated session required."}), 401

    payload = request.get_json(silent=True) or {}
    current_password = str(payload.get("current_password") or "")
    new_password = str(payload.get("new_password") or "")

    try:
        user = IDENTITY_STORE.change_user_password(
            str(authenticated_user["username"]),
            current_password,
            new_password,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    _set_authenticated_user(user)
    return jsonify({"ok": True, "user": user, "auth": _auth_status_payload()}), 200


@app.route("/admin/login", methods=["POST"])
def admin_login():
    payload = request.get_json(silent=True) or {}
    username = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")

    try:
        user = IDENTITY_STORE.authenticate_admin(username, password)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not user:
        return jsonify({"error": "Invalid admin credentials."}), 401

    _set_admin_session(user)
    return jsonify({"ok": True, "admin": user, "auth": _auth_status_payload()}), 200


@app.route("/admin/logout", methods=["POST"])
def admin_logout():
    session.pop("admin_user_id", None)
    session.pop("admin_username", None)
    session.pop("admin_expires_at", None)
    return jsonify({"ok": True, "auth": _auth_status_payload()}), 200


@app.route("/admin/users", methods=["GET", "POST"])
def admin_users():
    if not _is_admin_session_active():
        return jsonify({"error": "Admin session required."}), 401

    if request.method == "GET":
        return jsonify({"users": IDENTITY_STORE.list_users()}), 200

    payload = request.get_json(silent=True) or {}
    username = str(payload.get("username") or "").strip()
    display_name = str(payload.get("display_name") or username).strip()
    role = str(payload.get("role") or "user").strip().lower()
    password = str(payload.get("password") or "")

    try:
        user = IDENTITY_STORE.create_user(username, display_name, role=role)
        if password:
            user = IDENTITY_STORE.set_user_password(username, password)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify({"ok": True, "user": user, "users": IDENTITY_STORE.list_users()}), 201


@app.route("/admin/users/<username>/password", methods=["POST"])
def admin_reset_user_password(username: str):
    if not _is_admin_session_active():
        return jsonify({"error": "Admin session required."}), 401

    payload = request.get_json(silent=True) or {}
    new_password = str(payload.get("new_password") or "")

    try:
        user = IDENTITY_STORE.set_user_password(username, new_password)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify({"ok": True, "user": user, "users": IDENTITY_STORE.list_users()}), 200


@app.route("/face-capture", methods=["POST"])
def face_capture():
    payload = request.get_json(silent=True) or {}
    action = str(payload.get("action") or "").strip().lower()
    signature = payload.get("signature")
    liveness = str(payload.get("liveness") or "pass").strip().lower() or "pass"
    username = str(payload.get("username") or "").strip().lower()
    mode = str(payload.get("mode") or "").strip().lower()
    session_id = _get_session_id()

    if action not in {"enroll", "verify"}:
        return jsonify({"error": "Invalid face capture action."}), 400
    if not isinstance(signature, list):
        return jsonify({"error": "Face capture signature must be a list."}), 400

    runtime = PLUGIN_MANAGER.runtimes.get("face_verify")
    instance = getattr(runtime, "instance", None) if runtime else None
    if not instance:
        return jsonify({"error": "face_verify plugin is not loaded."}), 503

    context = {
        "session_id": session_id,
        "remote_addr": request.remote_addr,
        "message": f"/face-{action}",
        "user_id": (_current_authenticated_user() or {}).get("user_id"),
        "step_up_expires_at": _current_step_up_expires_at(),
    }

    try:
        if action == "enroll":
            authenticated_user = _current_authenticated_user()
            if username:
                if not _is_admin_session_active():
                    return jsonify({"error": "Admin session required for user enrollment."}), 401
                target_user = IDENTITY_STORE.get_user_by_username(username)
                if not target_user:
                    return jsonify({"error": "User not found."}), 404
                result = instance.enroll_user_capture(target_user["user_id"], signature)
                result["user"] = target_user
                result["users"] = IDENTITY_STORE.list_users()
            elif mode == "self-enroll":
                if not authenticated_user:
                    return jsonify({"error": "Authenticated session required for self re-enrollment."}), 401
                result = instance.enroll_user_capture(str(authenticated_user["user_id"]), signature)
                result["user"] = authenticated_user
                result["content"] = f"Face enrollment updated for {authenticated_user['display_name']}."
                result["auth"] = _auth_status_payload()
            else:
                result = instance.enroll_capture(context, signature)
        else:
            authenticated_user = _current_authenticated_user()
            target_user = authenticated_user if authenticated_user and not username else None
            if username:
                target_user = IDENTITY_STORE.get_user_by_username(username)
                if not target_user:
                    return jsonify({"error": "User not found."}), 404

            if target_user:
                requested_mode = mode or ("step_up" if authenticated_user else "login")
                result = instance.verify_user_capture(target_user["user_id"], signature, liveness=liveness)
                if result.get("ok"):
                    confidence_pct = round(float(result.get("face_score", 0.0)) * 100, 1)
                    if requested_mode == "login":
                        _set_authenticated_user(target_user, issue_greeting=True)
                        result["content"] = (
                            f"Signed in as {target_user['display_name']} "
                            f"(face match confidence {confidence_pct}%)."
                        )
                    else:
                        if not authenticated_user or authenticated_user["user_id"] != target_user["user_id"]:
                            return jsonify({"error": "Step-up requires an active session for the same user."}), 403
                        expires_at = _set_step_up_verified()
                        result["content"] = (
                            f"Step-up verification active for {STEP_UP_TTL_SECONDS} seconds "
                            f"(face match confidence {confidence_pct}%)."
                        )
                        result["stepUpExpiresAt"] = expires_at
                    result["auth"] = _auth_status_payload()
            else:
                result = instance.verify_capture(context, signature, liveness=liveness)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception:
        logger.exception("Unhandled error while processing face capture.")
        return jsonify({"error": "Unable to process face capture."}), 500

    status_code = 200 if result.get("ok") else 403
    return jsonify(result), status_code


@app.route("/session-info", methods=["GET"])
def session_info():
    is_new_session = not session.get("session_announced", False)
    if is_new_session:
        session["session_announced"] = True

    return (
        jsonify(
            {
                "newSession": is_new_session,
                "model": _active_chat_model(),
                "auth": _auth_status_payload(),
            }
        ),
        200,
    )


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"}), 200


@app.route("/announce", methods=["POST"])
def announce():
    if not _load_announce_key():
        return jsonify({"error": "Announce key is not configured."}), 503
    if not _announce_authorized(_extract_bearer_token()):
        return jsonify({"error": "Unauthorized"}), 401

    client_key = "announce-key"
    limited, retry_after = _check_rate_limit(
        "announce",
        client_key,
        RATE_LIMIT_ANNOUNCE_MAX,
        RATE_LIMIT_ANNOUNCE_WINDOW_SECONDS,
    )
    if limited:
        return jsonify({
            "error": f"Rate limit exceeded for announcements. Try again in about {retry_after} seconds."
        }), 429

    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({"error": "JSON object required."}), 400
    try:
        result = _emit_announce_event(payload)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    status = 200 if result.get("duplicate") else 202
    return jsonify(result), status


@app.route("/events", methods=["GET"])
def events():
    if not _touch_authenticated_session():
        return jsonify({"error": "Authenticated session required."}), 401

    subscriber = _subscribe_announce()

    def generate():
        try:
            yield "event: ready\ndata: {\"ok\": true}\n\n"
            while True:
                try:
                    event = subscriber.get(timeout=_ANNOUNCE_HEARTBEAT_SECONDS)
                except queue.Empty:
                    yield ": keepalive\n\n"
                    continue
                yield "event: announce\ndata: " + json.dumps(event, separators=(",", ":")) + "\n\n"
        finally:
            _unsubscribe_announce(subscriber)

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.route("/weather-alerts/status", methods=["GET"])
def weather_alerts_status():
    if not _announce_authorized(_extract_bearer_token()):
        return jsonify({"error": "Unauthorized"}), 401
    location = _weather_default_location()
    with _weather_alert_lock:
        state = _read_weather_alert_state()
    return jsonify(
        {
            "ok": True,
            "enabled": _weather_alerts_enabled(),
            "location": {
                "lat": location["lat"],
                "lon": location["lon"],
                "label": location["label"],
            },
            "thresholds": _weather_alert_thresholds(),
            "quiet_hours": is_quiet_hours(),
            "last": _weather_alert_last_meta,
            "state": {
                "last_poll_at": state.get("last_poll_at"),
                "last_error": state.get("last_error"),
                "seen_keys": list((state.get("seen") or {}).keys()),
            },
            "sources": {
                "met_office": MET_OFFICE_NW_FEED,
                "open_meteo": OPEN_METEO_FORECAST_URL,
            },
        }
    ), 200


@app.route("/weather-alerts/force", methods=["POST"])
def weather_alerts_force():
    if not _load_announce_key():
        return jsonify({"error": "Announce key is not configured."}), 503
    if not _announce_authorized(_extract_bearer_token()):
        return jsonify({"error": "Unauthorized"}), 401
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({"error": "JSON object required."}), 400
    kind = str(payload.get("type") or payload.get("kind") or "").strip().lower()
    try:
        result = _run_weather_alert_poll(force_kind=kind)
    except ValueError:
        return jsonify({"error": "type must be metoffice, rain, frost, wind, or storm."}), 400
    alerts = []
    for item in result.get("alerts") or []:
        announce = item.get("announce") or {}
        alerts.append(
            {
                "id": item.get("id") or announce.get("id"),
                "source": item.get("source"),
                "severity": item.get("severity"),
                "body": item.get("body"),
                "speak": announce.get("speak"),
                "delivered_to": announce.get("delivered_to"),
                "time_label": announce.get("time_label"),
            }
        )
    return jsonify({"ok": True, "type": kind, "alerts": alerts}), 202


@app.route("/weather-alerts/dry-run", methods=["GET", "POST"])
def weather_alerts_dry_run():
    if not _announce_authorized(_extract_bearer_token()):
        return jsonify({"error": "Unauthorized"}), 401
    payload = request.get_json(silent=True) if request.method == "POST" else None
    if payload is None:
        payload = {}
    if request.method == "GET":
        payload = {"scenario": request.args.get("scenario") or "live"}
    if not isinstance(payload, dict):
        return jsonify({"error": "JSON object required."}), 400
    scenario = str(payload.get("scenario") or payload.get("mode") or "live").strip().lower()
    if scenario in {"quiet", "quiet-hours", "quiet_hours"}:
        scenario = "quiet_hours"
    elif scenario != "live":
        return jsonify({"error": "scenario must be live or quiet_hours."}), 400
    result = _dry_run_weather_alerts(scenario=scenario)
    return jsonify(result), 200


@app.route("/upload", methods=["POST"])
def upload_file():
    client_key = _client_rate_limit_key()
    limited, retry_after = _check_rate_limit(
        "upload",
        client_key,
        RATE_LIMIT_UPLOAD_MAX,
        RATE_LIMIT_UPLOAD_WINDOW_SECONDS,
    )
    if limited:
        return (
            jsonify(
                {
                    "error": (
                        "Rate limit exceeded for uploads. "
                        f"Try again in about {retry_after} seconds."
                    )
                }
            ),
            429,
        )

    if "file" not in request.files:
        return jsonify({"error": "No file provided."}), 400

    uploaded_file = request.files["file"]
    if uploaded_file.filename == "":
        return jsonify({"error": "No file selected."}), 400

    raw_content = uploaded_file.read(MAX_FILE_SIZE_BYTES + 1)
    if len(raw_content) > MAX_FILE_SIZE_BYTES:
        return jsonify({"error": "File too large (max 2MB)."}), 400

    try:
        text = raw_content.decode("utf-8")
    except UnicodeDecodeError:
        return jsonify({"error": "Only UTF-8 text files are supported."}), 400

    text = text.strip()
    if not text:
        return jsonify({"error": "Uploaded file is empty."}), 400

    if len(text) > MAX_FILE_TEXT_LENGTH:
        text = text[:MAX_FILE_TEXT_LENGTH]

    chunks = _chunk_text(text)
    if not chunks:
        return jsonify({"error": "Unable to chunk file content."}), 400

    try:
        vectors = _embed_texts(chunks)
    except Exception as exc:
        if _is_embedding_not_supported_error(exc):
            logger.warning(
                "Embedding model '%s' does not support embeddings; indexing '%s' without vectors.",
                EMBED_MODEL,
                uploaded_file.filename,
            )
            vectors = [None] * len(chunks)
        else:
            logger.exception("Failed to embed uploaded file '%s'.", uploaded_file.filename)
            return (
                jsonify(
                    {
                        "error": (
                            "Unable to process uploaded file right now. "
                            f"Embedding service error: {exc}"
                        )
                    }
                ),
                502,
            )
    session_id = _get_session_id()
    docs = [{"text": chunk, "embedding": vector} for chunk, vector in zip(chunks, vectors)]

    with _vector_store_lock:
        _session_vector_store[session_id] = docs

    return jsonify(
        {
            "message": f"Indexed '{uploaded_file.filename}' with {len(chunks)} chunks.",
            "chunks": len(chunks),
        }
    )


@app.route("/question-history", methods=["GET"])
def get_question_history():
    session_id = _get_session_id()
    return jsonify({"history": _get_question_history(session_id)})



TTS_PROVIDER_PIPER = "piper"
TTS_PROVIDER_CHATTERBOX = "chatterbox"
TTS_CHATTERBOX_API_BASE_DEFAULT = "http://192.168.1.154:8094"
TTS_CHATTERBOX_MIN_TIMEOUT_SECONDS = 60.0
CHATTERBOX_VOICE_LABELS = {
    "holly": "Holly",
    "liz": "Liz",
    "helena": "Helena",
}
CHATTERBOX_VOICE_ORDER = ("holly", "liz", "helena", "tess")

# Menu labels for Piper. Canonical ids are the values sent to the shim.
PIPER_VOICE_MENU: list[tuple[str, str, bool]] = [
    ("cori", "Cori", True),  # current default (en_GB-cori-medium)
    ("sam", "Sam", False),
    ("alba", "Alba", False),
    ("jenny", "Jenny", False),
    ("semaine", "Semaine", False),
]

PIPER_VOICE_ALIASES = {
    "cori": "cori",
    "corie": "cori",
    "en_gb-cori-medium": "cori",
    "sam": "sam",
    "northern_english_male": "sam",
    "en_gb-northern_english_male-medium": "sam",
    "alba": "alba",
    "en_gb-alba-medium": "alba",
    "jenny": "jenny",
    "jenny_dioco": "jenny",
    "en_gb-jenny_dioco-medium": "jenny",
    "semaine": "semaine",
    "en_gb-semaine-medium": "semaine",
}

CHATTERBOX_PROVIDER_ALIASES = {"chatterbox", "cb"}


def _normalize_tts_provider(value: Any) -> str | None:
    cleaned = str(value or "").strip().lower()
    if not cleaned or cleaned == TTS_PROVIDER_PIPER:
        return TTS_PROVIDER_PIPER
    if cleaned in CHATTERBOX_PROVIDER_ALIASES:
        return TTS_PROVIDER_CHATTERBOX
    return None


def _normalize_piper_voice(value: Any) -> str | None:
    cleaned = str(value or "").strip().lower()
    if not cleaned:
        return None
    return PIPER_VOICE_ALIASES.get(cleaned)


def _resolve_chatterbox_tts_base(base: str | None = None) -> str:
    if base is not None:
        return _strip_wrapping_quotes(str(base)).rstrip("/")
    return _strip_wrapping_quotes(
        os.environ.get("TTS_CHATTERBOX_API_BASE", TTS_CHATTERBOX_API_BASE_DEFAULT)
    ).rstrip("/")


def _probe_chatterbox_tts(base: str | None = None) -> dict[str, Any]:
    """Return availability and live voice ids for Dad's desktop Chatterbox service."""
    resolved_base = _resolve_chatterbox_tts_base(base)
    if not resolved_base:
        return {
            "available": False,
            "voices": [],
            "default_voice": None,
            "reason": "Chatterbox is not configured.",
        }

    default_voice = None
    voices: list[str] = []
    try:
        safe_health = _validate_outbound_http_url(f"{resolved_base}/health")
        req = urllib_request.Request(safe_health, method="GET", headers={"Accept": "application/json"})
        with urllib_request.urlopen(req, timeout=2.5) as response:  # nosec B310 - URL is validated.
            raw = response.read().decode("utf-8", errors="ignore")
        payload = json.loads(raw) if raw.strip() else {}
        if isinstance(payload, dict):
            if payload.get("ready") is False or payload.get("ok") is False:
                return {
                    "available": False,
                    "voices": [],
                    "default_voice": None,
                    "reason": "Chatterbox is unavailable.",
                }
            voices = list(_normalize_tts_voice_entries(payload))
            default_voice = str(payload.get("default_voice") or "").strip().lower() or None
    except Exception:
        return {
            "available": False,
            "voices": [],
            "default_voice": None,
            "reason": "Chatterbox is unavailable.",
        }

    try:
        safe_url = _validate_outbound_http_url(f"{resolved_base}/voices")
        req = urllib_request.Request(safe_url, method="GET", headers={"Accept": "application/json"})
        with urllib_request.urlopen(req, timeout=2.5) as response:  # nosec B310 - URL is validated.
            raw = response.read().decode("utf-8", errors="ignore")
        parsed = json.loads(raw) if raw.strip() else {}
        listed = list(_normalize_tts_voice_entries(parsed))
        if listed:
            voices = listed
        if isinstance(parsed, dict):
            default_voice = str(parsed.get("default_voice") or default_voice or "").strip().lower() or default_voice
    except Exception:
        pass

    unique = {voice.lower(): voice.lower() for voice in voices if str(voice).strip()}
    ordered: list[str] = []
    for preferred in CHATTERBOX_VOICE_ORDER:
        if preferred in unique:
            ordered.append(preferred)
    for voice in sorted(unique):
        if voice not in ordered:
            ordered.append(voice)
    if default_voice not in unique:
        default_voice = "holly" if "holly" in unique else (ordered[0] if ordered else None)
    return {
        "available": True,
        "voices": ordered,
        "default_voice": default_voice,
        "reason": None,
    }


def _chatterbox_voice_label(voice_id: str) -> str:
    cleaned = str(voice_id or "").strip().lower()
    return CHATTERBOX_VOICE_LABELS.get(cleaned, cleaned.replace("_", " ").title() or voice_id)


def _chatterbox_upstream_timeout_seconds() -> float:
    return max(float(TTS_UPSTREAM_TOTAL_TIMEOUT_SECONDS), TTS_CHATTERBOX_MIN_TIMEOUT_SECONDS)


def _wav_to_ndjson_chunks(wav_bytes: bytes) -> bytes:
    chunk = {
        "type": "audio_chunk",
        "index": 0,
        "audio_b64_wav": base64.b64encode(wav_bytes).decode("ascii"),
    }
    done = {"type": "done", "chunks": 1}
    return (
        (json.dumps(chunk, separators=(",", ":")) + "\n").encode("utf-8")
        + (json.dumps(done, separators=(",", ":")) + "\n").encode("utf-8")
    )


def _tts_catalog_payload() -> dict[str, Any]:
    chatterbox = _probe_chatterbox_tts()
    default_voice = chatterbox.get("default_voice") or "holly"
    chatterbox_voices = [
        {
            "id": voice,
            "label": _chatterbox_voice_label(voice),
            "default": voice == default_voice,
        }
        for voice in chatterbox.get("voices") or []
    ]
    return {
        "default": {"provider": TTS_PROVIDER_PIPER, "voice": "cori"},
        "providers": [
            {
                "id": TTS_PROVIDER_PIPER,
                "label": "Piper",
                "available": True,
                "voices": [
                    {"id": voice_id, "label": label, "default": is_default}
                    for voice_id, label, is_default in PIPER_VOICE_MENU
                ],
            },
            {
                "id": TTS_PROVIDER_CHATTERBOX,
                "label": "Chatterbox",
                "available": bool(chatterbox.get("available")),
                "reason": chatterbox.get("reason"),
                "voices": chatterbox_voices,
            },
        ],
    }


def _resolve_requested_tts_selection(payload: dict[str, Any]) -> tuple[str, str | None, bool]:
    """Validate provider/voice against the allow-list.

    Returns (provider, voice_or_none, used_fallback).
    An empty voice means the Piper default (Cori) should be used and not sent.
    """
    requested_provider = payload.get("provider") or payload.get("tts_provider")
    requested_voice = payload.get("voice") or payload.get("speaker") or _current_tts_voice()
    provider = _normalize_tts_provider(requested_provider)
    if provider is None and requested_provider:
        raise ValueError("Unknown TTS provider.")
    if provider is None:
        provider = TTS_PROVIDER_PIPER

    if provider == TTS_PROVIDER_PIPER:
        if requested_voice:
            canonical = _normalize_piper_voice(requested_voice)
            if not canonical:
                raise ValueError("Unknown Piper voice.")
            return provider, canonical, False
        return provider, None, False

    chatterbox = _probe_chatterbox_tts()
    if not chatterbox.get("available"):
        return TTS_PROVIDER_PIPER, None, True

    allowed = {voice.lower(): voice for voice in (chatterbox.get("voices") or [])}
    if requested_voice:
        cleaned = str(requested_voice).strip().lower()
        if cleaned not in allowed:
            raise ValueError("Unknown Chatterbox voice.")
        return TTS_PROVIDER_CHATTERBOX, allowed[cleaned], False
    return TTS_PROVIDER_CHATTERBOX, chatterbox.get("default_voice"), False


@app.route("/tts-voices", methods=["GET"])
def tts_voices():
    return jsonify(_tts_catalog_payload()), 200


@app.route("/text-to-speech", methods=["POST"])
def text_to_speech_proxy():
    payload = request.get_json(silent=True)
    if payload is None:
        payload = {}

    fallback_text = ""
    if isinstance(payload, dict):
        for key in ("text", "input", "message"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                payload[key] = _apply_speech_pronunciations(_normalize_speech_text(value.strip()))
        fallback_text = str(
            payload.get("text")
            or payload.get("input")
            or payload.get("message")
            or ""
        ).strip()
        try:
            selected_provider, selected_voice, used_fallback = _resolve_requested_tts_selection(payload)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        payload.pop("tts_provider", None)
        payload["provider"] = selected_provider
        if selected_voice:
            payload["voice"] = selected_voice
        else:
            payload.pop("voice", None)
            payload.pop("speaker", None)
        if used_fallback:
            g.tts_used_fallback = True
            logger.info("Chatterbox unavailable; falling back to Piper default voice.")

    stream_mode_requested = request.args.get("stream") == "1"
    use_chatterbox = isinstance(payload, dict) and payload.get("provider") == TTS_PROVIDER_CHATTERBOX

    if stream_mode_requested and isinstance(payload, dict) and not use_chatterbox:
        stream_text = str(
            payload.get("text")
            or payload.get("input")
            or payload.get("message")
            or ""
        ).strip()
        if stream_text:
            payload["text"] = _prepare_text_for_streamed_tts(stream_text)

    if use_chatterbox:
        chatterbox_base = _resolve_chatterbox_tts_base()
        if not chatterbox_base:
            return jsonify({"error": "Chatterbox is not configured."}), 503
        target_tts_url = f"{chatterbox_base}/speak?return_audio=true&play=false"
    elif TTS_MODE == "qwen3":
        qwen3_tts_speak_url = _resolve_qwen3_tts_speak_url()
        qwen3_tts_stream_url = _resolve_qwen3_tts_stream_url()

        if not QWEN_TTS_HEALTH_URL or not qwen3_tts_speak_url:
            return jsonify({"error": "QWEN_TTS_API_BASE is not configured."}), 503

        try:
            safe_health_url = _validate_outbound_http_url(QWEN_TTS_HEALTH_URL)
            health_req = urllib_request.Request(safe_health_url, method="GET")
            with urllib_request.urlopen(health_req, timeout=5):  # nosec B310 - URL is validated by _validate_outbound_http_url.
                pass
        except Exception as exc:
            logger.warning("QWEN TTS health check failed: %s", exc)
            return jsonify(
                {
                    "fallback": "browser_speak",
                    "text": fallback_text,
                    "reason": f"TTS health check failed: {exc}",
                }
            ), 200

        if stream_mode_requested and not qwen3_tts_stream_url:
            return jsonify({"error": "QWEN_TTS_API_BASE is not configured."}), 503
        target_tts_url = qwen3_tts_stream_url if stream_mode_requested else qwen3_tts_speak_url
    else:
        if not QWEN_TTS_URL:
            return jsonify({"error": "QWEN_TTS_API_BASE is not configured."}), 503
        target_tts_url = QWEN_TTS_URL

    try:
        safe_url = _validate_outbound_http_url(target_tts_url)
    except ValueError as exc:
        logger.error("Invalid QWEN TTS URL '%s': %s", target_tts_url, exc)
        return jsonify({"error": f"Invalid QWEN TTS URL: {exc}"}), 500

    logger.info("Forwarding TTS request to %s", safe_url)

    forward_payload = payload
    if isinstance(payload, dict):
        forward_payload = dict(payload)
        forward_payload.pop("provider", None)
        forward_payload.pop("tts_provider", None)

    req = urllib_request.Request(
        safe_url,
        data=json.dumps(forward_payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )

    last_busy_body = ""
    for attempt in range(1, TTS_BUSY_RETRY_ATTEMPTS + 1):
        try:
            tts_timeout = _chatterbox_upstream_timeout_seconds() if use_chatterbox else TTS_UPSTREAM_TOTAL_TIMEOUT_SECONDS
            upstream = urllib_request.urlopen(req, timeout=tts_timeout)  # nosec B310 - URL is validated by _validate_outbound_http_url.
            break
        except urllib_error.HTTPError as exc:
            error_body = exc.read().decode("utf-8", errors="ignore")
            is_busy = exc.code == 429 and "busy" in error_body.lower()
            if is_busy:
                last_busy_body = error_body
                if attempt < TTS_BUSY_RETRY_ATTEMPTS:
                    logger.info(
                        "QWEN TTS busy (attempt %s/%s), retrying in %.2fs.",
                        attempt,
                        TTS_BUSY_RETRY_ATTEMPTS,
                        TTS_BUSY_RETRY_DELAY_SECONDS,
                    )
                    time.sleep(TTS_BUSY_RETRY_DELAY_SECONDS)
                    continue

                logger.warning("QWEN TTS busy after %s attempts.", TTS_BUSY_RETRY_ATTEMPTS)
                return jsonify(
                    {
                        "fallback": "browser_speak",
                        "text": fallback_text,
                        "reason": "TTS synth is busy; please retry shortly.",
                        "upstreamError": last_busy_body,
                    }
                ), 200

            logger.warning("QWEN TTS upstream error: %s %s", exc.code, error_body)
            return jsonify(
                {
                    "fallback": "browser_speak",
                    "text": fallback_text,
                    "reason": f"TTS upstream HTTP {exc.code}",
                    "upstreamError": error_body,
                }
            ), 200
        except Exception as exc:
            logger.exception("QWEN TTS proxy failed.")
            return jsonify(
                {
                    "fallback": "browser_speak",
                    "text": fallback_text,
                    "reason": f"Unable to reach TTS backend: {exc}",
                }
            ), 200

    try:

        if use_chatterbox and stream_mode_requested:
            body = upstream.read()
            content_type = (upstream.headers.get("Content-Type") or "").lower()
            upstream.close()
            if b"RIFF" not in body[:12] and "wav" not in content_type:
                logger.warning("Chatterbox stream did not return WAV audio.")
                return jsonify(
                    {
                        "fallback": "browser_speak",
                        "text": fallback_text,
                        "reason": "Chatterbox did not return WAV audio.",
                    }
                ), 200
            return Response(
                _wav_to_ndjson_chunks(body),
                status=200,
                content_type="application/x-ndjson",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

        if stream_mode_requested:
            def _stream_upstream_response():
                try:
                    while True:
                        line = upstream.readline()
                        if not line:
                            break
                        yield line
                finally:
                    upstream.close()

            return Response(
                _stream_upstream_response(),
                status=upstream.status,
                content_type=upstream.headers.get("Content-Type", "application/x-ndjson"),
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

        body = upstream.read()
        content_type = upstream.headers.get("Content-Type", "application/octet-stream")
        upstream.close()
        return Response(body, status=upstream.status, content_type=content_type)
    except Exception as exc:
        logger.exception("QWEN TTS proxy failed.")
        return jsonify(
            {
                "fallback": "browser_speak",
                "text": fallback_text,
                "reason": f"Unable to reach TTS backend: {exc}",
            }
        ), 200


@app.route("/speech-to-text", methods=["POST"])
def speech_to_text_proxy():
    uploaded_field_name = "audio" if "audio" in request.files else "file" if "file" in request.files else ""
    if not uploaded_field_name:
        return jsonify({"error": "Missing audio upload field ('audio' or 'file')."}), 400

    audio_file = request.files[uploaded_field_name]
    audio_bytes = audio_file.read()
    if not audio_bytes:
        return jsonify({"error": "Audio payload is empty."}), 400

    try:
        safe_url = _validate_outbound_http_url(WHISPER_CPP_STT_ENDPOINT)
    except ValueError as exc:
        return jsonify({"error": f"Invalid WHISPER_CPP_STT_ENDPOINT: {exc}"}), 500

    multipart_body, boundary = _encode_multipart_form_data(
        fields={key: str(value) for key, value in request.form.items()},
        files=[
            (
                STT_UPSTREAM_FILE_FIELD,
                audio_file.filename or "speech.webm",
                audio_bytes,
                audio_file.mimetype or "audio/webm",
            )
        ],
    )

    req = urllib_request.Request(
        safe_url,
        data=multipart_body,
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )

    try:
        with urllib_request.urlopen(req, timeout=STT_UPSTREAM_TOTAL_TIMEOUT_SECONDS) as upstream:  # nosec B310 - URL is validated by _validate_outbound_http_url.
            raw_body = upstream.read()
            content_type = upstream.headers.get("Content-Type", "")

        decoded = raw_body.decode("utf-8", errors="ignore").strip()
        transcript = ""
        if "application/json" in content_type:
            payload = json.loads(decoded or "{}")
            transcript = str(
                payload.get("text")
                or payload.get("transcript")
                or payload.get("result")
                or ""
            ).strip()
        else:
            try:
                payload = json.loads(decoded or "{}")
                transcript = str(
                    payload.get("text")
                    or payload.get("transcript")
                    or payload.get("result")
                    or ""
                ).strip()
            except json.JSONDecodeError:
                transcript = decoded

        return jsonify({"text": transcript}), 200
    except urllib_error.HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="ignore")
        logger.warning("Whisper.cpp STT upstream error: %s %s", exc.code, error_body)
        return jsonify({"error": f"STT upstream HTTP {exc.code}", "upstreamError": error_body}), exc.code
    except Exception as exc:
        logger.exception("Whisper.cpp STT proxy failed.")
        return jsonify({"error": f"Unable to reach STT backend: {exc}"}), 502


# --- Holly tools unlock: Authenticator (TOTP) second factor (added by Star, Khan WORK-81) ----
# Mirrors AImaster's gate (RFC 6238: HMAC-SHA1, 6 digits, 30 s steps, +/-1 step drift, 15-minute
# unlock, each time step usable once, five wrong codes lock verification for five minutes).
# The secret lives only in HOLLY_TOTP_SECRET_FILE (a data-dir file, mode 600). It is read on each
# check and is never logged, printed or returned. No secret means everything stays locked.
import base64 as _totp_b64
import hashlib as _totp_hashlib
import hmac as _totp_hmac
import struct as _totp_struct

HOLLY_TOTP_SECRET_FILE = os.environ.get("HOLLY_TOTP_SECRET_FILE", "/data/holly-totp.key")
HOLLY_TOTP_STATE_FILE = os.environ.get("HOLLY_TOTP_STATE_FILE", "/data/holly-totp-state.json")
HOLLY_TOTP_STEP_SECONDS = 30
HOLLY_TOTP_DIGITS = 6
HOLLY_TOTP_DRIFT_STEPS = 1
HOLLY_TOTP_UNLOCK_SECONDS = 15 * 60
HOLLY_TOTP_MAX_BAD_CODES = 5
HOLLY_TOTP_LOCKOUT_SECONDS = 5 * 60
_holly_totp_lock = threading.Lock()
_holly_totp_memory_state: dict[str, Any] = {}

_TOTP_NUMBER_WORDS = {
    "zero": "0", "oh": "0", "nought": "0", "naught": "0", "nil": "0",
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9",
}
_TOTP_HOMOPHONES = {
    "o": "0", "won": "1", "to": "2", "too": "2", "tree": "3", "free": "3",
    "for": "4", "fore": "4", "fiv": "5", "sicks": "6", "sex": "6",
    "ate": "8", "nein": "9", "niner": "9",
}
_TOTP_REPEAT = {"double": 2, "treble": 3, "triple": 3}


def _holly_totp_load_secret() -> bytes | None:
    try:
        raw = Path(HOLLY_TOTP_SECRET_FILE).read_text(encoding="ascii")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        logger.warning("Holly TOTP secret unreadable; tools stay locked.")
        return None
    text = "".join(raw.split()).upper().rstrip("=")
    if not text:
        return None
    try:
        key = _totp_b64.b32decode(text + "=" * (-len(text) % 8))
    except ValueError:
        logger.warning("Holly TOTP secret invalid; tools stay locked.")
        return None
    return key if len(key) >= 10 else None


def _holly_totp_at(key: bytes, step: int) -> str:
    digest = _totp_hmac.new(key, _totp_struct.pack(">Q", step), _totp_hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = _totp_struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10 ** HOLLY_TOTP_DIGITS)).zfill(HOLLY_TOTP_DIGITS)


def _holly_totp_digits(text: str, homophones: bool) -> str:
    words = dict(_TOTP_NUMBER_WORDS)
    if homophones:
        words.update(_TOTP_HOMOPHONES)
    out: list[str] = []
    repeat = 1
    for token in re.findall(r"[a-z]+|\d", text):
        if token.isdigit():
            out.append(token * repeat)
            repeat = 1
        elif token in _TOTP_REPEAT:
            repeat = _TOTP_REPEAT[token]
        elif words.get(token):
            out.append(words[token] * repeat)
            repeat = 1
    return "".join(out)


def _holly_totp_only_number_words(raw: Any) -> bool:
    words = set(_TOTP_NUMBER_WORDS) | set(_TOTP_HOMOPHONES) | set(_TOTP_REPEAT) | {"and"}
    tokens = re.findall(r"[a-z]+|\d", str(raw or "").lower())
    return bool(tokens) and all(t.isdigit() or t in words for t in tokens)


def _holly_totp_normalise(raw: Any) -> str | None:
    text = str(raw or "").lower().replace("-", " ").replace(",", " ").replace(".", " ")
    for homophones in (False, True):
        digits = _holly_totp_digits(text, homophones)
        if len(digits) == HOLLY_TOTP_DIGITS:
            return digits
    return None


def _holly_totp_read_state() -> dict[str, Any]:
    try:
        data = json.loads(Path(HOLLY_TOTP_STATE_FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return dict(_holly_totp_memory_state)


def _holly_totp_write_state(data: dict[str, Any]) -> None:
    _holly_totp_memory_state.clear()
    _holly_totp_memory_state.update(data)
    path = Path(HOLLY_TOTP_STATE_FILE)
    try:
        fd, tmp = tempfile.mkstemp(prefix=".holly-totp-state.", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        logger.warning("Holly TOTP state not saved to disk; kept in memory only.")


def _holly_totp_entry(data: dict[str, Any], username: str) -> dict[str, Any]:
    caller = (username or "anonymous").strip().lower() or "anonymous"
    entry = data.get(caller)
    if not isinstance(entry, dict):
        entry = {}
        data[caller] = entry
    return entry


def _holly_totp_minutes(seconds: float) -> int:
    return max(1, int((seconds + 59) // 60))


def _holly_totp_status(username: str, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    enrolled = _holly_totp_load_secret() is not None
    with _holly_totp_lock:
        entry = _holly_totp_entry(_holly_totp_read_state(), username)
    unlock_left = float(entry.get("unlock_until") or 0) - now
    lock_left = float(entry.get("lock_until") or 0) - now
    return {
        "enrolled": enrolled,
        "unlocked": bool(enrolled and unlock_left > 0 and lock_left <= 0),
        "unlock_left": unlock_left,
        "lock_left": lock_left,
    }


def _holly_totp_unlocked(username: str, now: float | None = None) -> bool:
    return bool(_holly_totp_status(username, now)["unlocked"])


def _holly_totp_locked_message() -> str:
    if _holly_totp_load_secret() is None:
        return "Holly's tools are locked because the Authenticator code hasn't been set up yet."
    return (
        "Send \"unlock\" followed by your six-digit Holly code "
        "(for example \"unlock 123456\") and I'll be able to do it. It stays unlocked for 15 minutes."
    )


def _holly_totp_verify(username: str, raw_code: Any, now: float | None = None) -> str:
    key = _holly_totp_load_secret()
    if key is None:
        return "Holly's tools are locked because the Authenticator code hasn't been set up yet."
    now = time.time() if now is None else now
    with _holly_totp_lock:
        data = _holly_totp_read_state()
        entry = _holly_totp_entry(data, username)
        lock_until = float(entry.get("lock_until") or 0)
        if lock_until > now:
            return (
                f"Too many wrong codes. Holly's tools are locked for about "
                f"{_holly_totp_minutes(lock_until - now)} more minutes."
            )
        code = _holly_totp_normalise(raw_code)
        if code is None:
            return "I didn't catch six digits. Send \"unlock\" followed by your six-digit Holly code."
        step_now = int(now // HOLLY_TOTP_STEP_SECONDS)
        matched: int | None = None
        for step in range(step_now - HOLLY_TOTP_DRIFT_STEPS, step_now + HOLLY_TOTP_DRIFT_STEPS + 1):
            if _totp_hmac.compare_digest(_holly_totp_at(key, step), code) and matched is None:
                matched = step
        if matched is not None and matched <= int(entry.get("last_step") or -1):
            logger.info("Holly TOTP replay refused user=%s", username)
            return "That code has already been used. Wait for the next one in Authenticator and send me that."
        if matched is not None:
            entry["last_step"] = matched
            entry["bad"] = 0
            entry["lock_until"] = 0
            entry["unlock_until"] = now + HOLLY_TOTP_UNLOCK_SECONDS
            _holly_totp_write_state(data)
            logger.info("Holly TOTP accepted user=%s unlock_minutes=%s", username, HOLLY_TOTP_UNLOCK_SECONDS // 60)
            return f"Thanks, code accepted. Holly's tools are unlocked for {HOLLY_TOTP_UNLOCK_SECONDS // 60} minutes."
        bad = int(entry.get("bad") or 0) + 1
        if bad >= HOLLY_TOTP_MAX_BAD_CODES:
            entry["bad"] = 0
            entry["lock_until"] = now + HOLLY_TOTP_LOCKOUT_SECONDS
            entry["unlock_until"] = 0
            _holly_totp_write_state(data)
            logger.warning("Holly TOTP lockout user=%s minutes=%s", username, HOLLY_TOTP_LOCKOUT_SECONDS // 60)
            return (
                f"Too many wrong codes. Holly's tools are locked for about "
                f"{HOLLY_TOTP_LOCKOUT_SECONDS // 60} minutes."
            )
        entry["bad"] = bad
        _holly_totp_write_state(data)
        logger.info("Holly TOTP wrong code user=%s bad=%s", username, bad)
        return f"That code didn't match. You have {HOLLY_TOTP_MAX_BAD_CODES - bad} more tries."


def _holly_totp_lock_now(username: str) -> str:
    with _holly_totp_lock:
        data = _holly_totp_read_state()
        entry = _holly_totp_entry(data, username)
        was_unlocked = float(entry.get("unlock_until") or 0) > time.time()
        entry["unlock_until"] = 0  # last_step is kept, so a used code can never be replayed
        _holly_totp_write_state(data)
    if was_unlocked:
        return "Locked. Holly's tools need your six-digit Holly code again."
    return "Holly's tools are already locked."


_HOLLY_UNLOCK_RE = re.compile(r"^\s*/?unlock\b(?P<arg>[^\n]{0,80})$", re.IGNORECASE)
_HOLLY_LOCK_RE = re.compile(r"^\s*/?lock(?:\s+(?:holly|tools|holly's tools|it|up|now))?\W*$", re.IGNORECASE)


def _holly_totp_parse(message: str) -> dict[str, Any] | None:
    text = (message or "").strip()
    if not text:
        return None
    if _HOLLY_LOCK_RE.match(text):
        return {"action": "lock"}
    match = _HOLLY_UNLOCK_RE.match(text)
    if not match:
        return None
    arg = match.group("arg").strip()
    slash = text.startswith("/")
    if not arg or arg.lower() in {"status", "?"}:
        return {"action": "status"}
    if _holly_totp_normalise(arg) is not None:
        return {"action": "unlock", "arg": arg}
    if slash or _holly_totp_only_number_words(arg):
        return {"action": "unlock", "arg": arg}  # bad format; verify() explains
    return None  # "unlock my phone" and the like go to the assistant as normal


def _holly_totp_is_code_message(message: str) -> bool:
    request = _holly_totp_parse(message)
    return bool(request and request["action"] == "unlock")


def _holly_totp_redact(message: str) -> str:
    return "[Holly unlock]" if _holly_totp_is_code_message(message) else message


def _holly_totp_events(message: str, user: dict[str, Any] | None):
    """Return an event generator if this message is a lock/unlock request, else None."""
    request = _holly_totp_parse(message)
    if request is None:
        return None

    def gen():
        username = str((user or {}).get("username") or "").lower()
        if not user:
            reply = "Please sign in to Holly first."
        elif username not in ASK_SAM_ALLOWED_USERS:
            reply = "Sorry, unlocking Holly's tools isn't enabled for your account."
        elif request["action"] == "lock":
            reply = _holly_totp_lock_now(username)
        elif request["action"] == "status":
            status = _holly_totp_status(username)
            if not status["enrolled"]:
                reply = "Holly's tools are locked because the Authenticator code hasn't been set up yet."
            elif status["lock_left"] > 0:
                reply = f"Locked after too many wrong codes, for about {_holly_totp_minutes(status['lock_left'])} more minutes."
            elif status["unlocked"]:
                reply = f"Holly's tools are unlocked for about {_holly_totp_minutes(status['unlock_left'])} more minutes."
            else:
                reply = "Holly's tools are locked. Send \"unlock\" followed by your six-digit Holly code to unlock them for 15 minutes."
        else:
            reply = _holly_totp_verify(username, request["arg"])
        yield {"type": "token", "content": reply}

    return gen()


# --- Ask Sam / Ask Tess: bridges to AImaster and Tess chat APIs (Star, WORK-79 / WORK-83) ---
# Deterministic intent handler: when an allowed, signed-in user asks Holly to message Sam or Tess,
# Holly posts to that bot's /chat endpoint, waits for the reply and reads it back. Follow-ups in
# the same Holly browser session continue the same conversation. "Ask him" is always Sam; "Ask her"
# goes to whoever this session last spoke to among Tess and Helena; if the target is otherwise
# ambiguous, Holly uses whichever bot this session last spoke to.
# Both tools are gated by the Holly-tools TOTP unlock.
AIMASTER_CHAT_URL = (os.environ.get("AIMASTER_CHAT_URL") or "http://192.168.1.215:8790/chat").strip()
AIMASTER_TOKEN_FILE = os.environ.get("AIMASTER_TOKEN_FILE", "/data/aimaster.key")
AIMASTER_FROM = (os.environ.get("AIMASTER_FROM") or "Holly").strip() or "Holly"
AIMASTER_VOICE = (os.environ.get("AIMASTER_VOICE") or "").strip()
TESS_CHAT_URL = (os.environ.get("TESS_CHAT_URL") or "http://100.77.120.4:8791/chat").strip()
TESS_TOKEN_FILE = os.environ.get("TESS_TOKEN_FILE", "/data/tess.key")
TESS_FROM = (os.environ.get("TESS_FROM") or "Holly").strip() or "Holly"
ASK_SAM_ALLOWED_USERS = {
    name.strip().lower()
    for name in os.environ.get("ASK_SAM_ALLOWED_USERS", "jon,admin").split(",")
    if name.strip()
}
ASK_BOT_IDLE_SECONDS = 30 * 60
ASK_BOT_POST_TIMEOUT = {"sam": 220, "tess": 200, "helena": 200}
ASK_BOT_POLL_SECONDS = {"sam": 120, "tess": 200, "helena": 200}  # extra wait after HTTP 504; Tess/Helena can be warming up
ASK_BOT_TOTAL_WAIT = 390  # stay under Holly's 420 s UI hard cap for a first token
ASK_SAM_SIGNOFF = "Lovely chatting, Sam, take care, bye for now."
ASK_TESS_SIGNOFF = "Lovely chatting, Tess, take care, bye for now."
ASK_HELENA_SIGNOFF = "Lovely chatting, Helena, take care, bye for now."
ASK_SAM_TIMEOUT_SECONDS = ASK_BOT_POST_TIMEOUT["sam"]  # kept for older test hooks
ASK_SAM_IDLE_SECONDS = ASK_BOT_IDLE_SECONDS
_ask_bot_state: dict[str, dict[str, Any]] = {}
_ask_bot_lock = threading.Lock()
_ask_sam_chats: dict[str, dict[str, Any]] = {}  # alias updated alongside sam entries, for older tests
_ask_sam_lock = _ask_bot_lock

_ASK_BOT_LEAD = (
    r"(?:(?:please|hey|hi|ok(?:ay)?|right|so|now|and|then|also|just|"
    r"can you|could you|would you|will you|holly)[,:]?\s+)*"
)
_ASK_BOT_START_RE = re.compile(
    r"^\s*" + _ASK_BOT_LEAD
    + r"(?P<verb>ask|tell|message|text|ping|dm|check with|check in with|chat with|chat to|talk to|"
    r"speak to|speak with|say (?:hi|hello|hey) to|say to|let|send (?:a message |a note |something )?to)"
    r"\s+(?P<who>sam|helena|tess)\b(?P<sep>[\s,:\-]*)(?P<rest>.*)$",
    re.IGNORECASE | re.DOTALL,
)
_ASK_BOT_FOLLOWUP_RE = re.compile(
    r"^\s*" + _ASK_BOT_LEAD
    + r"(?P<verb>ask|tell|let|say to|reply to|respond to|answer|check with|message|thank)"
    r"\s+(?P<who>him|her|them|sam|helena|tess)\b(?P<sep>[\s,:\-]*)(?P<rest>.*)$",
    re.IGNORECASE | re.DOTALL,
)
_ASK_BOT_END_RE = re.compile(
    r"^\s*" + _ASK_BOT_LEAD
    + r"(?:(?:say )?(?:goodbye|good bye|bye|farewell)(?: to)?(?: (?P<end_who1>sam|helena|tess|him|her|them))?"
    r"|(?:end|finish|close|wrap up|stop|leave)(?: (?:the|that|this|my))?"
    r"(?: (?:chat|conversation|talk))?(?: with (?P<end_who2>sam|helena|tess|him|her|them))?"
    r"|sign off(?: with (?P<end_who3>sam|helena|tess|him|her|them))?"
    r"|that'?s all(?: with (?P<end_who4>sam|helena|tess))?)\W*$",
    re.IGNORECASE,
)
_ASK_BOT_NEW_RE = re.compile(
    r"\b(?:new|fresh)\s+(?:chat|conversation)\s+with\s+(?P<who>sam|helena|tess)\b",
    re.IGNORECASE,
)
_ASK_BOT_NEW_OPEN_RE = re.compile(
    r"^\s*" + _ASK_BOT_LEAD
    + r"(?:start |begin |open )?(?:a )?(?:new|fresh)\s+(?:chat|conversation)\s+with\s+(?P<who>sam|helena|tess)\b(?P<sep>[\s,:\-]*)(?P<rest>.*)$",
    re.IGNORECASE | re.DOTALL,
)
_ASK_BOT_END_HINT_RE = re.compile(r"\b(?:chat|conversation|talk|sign off|him|her|them|sam|helena|tess)\b", re.IGNORECASE)

_ASK_BOT_AUTO_RE = re.compile(
    r"^\s*" + _ASK_BOT_LEAD
    + r"(?:have\s+)?(?:(?:an?|the)\s+)?(?:(?P<turns1>\d{1,2})[\s-]*)?(?:turn\s+)?"
    r"(?:chat|conversation|talk|word)\s+(?:to|with)\s+(?P<who>sam|helena|tess|him|her|them)\s+"
    + r"(?:about|regarding|on)\s+(?P<topic>.+?)"
    + r"(?:\s+(?:for\s+)?(?P<turns2>\d{1,2})\s+turns?)?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_ASK_BOT_STOP_RE = re.compile(
    r"^\s*" + _ASK_BOT_LEAD
    + r"(?:stop(?:ping)?(?:\s+the)?(?:\s+chat|\s+conversation|\s+chatting|\s+talking)"
    r"(?:\s+with\s+(?P<who>sam|helena|tess|him|her|them))?|please\s+stop(?:\s+the\s+chat)?)\s*$",
    re.IGNORECASE,
)
ASK_BOT_AUTO_DEFAULT_TURNS = 4
ASK_BOT_AUTO_MIN_TURNS = 2
ASK_BOT_AUTO_MAX_TURNS = 8
_ask_bot_runs: dict[str, dict[str, Any]] = {}
# Words/phrases that make the sam-tools shim force a tool on the follow-up prompt.
# We never change the shim; we only keep our prompt from looking like a tool request.
_ASK_BOT_SHIM_TRIGGER_RE = re.compile(
    r"\b(?:weathers?|forecast|trades?|trading|pnl|profits?|losses?|headlines?|news|"
    r"prices?|priced|markets?|authenticator|enrol(?:led|ment)?)\b",
    re.IGNORECASE,
)


def _ask_bot_resolve_who(token: str | None, last: str | None, last_her: str | None = None) -> str | None:
    name = (token or "").strip().lower()
    if name in {"sam", "him"}:
        return "sam"
    if name == "helena":
        return "helena"
    if name == "tess":
        return "tess"
    if name == "her":
        if last in {"tess", "helena"}:
            return last
        if last_her in {"tess", "helena"}:
            return last_her
        return None
    if name in {"them", "they"}:
        return last
    return last


def _ask_bot_display(bot: str) -> str:
    return {"sam": "Sam", "tess": "Tess", "helena": "Helena"}.get(bot or "", (bot or "").title())


def _ask_bot_signoff_text(bot: str) -> str:
    if bot == "helena":
        return ASK_HELENA_SIGNOFF
    if bot in {"tess", "helena"}:
        return ASK_TESS_SIGNOFF
    return ASK_SAM_SIGNOFF


def _ask_bot_endpoint(bot: str) -> tuple[str, str]:
    if bot == "sam":
        return AIMASTER_CHAT_URL, AIMASTER_TOKEN_FILE
    return TESS_CHAT_URL, TESS_TOKEN_FILE


def _ask_bot_pronoun(bot: str) -> str:
    return "he" if bot == "sam" else "she"


def _ask_bot_swap_pronouns(text: str, bot: str) -> str:
    """Turn third-person references into second person. Tess: simple her → your."""
    aux = {"is": "are", "was": "were", "has": "have", "does": "do", "did": "did", "will": "will",
           "would": "would", "can": "can", "could": "could", "should": "should"}

    def aux_repl(match: re.Match[str]) -> str:
        return f"{aux[match.group(1).lower()]} you"

    if bot in {"tess", "helena"}:
        text = re.sub(r"\b(is|was|has|does|did|will|would|can|could|should) she\b", aux_repl, text, flags=re.IGNORECASE)
        text = re.sub(r"\bshe'?s\b", "you're", text, flags=re.IGNORECASE)
        text = re.sub(
            r"\bshe (is|was|has|does)\b",
            lambda m: "you " + {"is": "are", "was": "were", "has": "have", "does": "do"}[m.group(1).lower()],
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(r"\bshe\b", "you", text, flags=re.IGNORECASE)
        text = re.sub(r"\bherself\b", "yourself", text, flags=re.IGNORECASE)
        text = re.sub(r"\bhers\b", "yours", text, flags=re.IGNORECASE)
        text = re.sub(r"\bher\b", "your", text, flags=re.IGNORECASE)
    else:
        text = re.sub(r"\b(is|was|has|does|did|will|would|can|could|should) he\b", aux_repl, text, flags=re.IGNORECASE)
        text = re.sub(r"\bhe'?s\b", "you're", text, flags=re.IGNORECASE)
        text = re.sub(
            r"\bhe (is|was|has|does)\b",
            lambda m: "you " + {"is": "are", "was": "were", "has": "have", "does": "do"}[m.group(1).lower()],
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(r"\bhe\b", "you", text, flags=re.IGNORECASE)
        text = re.sub(r"\bhis\b", "your", text, flags=re.IGNORECASE)
        text = re.sub(r"\bhimself\b", "yourself", text, flags=re.IGNORECASE)
        text = re.sub(r"\bhim\b", "you", text, flags=re.IGNORECASE)
    text = re.sub(
        r"\byou ([a-z]{3,}?)s\b",
        lambda m: m.group(0) if m.group(1).endswith(("s", "u", "i")) else f"you {m.group(1)}",
        text,
        flags=re.IGNORECASE,
    )
    return text


def _ask_bot_compose(bot: str, verb: str, sep: str, rest: str, first_turn: bool) -> tuple[str, bool]:
    """Return (text for the other bot, sent_verbatim)."""
    name = _ask_bot_display(bot)
    sender = AIMASTER_FROM if bot == "sam" else TESS_FROM
    verb = verb.lower().strip()
    rest = (rest or "").strip()
    quoted = re.search(r'["\u201c](.+?)["\u201d]', rest, flags=re.DOTALL)
    if quoted and quoted.group(1).strip():
        return quoted.group(1).strip(), True
    if ":" in (sep or "") and rest:
        return rest, True
    if not rest:
        return (f"Hello {name}, how are you?" if first_turn else ""), False
    text = rest
    if verb in {"tell", "let", "message", "text", "ping", "dm", "say to", "thank", "reply to", "respond to", "answer"} or verb.startswith("send"):
        text = re.sub(r"^(?:know\s+)?(?:that\s+)?", "", text, flags=re.IGNORECASE)
    text = _ask_bot_swap_pronouns(text, bot).strip()
    if not text:
        return "", False
    if verb in {"ask", "check with", "check in with"}:
        if re.match(r"^(?:how|what|why|when|where|who|which|whether|if|about)\b", text, flags=re.IGNORECASE):
            text = f"Could you tell me {text.rstrip('?.! ')}?"
        elif re.match(r"^(?:are|do|did|can|could|will|would|have|should|were)\b", text, flags=re.IGNORECASE):
            text = text.rstrip("?.! ") + "?"
    text = text[0].upper() + text[1:]
    if text[-1] not in ".!?":
        text += "."
    if first_turn and not re.match(r"^(?:hi|hello|hey|good (?:morning|afternoon|evening))\b", text, flags=re.IGNORECASE):
        text = f"Hi {name}, it's {sender}. {text}"
    return text, False


def _ask_bot_session(session_id: str) -> dict[str, Any]:
    now = time.time()
    with _ask_bot_lock:
        state = _ask_bot_state.get(session_id)
        if not isinstance(state, dict):
            state = {}
            _ask_bot_state[session_id] = state
        for bot in ("sam", "tess", "helena"):
            chat = state.get(bot)
            if isinstance(chat, dict) and now - float(chat.get("updated") or 0) > ASK_BOT_IDLE_SECONDS:
                state.pop(bot, None)
                if state.get("last") == bot:
                    state["last"] = None
                if state.get("last_her") == bot:
                    state["last_her"] = None
        _ask_sam_chats.clear()
        if isinstance(state.get("sam"), dict) and state["sam"].get("conversation_id"):
            _ask_sam_chats[session_id] = dict(state["sam"])
        return {
            "sam": dict(state["sam"]) if isinstance(state.get("sam"), dict) else None,
            "tess": dict(state["tess"]) if isinstance(state.get("tess"), dict) else None,
            "helena": dict(state["helena"]) if isinstance(state.get("helena"), dict) else None,
            "last": state.get("last"),
            "last_her": state.get("last_her") if state.get("last_her") in {"tess", "helena"} else None,
        }


def _ask_bot_set(session_id: str, bot: str, conv_id: str | None, *, clear: bool = False) -> None:
    with _ask_bot_lock:
        state = _ask_bot_state.setdefault(session_id, {})
        if clear or not conv_id:
            state.pop(bot, None)
            if state.get("last") == bot:
                state["last"] = None
        else:
            state[bot] = {"conversation_id": conv_id, "updated": time.time()}
            state["last"] = bot
            if bot in {"tess", "helena"}:
                state["last_her"] = bot
        if session_id in _ask_sam_chats and bot == "sam":
            if clear or not conv_id:
                _ask_sam_chats.pop(session_id, None)
            else:
                _ask_sam_chats[session_id] = dict(state["sam"])
        elif bot == "sam" and conv_id and not clear:
            _ask_sam_chats[session_id] = dict(state["sam"])


def _ask_bot_parse(message: str, last: str | None, sam_active: bool, tess_active: bool, helena_active: bool = False, last_her: str | None = None) -> dict[str, Any] | None:
    text = (message or "").strip()
    if not text:
        return None
    lowered = text.lower()
    if lowered == "/sam" or lowered.startswith("/sam "):
        arg = text[4:].strip()
        if arg.lower() in {"end", "bye", "goodbye", "stop"}:
            return {"bot": "sam", "action": "end"}
        if arg.lower().startswith("chat"):
            topic, turns = _ask_bot_auto_topic_turns(arg[4:].strip())
            return {"bot": "sam", "action": "auto", "topic": topic, "turns": turns, "new": True}
        if arg.lower().startswith("new"):
            return {"bot": "sam", "action": "send", "verb": "tell", "sep": ":", "rest": arg[3:].strip(), "new": True}
        return {"bot": "sam", "action": "send", "verb": "tell", "sep": ":", "rest": arg, "new": False}
    if lowered == "/tess" or lowered.startswith("/tess "):
        arg = text[5:].strip()
        if arg.lower() in {"end", "bye", "goodbye", "stop"}:
            return {"bot": "tess", "action": "end"}
        if arg.lower().startswith("chat"):
            topic, turns = _ask_bot_auto_topic_turns(arg[4:].strip())
            return {"bot": "tess", "action": "auto", "topic": topic, "turns": turns, "new": True}
        if arg.lower().startswith("new"):
            return {"bot": "tess", "action": "send", "verb": "tell", "sep": ":", "rest": arg[3:].strip(), "new": True}
        return {"bot": "tess", "action": "send", "verb": "tell", "sep": ":", "rest": arg, "new": False}
    if lowered == "/helena" or lowered.startswith("/helena "):
        arg = text[8:].strip()
        if arg.lower() in {"end", "bye", "goodbye", "stop"}:
            return {"bot": "helena", "action": "end"}
        if arg.lower().startswith("chat"):
            topic, turns = _ask_bot_auto_topic_turns(arg[4:].strip())
            return {"bot": "helena", "action": "auto", "topic": topic, "turns": turns, "new": True}
        if arg.lower().startswith("new"):
            return {"bot": "helena", "action": "send", "verb": "tell", "sep": ":", "rest": arg[3:].strip(), "new": True}
        return {"bot": "helena", "action": "send", "verb": "tell", "sep": ":", "rest": arg, "new": False}
    stop = _ASK_BOT_STOP_RE.match(text)
    if stop:
        return {"bot": _ask_bot_resolve_who(stop.group("who"), last, last_her), "action": "stop"}
    auto = _ASK_BOT_AUTO_RE.match(text)
    if auto:
        topic, turns = _ask_bot_auto_topic_turns(auto.group("topic") or "")
        if auto.group("turns1") or auto.group("turns2"):
            raw_turns = auto.group("turns2") or auto.group("turns1")
            turns = _ask_bot_clamp_turns(int(raw_turns))
        return {
            "bot": _ask_bot_resolve_who(auto.group("who"), last, last_her),
            "action": "auto",
            "topic": topic,
            "turns": turns,
            "new": True,
        }

    new_open = _ASK_BOT_NEW_OPEN_RE.match(text)
    if new_open:
        rest = re.sub(r"^(?:and\s+)?(?:say\s+)?", "", (new_open.group("rest") or "").strip(), flags=re.IGNORECASE)
        return {
            "bot": _ask_bot_resolve_who(new_open.group("who"), last, last_her),
            "action": "send",
            "verb": "tell",
            "sep": ":" if rest else new_open.group("sep"),
            "rest": rest,
            "new": True,
        }
    new_match = _ASK_BOT_NEW_RE.search(text)
    start = _ASK_BOT_START_RE.match(text)
    follow = _ASK_BOT_FOLLOWUP_RE.match(text)
    end = _ASK_BOT_END_RE.match(text)

    if start:
        bot = _ask_bot_resolve_who(start.group("who"), last, last_her)
        return {
            "bot": bot,
            "action": "send",
            "verb": start.group("verb"),
            "sep": start.group("sep"),
            "rest": start.group("rest"),
            "new": bool(new_match and _ask_bot_resolve_who(new_match.group("who"), last, last_her) == bot),
        }
    if follow:
        bot = _ask_bot_resolve_who(follow.group("who"), last, last_her)
        if bot is None:
            return None
        # "him" is always Sam; "her" is the last of Tess/Helena; "them" uses last spoken
        return {
            "bot": bot,
            "action": "send",
            "verb": follow.group("verb"),
            "sep": follow.group("sep"),
            "rest": follow.group("rest"),
            "new": False,
        }
    if end:
        who_token = end.group("end_who1") or end.group("end_who2") or end.group("end_who3") or end.group("end_who4")
        named = _ask_bot_resolve_who(who_token, None, last_her) if who_token else None
        if named:
            return {"bot": named, "action": "end"}
        # Ambiguous close: only when an open chat exists, and only if the wording
        # is clearly about ending a chat (not a bare "that's all" / "bye").
        if not _ASK_BOT_END_HINT_RE.search(text):
            return None
        active = {"sam": sam_active, "tess": tess_active, "helena": helena_active}
        if last in active and active[last]:
            return {"bot": last, "action": "end"}
        living = [name for name, on in active.items() if on]
        if len(living) == 1:
            return {"bot": living[0], "action": "end"}
        return None
    return None


def _ask_bot_load_token(path: str) -> str:
    try:
        file_path = Path(path)
        if file_path.is_file():
            return file_path.read_text(encoding="utf-8").strip()
    except OSError:
        logger.warning("Chat token file could not be read.")
    return ""


def _ask_bot_http(method: str, url: str, body: dict[str, Any] | None, timeout: float, token: str):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Authorization": f"Bearer {token}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib_request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib_request.urlopen(req, timeout=timeout) as resp:  # nosec B310 - fixed internal URL from config, not user input.
            raw = resp.read().decode("utf-8", "replace")
            code = resp.status
    except urllib_error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        code = exc.code
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    return code, (parsed if isinstance(parsed, dict) else {}), raw


def _ask_bot_poll_url(chat_url: str, conv_id: str) -> str:
    return f"{chat_url.rstrip('/')}/{conv_id}"


def _ask_bot_send_blocking(bot: str, text: str, conv_id: str | None) -> tuple[bool, str, str | None]:
    """POST to the bot's /chat and wait. Returns (ok, reply_or_error, conversation_id)."""
    if bot in {"tess", "helena"}:
        url, token_path, sender = TESS_CHAT_URL, TESS_TOKEN_FILE, TESS_FROM
        body: dict[str, Any] = {"from": sender, "text": text, "to": bot}
        poll_kind = "tess"
    else:
        url, token_path, sender = AIMASTER_CHAT_URL, AIMASTER_TOKEN_FILE, AIMASTER_FROM
        body = {"from": sender, "text": text, "speak": True, "print": True}
        if AIMASTER_VOICE:
            body["voice"] = AIMASTER_VOICE
        poll_kind = "aimaster"
    token = _ask_bot_load_token(token_path)
    name = _ask_bot_display(bot)
    if not token:
        return False, f"Ask {name} isn't configured on this Holly yet (no API token).", conv_id
    if conv_id:
        body["conversation_id"] = conv_id
    started = time.monotonic()
    try:
        code, parsed, raw = _ask_bot_http("POST", url, body, ASK_BOT_POST_TIMEOUT[bot], token)
    except Exception as exc:  # noqa: BLE001 - reported to the user, never includes the token
        logger.warning("Ask %s request failed: %s", name, type(exc).__name__)
        return False, f"I couldn't reach {name} just now ({type(exc).__name__}).", conv_id
    new_id = str(parsed.get("conversation_id") or conv_id or "") or None
    if code == 200 and parsed.get("reply") is not None:
        return True, str(parsed["reply"]).strip(), new_id
    error_text = str(parsed.get("error") or "").strip()
    if code == 504 and "not processed" in error_text.lower():
        return False, f"{name} didn't take the message (it wasn't stored). Please try again.", new_id
    still_running = code == 504 and new_id and (
        "still running" in error_text.lower() or "reply will be stored" in error_text.lower() or poll_kind == "tess"
    )
    if still_running and new_id:
        turns0 = parsed.get("turns")
        try:
            turns0_i = int(turns0)
        except (TypeError, ValueError):
            turns0_i = 0
        deadline = started + ASK_BOT_TOTAL_WAIT
        poll_end = min(deadline, time.monotonic() + ASK_BOT_POLL_SECONDS[bot])
        while time.monotonic() < poll_end:
            time.sleep(5)
            try:
                c2, p2, _raw = _ask_bot_http("GET", _ask_bot_poll_url(url, new_id), None, 20.0, token)
            except Exception:  # noqa: BLE001
                continue
            if poll_kind == "tess":
                if c2 == 200 and str(p2.get("status") or "") == "idle":
                    try:
                        turns_now = int(p2.get("turns") or 0)
                    except (TypeError, ValueError):
                        turns_now = 0
                    if turns_now > turns0_i:
                        msgs = p2.get("messages") or []
                        if msgs:
                            return True, str(msgs[-1].get("content") or "").strip(), new_id
                    return False, f"{name} didn't produce a reply in time. Try again shortly.", new_id
            else:
                msgs = p2.get("messages") or []
                if c2 == 200 and msgs and msgs[-1].get("role") == "assistant":
                    return True, str(msgs[-1].get("content") or "").strip(), new_id
        return False, f"{name} is still working on a reply and it didn't arrive in time. Try again shortly.", new_id
    logger.warning("Ask %s got HTTP %s.", name, code)
    err = error_text[:160]
    return False, f"{name} didn't reply (HTTP {code}{': ' + err if err else ''}).", new_id


def _ask_sam_http(method: str, url: str, body: dict[str, Any] | None, timeout: float, token: str):
    return _ask_bot_http(method, url, body, timeout, token)


def _ask_sam_send_blocking(text: str, conv_id: str | None) -> tuple[bool, str, str | None]:
    return _ask_bot_send_blocking("sam", text, conv_id)


def _ask_tess_send_blocking(text: str, conv_id: str | None) -> tuple[bool, str, str | None]:
    return _ask_bot_send_blocking("tess", text, conv_id)


def _ask_helena_send_blocking(text: str, conv_id: str | None) -> tuple[bool, str, str | None]:
    return _ask_bot_send_blocking("helena", text, conv_id)


def _ask_bot_exchange(bot: str, text: str, conv_id: str | None, status_text: str):
    """Run the blocking call in a worker thread; yield ('status', str) ticks, then ('result', tuple)."""
    out: queue.Queue = queue.Queue()
    name = _ask_bot_display(bot)

    def worker() -> None:
        try:
            out.put(("ok", _ask_bot_send_blocking(bot, text, conv_id)))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Ask %s worker failed: %s", name, type(exc).__name__)
            out.put(("err", (False, f"I couldn't reach {name} just now ({type(exc).__name__}).", conv_id)))

    threading.Thread(target=worker, daemon=True, name=f"holly-ask-{bot}").start()
    started = time.monotonic()
    yield ("status", status_text + "\n")
    result: tuple[bool, str, str | None] | None = None
    while True:
        try:
            kind, value = out.get(timeout=15)
            result = value if kind == "ok" else value
            break
        except queue.Empty:
            elapsed = int(time.monotonic() - started)
            if elapsed >= ASK_BOT_TOTAL_WAIT:
                result = (False, f"{name} is still working on a reply and it didn't arrive in time. Try again shortly.", conv_id)
                break
            if bot in {"tess", "helena"} and elapsed >= 20:
                yield ("status", f"{name} is warming up\u2026 she can take a few minutes. {elapsed} s so far\n")
            else:
                yield ("status", f"Still waiting for {name}\u2026 {elapsed} s so far\n")
    yield ("result", result)


def _ask_bot_status_text(bot: str, ending: bool = False) -> str:
    name = _ask_bot_display(bot)
    if bot in {"tess", "helena"}:
        if ending:
            return f"Saying goodbye to {name}\u2026 she can take a minute or two (longer if she's warming up)"
        return f"Asking {name}\u2026 she can take a minute or two (longer if she's warming up)"
    if ending:
        return f"Saying goodbye to {name}\u2026 he can take a minute or two"
    return f"Asking {name}\u2026 he can take a minute or two"



def _ask_bot_clamp_turns(n: int) -> int:
    return max(ASK_BOT_AUTO_MIN_TURNS, min(ASK_BOT_AUTO_MAX_TURNS, int(n)))


def _ask_bot_auto_topic_turns(text: str) -> tuple[str, int]:
    """Parse a topic string, taking an explicit turn count only when clearly written."""
    raw = (text or "").strip()
    raw = re.sub(r"^(?:about|regarding|on)\s+", "", raw, flags=re.IGNORECASE)
    turns = ASK_BOT_AUTO_DEFAULT_TURNS
    match = re.search(r"(?:,?\s+)?(?:for\s+)?(\d{1,2})\s+turns?\s*$", raw, flags=re.IGNORECASE)
    if match:
        turns = _ask_bot_clamp_turns(int(match.group(1)))
        raw = raw[: match.start()].strip()
    else:
        match = re.match(r"^(\d{1,2})\s+(.+)$", raw)
        if match and ASK_BOT_AUTO_MIN_TURNS <= int(match.group(1)) <= ASK_BOT_AUTO_MAX_TURNS:
            turns = int(match.group(1))
            raw = match.group(2).strip()
    return raw.strip().rstrip(".,;"), turns


def _ask_bot_soften_for_shim(text: str) -> str:
    """Rewrite shim trigger words so a casual follow-up prompt is not forced into a tool."""
    replacements = {
        "weathers": "conditions outside",
        "weather": "conditions outside",
        "forecast": "outlook",
        "trades": "that bit of work",
        "trade": "that bit of work",
        "trading": "that bit of work",
        "pnl": "the figures",
        "profits": "the figures",
        "profit": "the figures",
        "losses": "the figures",
        "loss": "the figures",
        "headlines": "those updates",
        "headline": "those updates",
        "news": "those updates",
        "prices": "the figures",
        "price": "the figures",
        "priced": "valued",
        "markets": "things in general",
        "market": "things in general",
        "authenticator": "the sign-in app",
        "enrolment": "set-up",
        "enrolled": "set up",
        "enrol": "set-up",
    }

    def repl(match: re.Match[str]) -> str:
        word = match.group(0)
        return replacements.get(word.lower(), word)

    return _ASK_BOT_SHIM_TRIGGER_RE.sub(repl, text or "")


def _ask_bot_run_get(session_id: str) -> dict[str, Any] | None:
    with _ask_bot_lock:
        run = _ask_bot_runs.get(session_id)
        return dict(run) if isinstance(run, dict) else None


def _ask_bot_run_start(session_id: str, bot: str) -> None:
    with _ask_bot_lock:
        _ask_bot_runs[session_id] = {"bot": bot, "stop": False, "active": True}


def _ask_bot_run_stop(session_id: str, bot: str | None = None) -> bool:
    with _ask_bot_lock:
        run = _ask_bot_runs.get(session_id)
        if not isinstance(run, dict) or not run.get("active"):
            return False
        if bot and run.get("bot") != bot:
            return False
        run["stop"] = True
        return True


def _ask_bot_run_should_stop(session_id: str) -> bool:
    with _ask_bot_lock:
        run = _ask_bot_runs.get(session_id)
        return bool(isinstance(run, dict) and run.get("stop"))


def _ask_bot_run_clear(session_id: str) -> None:
    with _ask_bot_lock:
        _ask_bot_runs.pop(session_id, None)


def _ask_bot_auto_opening(bot: str, topic: str) -> str:
    name = _ask_bot_display(bot)
    subject = topic.strip().rstrip(".") or "whatever's on your mind"
    return (
        f"Hi {name}, it's Holly. I was hoping we could have a little chat about {subject}. "
        f"What do you make of it?"
    )


def _ask_bot_auto_fallback(bot: str, turn: int) -> str:
    name = _ask_bot_display(bot)
    options = [
        f"That's a lovely way of putting it, {name}. What else strikes you about it?",
        "I hadn't thought of it quite like that. Can you say a bit more?",
        "That's interesting. How do you see it playing out from here?",
        "Fair point. Is there a part of it you keep coming back to?",
    ]
    return options[(max(turn, 1) - 1) % len(options)]


def _ask_bot_auto_clean_line(text: str) -> str:
    cleaned = (text or "").strip()
    cleaned = re.sub(r"^```(?:\w+)?\s*|\s*```$", "", cleaned).strip()
    cleaned = re.sub(r"^(?:holly\s*[:\-]|as holly[,:]\s*)", "", cleaned, flags=re.IGNORECASE).strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {'"', "'", "\u201c", "\u201d"}:
        cleaned = cleaned[1:-1].strip()
    return re.sub(r"\s+", " ", cleaned).strip()


def _ask_bot_auto_is_echo(line: str, last_other: str) -> bool:
    """True if Holly's line is mostly a repeat of the other bot's last reply."""
    a = re.sub(r"[^a-z0-9 ]+", " ", (line or "").lower()).split()
    b = re.sub(r"[^a-z0-9 ]+", " ", (last_other or "").lower()).split()
    if len(a) < 6 or len(b) < 6:
        return False
    if a[:8] == b[:8]:
        return True
    aset, bset = set(a), set(b)
    overlap = len(aset & bset) / max(1, len(aset))
    return overlap >= 0.7


def _ask_bot_auto_looks_like_tool(text: str) -> bool:
    lowered = (text or "").strip().lower()
    if not lowered:
        return True
    if lowered.startswith("{") or lowered.startswith("["):
        return True
    if re.search(r"\b(?:function_call|tool_call|get_weather|get_trades|get_news|get_live_cfd|get_datetime|get_health)\b", lowered):
        return True
    if "i've looked up" in lowered or "according to the tool" in lowered:
        return True
    return False


def _ask_bot_auto_followup(bot: str, topic: str, history: list[tuple[str, str]], turn: int) -> str:
    """Ask the existing LLM path for Holly's next line, without letting shim tools hijack it."""
    name = _ask_bot_display(bot)
    fallback = _ask_bot_auto_fallback(bot, turn)
    lines = []
    for role, text in history[-8:]:
        who = "Holly" if role == "holly" else name
        lines.append(f"{who}: {text}")
    transcript = _ask_bot_soften_for_shim("\n".join(lines))
    subject = _ask_bot_soften_for_shim(topic or "this")
    prompt = (
        "INSTRUCTION: This is a casual spoken conversation only. "
        "Do not call any function, do not look anything up, and do not report facts from a tool. "
        "Reply with plain speech only.\n\n"
        f"You are Holly, having a friendly British chat with {name}. "
        f"The subject is: {subject}.\n\n"
        f"So far:\n{transcript}\n\n"
        "Write Holly's next spoken line in first person as Holly speaking to "
        + name
        + ": one to three short, natural sentences that move the chat on. "
        "Do not repeat "
        + name
        + "'s last message, do not speak as "
        + name
        + ", and do not address yourself. "
        "No prefix, no quotation marks, no list, no stage directions."
    )
    chunks: list[str] = []
    error: list[BaseException] = []

    def worker() -> None:
        try:
            # No session id: keep this off Jon's main sam-tools session, and
            # base the shim's intent detector only on this one prompt.
            for event in _stream_chat_events(prompt, session_id=None):
                if event.get("type") == "token":
                    chunks.append(str(event.get("content") or ""))
        except BaseException as exc:  # noqa: BLE001 - turned into a fallback line
            error.append(exc)

    thread = threading.Thread(target=worker, daemon=True, name="holly-auto-followup")
    thread.start()
    thread.join(60)
    if thread.is_alive():
        logger.warning("Holly auto-chat follow-up timed out; using a fallback line.")
        return fallback
    if error:
        logger.warning("Holly auto-chat follow-up failed: %s", type(error[0]).__name__)
        return fallback
    line = _ask_bot_auto_clean_line("".join(chunks))
    last_other = ""
    for role, text in reversed(history):
        if role != "holly":
            last_other = text
            break
    if _ask_bot_auto_looks_like_tool(line) or len(line) < 8 or _ask_bot_auto_is_echo(line, last_other):
        return fallback
    if len(line) > 600:
        line = line[:600].rsplit(" ", 1)[0].rstrip(",;:") + "."
    return line


def _ask_bot_signoff_silent(bot: str, conv_id: str, session_id: str) -> None:
    """Best-effort goodbye after a client disconnect; do not yield to a closed stream."""
    signoff = _ask_bot_signoff_text(bot)
    try:
        _ask_bot_send_blocking(bot, signoff, conv_id)
    except Exception:  # noqa: BLE001
        logger.warning("Ask %s silent sign-off failed.", _ask_bot_display(bot))
    _ask_bot_set(session_id, bot, conv_id, clear=True)
    try:
        url, token_path = _ask_bot_endpoint(bot)
        token = _ask_bot_load_token(token_path)
        if token and conv_id:
            _ask_bot_http("DELETE", _ask_bot_poll_url(url, conv_id), None, 15.0, token)
    except Exception:  # noqa: BLE001
        pass



def _ask_bot_auto_events(bot: str, topic: str, turns: int, session_id: str, name: str):
    """Run a multi-turn Holly conversation with Sam, Tess or Helena, streaming each line."""

    def say(content: str):
        return {"type": "token", "content": content}

    def exchange(text: str, conv_id: str | None, ending: bool = False):
        status = _ask_bot_status_text(bot, ending=ending)
        return _ask_bot_exchange(bot, text, conv_id, status)

    _ask_bot_run_start(session_id, bot)
    conv_id: str | None = None
    signed_off = False
    history: list[tuple[str, str]] = []
    try:
        opening = _ask_bot_auto_opening(bot, topic)
        # First token clears Holly's 420 s UI hard cap before a long Tess warm-up.
        yield say(f"Holly: {opening}\n\n")
        history.append(("holly", opening))
        for turn in range(1, turns + 1):
            if _ask_bot_run_should_stop(session_id):
                break
            outgoing = history[-1][1] if history and history[-1][0] == "holly" else opening
            ok, reply, new_id = False, "", conv_id
            for kind, value in exchange(outgoing, conv_id):
                if kind == "status":
                    yield {"type": "thinking", "content": value}
                    continue
                ok, reply, new_id = value
            if new_id:
                conv_id = new_id
                _ask_bot_set(session_id, bot, new_id)
            if not ok:
                yield say(reply or f"{name} didn't reply, so I'll stop there.")
                if conv_id:
                    _ask_bot_signoff_silent(bot, conv_id, session_id)
                    signed_off = True
                return
            history.append((bot, reply))
            yield say(f"{name} says: {reply}\n\n")
            if turn >= turns or _ask_bot_run_should_stop(session_id):
                break
            yield {"type": "thinking", "content": f"Holly is writing a reply to {name}\u2026\n"}
            follow = _ask_bot_auto_followup(bot, topic, history, turn)
            history.append(("holly", follow))
            yield say(f"Holly: {follow}\n\n")
        if conv_id and not signed_off:
            signoff = _ask_bot_signoff_text(bot)
            yield say(f"Holly: {signoff}\n\n")
            ok, reply, _new = False, "", conv_id
            for kind, value in exchange(signoff, conv_id, ending=True):
                if kind == "status":
                    yield {"type": "thinking", "content": value}
                    continue
                ok, reply, _new = value
            _ask_bot_set(session_id, bot, conv_id, clear=True)
            try:
                url, token_path = _ask_bot_endpoint(bot)
                token = _ask_bot_load_token(token_path)
                if token:
                    _ask_bot_http("DELETE", _ask_bot_poll_url(url, conv_id), None, 15.0, token)
            except Exception:  # noqa: BLE001
                pass
            signed_off = True
            if ok:
                yield say(f"{name} says: {reply}\n\n")
            else:
                yield say(f"I said goodbye to {name}, but {_ask_bot_pronoun(bot)} didn't answer: {reply}\n\n")
    except GeneratorExit:
        if conv_id and not signed_off:
            _ask_bot_signoff_silent(bot, conv_id, session_id)
        raise
    finally:
        _ask_bot_run_clear(session_id)


def _ask_bot_rewrite_with_context(user: dict[str, Any] | None, bot: str, message: str, fallback: str) -> str:
    """Rewrite Jon's request as a self-contained question using his recent conversation."""
    history: list[dict[str, str]] = []
    try:
        user_id = str((user or {}).get("user_id") or "")
        saved = _get_user_session(user_id) if user_id else None
        for item in ((saved or {}).get("messages") or [])[-6:]:
            if isinstance(item, dict) and item.get("role") in {"user", "assistant"}:
                history.append({"role": item["role"], "content": str(item.get("content") or "")[:700]})
    except Exception as exc:
        logger.warning("Could not read context for Ask %s: %s", _ask_bot_display(bot), type(exc).__name__)
    try:
        base = OLLAMA_API_BASE.rstrip("/")
        if base.endswith("/v1"):
            base = base[:-3]
        payload = json.dumps({
            "target": bot,
            "message": _holly_totp_redact(message),
            "history": history,
        }).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if OLLAMA_BEARER_TOKEN:
            headers["Authorization"] = f"Bearer {OLLAMA_BEARER_TOKEN}"
        req = urllib_request.Request(
            _validate_outbound_http_url(base + "/v1/relay/rewrite"),
            data=payload, headers=headers, method="POST",
        )
        with urllib_request.urlopen(req, timeout=60) as response:  # nosec B310 - validated URL
            result = json.loads(response.read().decode("utf-8"))
        question = result.get("question") if isinstance(result, dict) else None
        if isinstance(question, str) and question.strip():
            return question.strip()
    except Exception as exc:
        logger.warning("Ask %s rewrite failed: %s", _ask_bot_display(bot), type(exc).__name__)
    if history:
        context = "; ".join(
            ("Jon: " if h["role"] == "user" else "Holly: ") + h["content"][:300] for h in history
        )
        return fallback + " Recent conversation for context: " + context
    return fallback


def _ask_bot_events(message: str, session_id: str, user: dict[str, Any] | None):
    """Return an event generator if this message is an Ask Sam, Ask Tess or Ask Helena request, else None."""
    snap = _ask_bot_session(session_id)
    request = _ask_bot_parse(
        message,
        snap.get("last"),
        bool(snap.get("sam")),
        bool(snap.get("tess")),
        bool(snap.get("helena")),
        snap.get("last_her"),
    )
    if request is None:
        return None
    if not request.get("bot") and request.get("action") not in {"stop"}:
        return None
    bot = request.get("bot")

    def say(content: str):
        return {"type": "token", "content": content}

    def gen():
        username = str((user or {}).get("username") or "").lower()
        target_bot = bot
        current = request
        name = _ask_bot_display(target_bot) if target_bot else "Tess"
        if not user:
            yield say(f"Please sign in to Holly first, then I can message {name} for you.")
            return
        if username not in ASK_SAM_ALLOWED_USERS:
            yield say(f"Sorry, messaging {name} isn't enabled for your account.")
            return
        if current["action"] == "stop":
            target = target_bot or ((snap.get("last") if snap.get("last") in {"sam", "tess", "helena"} else None))
            if _ask_bot_run_stop(session_id, target if target in {"sam", "tess", "helena"} else None):
                running = _ask_bot_run_get(session_id) or {}
                who = _ask_bot_display(running.get("bot") or target or "tess")
                yield say(f"I'll wrap this up after the current turn and say goodbye to {who}.")
                return
            # No live auto-chat; fall through to a normal sign-off if a conversation is open.
            current = {"bot": target or target_bot, "action": "end"}
            target_bot = current["bot"]
            name = _ask_bot_display(target_bot) if target_bot else name
            if not target_bot:
                yield say("There's no chat running to stop.")
                return
        if not _holly_totp_unlocked(username):
            yield say(f"Ask {name} is locked. " + _holly_totp_locked_message())
            return
        if current["action"] == "auto":
            topic = (current.get("topic") or "").strip()
            turns = _ask_bot_clamp_turns(int(current.get("turns") or ASK_BOT_AUTO_DEFAULT_TURNS))
            if not topic:
                yield say(f"What would you like me to chat with {name} about?")
                return
            for event in _ask_bot_auto_events(target_bot, topic, turns, session_id, name):
                yield event
            return
        chat = snap.get(target_bot) or {}
        conv_id = chat.get("conversation_id")
        if current["action"] == "end":
            running = _ask_bot_run_get(session_id)
            if running and running.get("bot") == target_bot and _ask_bot_run_stop(session_id, target_bot):
                yield say(f"I'll wrap this up after the current turn and say goodbye to {name}.")
                return
            if not conv_id:
                yield say(f"There's no open conversation with {name} to end.")
                return
            signoff = _ask_bot_signoff_text(target_bot)
            ok, reply, _new = False, "", conv_id
            for kind, value in _ask_bot_exchange(target_bot, signoff, conv_id, _ask_bot_status_text(target_bot, ending=True)):
                if kind == "status":
                    yield {"type": "thinking", "content": value}
                    continue
                ok, reply, _new = value
            _ask_bot_set(session_id, target_bot, conv_id, clear=True)
            try:
                url, token_path = _ask_bot_endpoint(target_bot)
                token = _ask_bot_load_token(token_path)
                if token:
                    _ask_bot_http("DELETE", _ask_bot_poll_url(url, conv_id), None, 15.0, token)
            except Exception:  # noqa: BLE001
                pass
            yield say(f"{name} says: {reply}" if ok else f"I said goodbye to {name}, but {_ask_bot_pronoun(target_bot)} didn't answer: {reply}")
            return
        if current.get("new"):
            conv_id = None
        text, _verbatim = _ask_bot_compose(target_bot, current["verb"], current["sep"], current["rest"], first_turn=not conv_id)
        if not text:
            yield say(f"What would you like me to say to {name}?")
            return
        if target_bot in {"tess", "helena"} and not _verbatim and (current.get("rest") or "").strip():
            yield {"type": "thinking", "content": f"Writing a question for {name}..." + chr(10)}
            text = _ask_bot_rewrite_with_context(user, target_bot, message, text)
        ok, reply, new_id = False, "", conv_id
        for kind, value in _ask_bot_exchange(target_bot, text, conv_id, _ask_bot_status_text(target_bot)):
            if kind == "status":
                yield {"type": "thinking", "content": value}
                continue
            ok, reply, new_id = value
        if new_id and (ok or new_id == conv_id):
            _ask_bot_set(session_id, target_bot, new_id)
        elif not ok and conv_id is None:
            logger.info("Ask %s: no conversation was opened.", name)
        yield say(f"{name} says: {reply}" if ok else reply)

    return gen()


def _ask_sam_events(message: str, session_id: str, user: dict[str, Any] | None):
    """Back-compatible name: routes Ask Sam and Ask Tess."""
    return _ask_bot_events(message, session_id, user)


# Pronoun/parse helpers kept under the old names so earlier unit snippets still import.
_ASK_SAM_LEAD = _ASK_BOT_LEAD
_ASK_SAM_START_RE = _ASK_BOT_START_RE
_ASK_SAM_FOLLOWUP_RE = _ASK_BOT_FOLLOWUP_RE
_ASK_SAM_END_RE = _ASK_BOT_END_RE
_ASK_SAM_NEW_RE = _ASK_BOT_NEW_RE


def _ask_sam_swap_pronouns(text: str) -> str:
    return _ask_bot_swap_pronouns(text, "sam")


def _ask_sam_compose(verb: str, sep: str, rest: str, first_turn: bool) -> tuple[str, bool]:
    return _ask_bot_compose("sam", verb, sep, rest, first_turn)


def _ask_sam_parse(message: str, active: bool) -> dict[str, Any] | None:
    request = _ask_bot_parse(message, "sam" if active else None, active, False)
    if request is None:
        return None
    if request.get("bot") != "sam":
        return None
    return {k: v for k, v in request.items() if k != "bot"}


def sse(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def _available_tool_specs() -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []
    for tool_name, plugin_id in sorted(PLUGIN_MANAGER.tool_registry.items()):
        runtime = PLUGIN_MANAGER.runtimes.get(plugin_id)
        tool_meta = ((getattr(getattr(runtime, "instance", None), "tools", None) or {}).get(tool_name) or {})
        specs.append(
            {
                "name": tool_name,
                "description": str(tool_meta.get("description") or "").strip(),
                "input_schema": tool_meta.get("input_schema") or {},
            }
        )
    return specs


def _tool_selection_prompt(tool_specs: list[dict[str, Any]], user_prompt: str) -> str:
    template = TOOL_SELECTION_PROMPT_PATH.read_text(encoding="utf-8")
    return template.format(
        tool_specs=json.dumps(tool_specs, ensure_ascii=False),
        user_prompt=user_prompt,
    )


def _parse_llm_tool_request(response_text: str) -> dict[str, Any] | None:
    text = (response_text or "").strip()
    if not text:
        return None

    decoder = json.JSONDecoder()
    candidates: list[str] = []

    fenced_blocks = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    candidates.extend(block.strip() for block in fenced_blocks if block.strip())

    for start_index, character in enumerate(text):
        if character != "{":
            continue
        try:
            payload, end_index = decoder.raw_decode(text[start_index:])
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            candidates.append(text[start_index : start_index + end_index].strip())

    alias_map = {
        "weather": "weather.get_current_weather",
        "get_current_weather": "weather.get_current_weather",
        "weather.get_weather": "weather.get_current_weather",
    }

    for candidate in candidates:
        try:
            payload = json.loads(candidate)
        except json.JSONDecodeError:
            continue

        if not isinstance(payload, dict):
            continue

        raw_tool_value = payload.get("tool")
        arguments = payload.get("arguments")
        if raw_tool_value is None:
            if isinstance(arguments, dict):
                return {"tool": None, "arguments": arguments}
            continue

        raw_tool_name = str(raw_tool_value or "").strip()
        if arguments is None and raw_tool_name:
            inferred_arguments = {key: value for key, value in payload.items() if key != "tool"}
            arguments = inferred_arguments if inferred_arguments else None
        if not raw_tool_name or not isinstance(arguments, dict):
            continue

        normalized_tool_name = alias_map.get(raw_tool_name.strip().lower(), raw_tool_name)
        return {"tool": normalized_tool_name, "arguments": arguments}

    return None


def _build_tool_result_prompt(
    user_prompt: str,
    tool_name: str,
    tool_arguments: dict[str, Any],
    tool_result: dict[str, Any],
) -> str:
    tool_payload = {
        "tool": tool_name,
        "arguments": tool_arguments,
        "result": tool_result,
    }
    template = TOOL_RESULT_PROMPT_PATH.read_text(encoding="utf-8")
    return template.format(
        user_prompt=user_prompt,
        tool_payload=json.dumps(tool_payload, ensure_ascii=False),
    )


@app.route("/stream", methods=["POST"])
def stream():
    client_key = _client_rate_limit_key()
    stream_limited, stream_retry_after = _check_rate_limit(
        "stream",
        client_key,
        RATE_LIMIT_STREAM_MAX,
        RATE_LIMIT_STREAM_WINDOW_SECONDS,
    )
    if stream_limited:
        return Response(
            sse(
                {
                    "type": "error",
                    "error": (
                        "Rate limit exceeded for streaming requests. "
                        f"Try again in about {stream_retry_after} seconds."
                    ),
                }
            ),
            status=429,
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    content_length = request.content_length or 0
    if content_length > MAX_STREAM_BODY_BYTES:
        return Response(
            sse({"type": "error", "error": "Request body is too large."}),
            status=413,
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    payload = request.get_json(silent=True) or {}
    user_message = payload.get("message")
    weather_coords = _parse_weather_coords(payload.get("weather"))
    review_request_trade_id = _sanitize_trade_id(payload.get("trade_id"))

    if not isinstance(user_message, str) or not user_message.strip():
        error_payload = {
            "type": "error",
            "error": "Invalid message: must be a non-empty string.",
        }
        return Response(
            sse(error_payload),
            status=400,
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    user_message = user_message.strip()
    request_session_id = _get_session_id()
    logger.info(
        "Incoming /stream request session debug: flask_session_id=%s has_cookie=%s remote_addr=%s has_trade_id=%s trade_id=%s message_len=%s",
        _short_session(request_session_id),
        bool(request.cookies.get(app.config.get("SESSION_COOKIE_NAME", "session"))),
        request.remote_addr,
        bool(review_request_trade_id),
        review_request_trade_id or "-",
        len(user_message),
    )
    if not _holly_totp_is_code_message(user_message):  # never store unlock codes in question history
        _append_question_history(session_id=request_session_id, question=user_message)

    if user_message == "/help":
        return Response(
            sse({"type": "token", "content": HELP_MESSAGE}) + sse({"type": "done"}),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    if user_message == "/models":
        try:
            models = _list_available_models()
        except Exception as exc:
            # Return a normal token/done response so the UI doesn't show a streaming failure.
            current_model = OPENCLAW_AGENT_MODEL if OLLAMA_BEARER_TOKEN else OLLAMA_MODEL
            fallback_candidates = [current_model]
            if OLLAMA_MODEL and OLLAMA_MODEL not in fallback_candidates:
                fallback_candidates.append(OLLAMA_MODEL)

            fallback_lines = "\n".join(f"- {model}" for model in fallback_candidates if model)
            fallback = (
                f"Current model: {current_model}\n"
                "Available models (fallback):\n"
                f"{fallback_lines}\n"
                f"(Could not fetch backend model catalog: {exc})"
            )
            return Response(
                sse({"type": "token", "content": fallback}) + sse({"type": "done"}),
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

        if models:
            model_lines = "\n".join(f"- {model}" for model in models)
            current_model = OPENCLAW_AGENT_MODEL if OLLAMA_BEARER_TOKEN else OLLAMA_MODEL
            content = (
                f"Current model: {current_model}\n"
                "Available models:\n"
                f"{model_lines}"
            )
        else:
            content = "No models were returned by the configured API endpoint."

        return Response(
            sse({"type": "token", "content": content}) + sse({"type": "done"}),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    if user_message == "/voice":
        try:
            configured_voice, voices = _list_available_tts_voices()
        except Exception as exc:
            configured_voice = _strip_wrapping_quotes(os.environ.get("QWEN_TTS_VOICE", ""))
            selected_voice = _current_tts_voice()
            configured_line = f"Configured voice: {configured_voice}\n" if configured_voice else ""
            selected_line = f"Selected session voice: {selected_voice}\n" if selected_voice else ""
            fallback = (
                f"{selected_line}"
                f"{configured_line}"
                "Unable to fetch available remote TTS voices.\n"
                f"Reason: {exc}"
            )
            return Response(
                sse({"type": "token", "content": fallback}) + sse({"type": "done"}),
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

        selected_voice = _current_tts_voice()
        configured_line = f"Configured voice: {configured_voice}\n" if configured_voice else ""
        selected_line = f"Selected session voice: {selected_voice}\n" if selected_voice else ""
        if voices:
            voice_lines = "\n".join(f"- {voice}" for voice in voices)
            content = f"{selected_line}{configured_line}Available remote TTS voices:\n{voice_lines}"
        else:
            content = f"{selected_line}{configured_line}The remote TTS service did not return any voices."

        return Response(
            sse({"type": "token", "content": content}) + sse({"type": "done"}),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    if user_message.startswith("/voice "):
        requested_voice = user_message[len("/voice "):].strip().lower()
        if not requested_voice:
            return Response(
                sse({"type": "error", "error": "Usage: /voice <name>"}),
                status=400,
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

        if requested_voice in {"default", "clear", "reset"}:
            _set_tts_voice(None)
            configured_voice = _strip_wrapping_quotes(os.environ.get("QWEN_TTS_VOICE", ""))
            reset_message = (
                f"Cleared session TTS voice selection. Using configured default '{configured_voice}'."
                if configured_voice
                else "Cleared session TTS voice selection."
            )
            return Response(
                sse({"type": "token", "content": reset_message}) + sse({"type": "done"}),
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

        try:
            configured_voice, voices = _list_available_tts_voices()
        except Exception as exc:
            return Response(
                sse({"type": "error", "error": f"Unable to fetch remote TTS voices before selecting one: {exc}"}),
                status=502,
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

        normalized_voices = {voice.lower(): voice for voice in voices}
        if requested_voice not in normalized_voices:
            choices = ", ".join(sorted(normalized_voices)[:12]) if normalized_voices else "none"
            return Response(
                sse({"type": "error", "error": f"Unknown TTS voice '{requested_voice}'. Available voices: {choices}"}),
                status=400,
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

        selected_voice = normalized_voices[requested_voice].lower()
        _set_tts_voice(selected_voice)
        configured_line = f" Configured default remains '{configured_voice}'." if configured_voice else ""
        return Response(
            sse({"type": "token", "content": f"Session TTS voice set to '{selected_voice}'.{configured_line}"})
            + sse({"type": "done"}),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    if user_message == "/clear":
        session_id = _get_session_id()
        with _vector_store_lock:
            _session_vector_store.pop(session_id, None)

        return Response(
            sse({"type": "token", "content": "Knowledge base cleared for this session."})
            + sse({"type": "done"}),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    if user_message == "/vectordb":
        stats = _vector_store_stats()
        session_lines = [
            f"- {_masked_session_suffix(sid)}: {count} chunks"
            for sid, count in sorted(
                stats["session_chunk_counts"].items(),
                key=lambda item: item[1],
                reverse=True,
            )
        ]
        sessions_summary = "\n".join(session_lines) if session_lines else "- none"

        return Response(
            sse(
                {
                    "type": "token",
                    "content": (
                        "Vector DB stats:\n"
                        f"- total chunks: {stats['total_chunks']}\n"
                        f"- open sessions: {stats['open_sessions']}\n"
                        "- sessions:\n"
                        f"{sessions_summary}"
                    ),
                }
            )
            + sse({"type": "done"}),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    session_id = request_session_id
    authenticated_user = _current_authenticated_user()
    stream_context = {
        "session_id": session_id,
        "remote_addr": request.remote_addr,
        "message": user_message,
        "plugin_notes": [],
        "user_id": authenticated_user["user_id"] if authenticated_user else None,
        "username": authenticated_user["username"] if authenticated_user else None,
        "role": authenticated_user["role"] if authenticated_user else None,
        "step_up_expires_at": _current_step_up_expires_at(),
        "trade_id": review_request_trade_id or None,
    }
    PLUGIN_MANAGER.dispatch_message(user_message, stream_context)

    if _is_weather_only_message(user_message):
        lat, lon = _resolved_weather_coords(weather_coords)
        try:
            weather = _lookup_forecast(lat, lon)
            content = weather["content"]
        except Exception:
            logger.exception("Weather lookup failed.")
            content = "I couldn't fetch the weather just now. Please try again in a moment."
        _remember_user_session(authenticated_user, user_message, content)
        return Response(
            sse({"type": "token", "content": content}) + sse({"type": "done"}),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    if user_message.startswith("/"):
        command_name, *command_args = user_message.split()
        plugin_results = PLUGIN_MANAGER.dispatch_command(command_name.lower(), command_args, stream_context)
        if plugin_results:
            command_payload = plugin_results[0] or {}
            command_content = command_payload.get("content") or f"Plugin handled {command_name}."
            if command_payload.get("deny"):
                return Response(
                    sse({"type": "error", "error": command_content}),
                    status=403,
                    mimetype="text/event-stream",
                    headers={
                        "Cache-Control": "no-cache",
                        "X-Accel-Buffering": "no",
                    },
                )
            return Response(
                sse({"type": "token", "content": command_content}) + sse({"type": "done"}),
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

    if user_message.startswith("/git"):
        logger.info("Handling /git locally for session=%s", _short_session(session_id))
        browser_session_request = _has_session_cookie()
        if browser_session_request:
            logger.info("Allowing /git to use browser session authentication before policy evaluation.")
            if not authenticated_user:
                logger.info("Rejecting /git because the browser session is not signed in.")
                return Response(
                    sse({"type": "error", "error": "Sign in with face verification before using /git."}),
                    status=401,
                    mimetype="text/event-stream",
                    headers={
                        "Cache-Control": "no-cache",
                        "X-Accel-Buffering": "no",
                    },
                )
        else:
            if not GIT_ENDPOINT_TOKEN:
                logger.info("Rejecting /git because GIT_ENDPOINT_TOKEN is not configured for API access.")
                return Response(
                    sse({"type": "error", "error": "The /git API is disabled because no server token is configured."}),
                    status=503,
                    mimetype="text/event-stream",
                    headers={
                        "Cache-Control": "no-cache",
                        "X-Accel-Buffering": "no",
                    },
                )

            provided_git_token = _extract_git_auth_token()
            if not provided_git_token or not secrets.compare_digest(provided_git_token, GIT_ENDPOINT_TOKEN):
                logger.info("Rejecting /git because API request authentication did not match server token.")
                return Response(
                    sse({"type": "error", "error": "Unauthorized"}),
                    status=401,
                    mimetype="text/event-stream",
                    headers={
                        "Cache-Control": "no-cache",
                        "X-Accel-Buffering": "no",
                    },
                )

        git_limited, git_retry_after = _check_rate_limit(
            "git",
            client_key,
            RATE_LIMIT_GIT_MAX,
            RATE_LIMIT_GIT_WINDOW_SECONDS,
        )
        if git_limited:
            logger.info("Rejecting /git because the request exceeded the git rate limit.")
            return Response(
                sse(
                    {
                        "type": "error",
                        "error": (
                            "Rate limit exceeded for /git requests. "
                            f"Try again in about {git_retry_after} seconds."
                        ),
                    }
                ),
                status=429,
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

        parts = user_message.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            return Response(
                sse({"type": "error", "error": "Usage: /git <repository-url>"}),
                status=400,
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

        repo_url = parts[1].strip()
        try:
            _validate_git_repo_url_format(repo_url)
        except ValueError as exc:
            logger.info("Rejecting /git because repository URL format validation failed: %s", exc)
            return Response(
                sse({"type": "error", "error": str(exc)}),
                status=400,
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

        before_results = PLUGIN_MANAGER.dispatch_before_response(stream_context)
        for result in before_results:
            if isinstance(result, dict) and result.get("deny"):
                logger.info("Rejecting /git due to policy deny: %s", result.get("reason_code") or "unknown_reason")
                return Response(
                    sse({"type": "error", "error": result.get("content") or "Request blocked by policy plugin."}),
                    status=403,
                    mimetype="text/event-stream",
                    headers={
                        "Cache-Control": "no-cache",
                        "X-Accel-Buffering": "no",
                    },
                )

        try:
            _validate_git_repo_url_network(repo_url)
        except ValueError as exc:
            logger.info("Rejecting /git because repository URL network validation failed: %s", exc)
            return Response(
                sse({"type": "error", "error": str(exc)}),
                status=400,
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )
        except RuntimeError as exc:
            logger.info("Rejecting /git because repository URL hostname resolution failed: %s", exc)
            return Response(
                sse({"type": "error", "error": str(exc)}),
                status=502,
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

        try:
            logger.info("Proceeding with local /git indexing for repo_url=%s session=%s", repo_url, _short_session(session_id))
            scanned_files, indexed_chunks = _index_git_repository(session_id, repo_url)
            return Response(
                sse(
                    {
                        "type": "token",
                        "content": (
                            f"Indexed repository '{repo_url}'. "
                            f"Scanned {scanned_files} files and stored {indexed_chunks} chunks for RAG queries."
                        ),
                    }
                )
                + sse({"type": "done"}),
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )
        except subprocess.TimeoutExpired:
            return Response(
                sse({"type": "error", "error": "Git clone timed out while fetching the repository."}),
                status=504,
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )
        except subprocess.CalledProcessError as exc:
            details = (exc.stderr or exc.stdout or str(exc)).strip()
            return Response(
                sse({"type": "error", "error": f"Git clone failed: {details}"}),
                status=400,
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )
        except (ValueError, RuntimeError) as exc:
            return Response(
                sse({"type": "error", "error": str(exc)}),
                status=400,
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

    if len(user_message) > MAX_MESSAGE_LENGTH:
        error_payload = {
            "type": "error",
            "error": f"Invalid message: exceeds max length ({MAX_MESSAGE_LENGTH} characters).",
        }
        return Response(
            sse(error_payload),
            status=400,
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    resumed_chat_messages = list(session.get("resumed_chat") or [])

    def generate():
        def events():
            response_chunks: list[str] = []
            ask_sam_events = _holly_totp_events(user_message, authenticated_user)
            if ask_sam_events is None:
                ask_sam_events = _ask_sam_events(user_message, session_id, authenticated_user)
            if ask_sam_events is not None:
                for ask_sam_event in ask_sam_events:
                    if ask_sam_event.get("type") == "token":
                        response_chunks.append(str(ask_sam_event.get("content") or ""))
                    yield ask_sam_event
                assistant_text = "".join(response_chunks)
                PLUGIN_MANAGER.dispatch_after_response(assistant_text, stream_context)
                _remember_user_session(authenticated_user, _holly_totp_redact(user_message), assistant_text, "")
                yield {"type": "done"}
                return
            context = _retrieve_context(session_id, user_message)

            final_prompt = user_message
            if context:
                final_prompt = (
                    "Use the provided context to answer the user's question. "
                    "If context is not relevant, respond normally.\n\n"
                    f"{context}\n\nUser question: {user_message}"
                )
            resumed_prefix = _resumed_chat_prefix(resumed_chat_messages)
            if resumed_prefix:
                final_prompt = f"{resumed_prefix}\n\n{final_prompt}"
            if review_request_trade_id:
                # Sam-tools forces review_trade only when the user text matches
                # analyse/review-this-trade phrases, and otherwise forces
                # get_trades_today if the word "trade" appears. Keep this prompt
                # to a single analyse trade_id=... line so the clicked/typed
                # trade is reviewed and today's book is not substituted.
                final_prompt = f"analyse trade_id={review_request_trade_id}"

            before_results = PLUGIN_MANAGER.dispatch_before_response(stream_context)
            for result in before_results:
                if not isinstance(result, dict):
                    continue
                if result.get("deny"):
                    denial_message = result.get("content") or "Request blocked by policy plugin."
                    yield sse({"type": "error", "error": denial_message})
                    return
                prompt_prefix = result.get("prompt_prefix")
                if prompt_prefix:
                    final_prompt = f"{prompt_prefix}\n\n{final_prompt}"

            tool_specs = _available_tool_specs()
            if tool_specs:
                first_pass_chunks = list(
                    _stream_chat_tokens(
                        _tool_selection_prompt(tool_specs, final_prompt),
                        session_id=session_id,
                        persona=False,
                    )
                )
                first_pass_text = "".join(first_pass_chunks).strip()
                tool_request = _parse_llm_tool_request(first_pass_text)
                if tool_request:
                    if tool_request["tool"] is None:
                        tool_request = None
                    else:
                        tool_name = tool_request["tool"]
                        tool_registered = tool_name in PLUGIN_MANAGER.tool_registry
                        tool_arguments = tool_request["arguments"] or {}
                        location = str(tool_arguments.get("location") or "").strip()
                        generic_location = location.lower() in {"", "here", "my location", "current", "nearby", "local", "me"}
                        if tool_name == "weather.get_current_weather" and generic_location:
                            lat, lon = _resolved_weather_coords(weather_coords)
                            try:
                                forecast = _lookup_forecast(lat, lon)
                                tool_result = {
                                    "ok": True,
                                    "tool_name": tool_name,
                                    "content": forecast["content"],
                                    "data": {"location": forecast["label"]},
                                }
                            except Exception:
                                logger.exception("Weather lookup failed.")
                                tool_result = {
                                    "ok": False,
                                    "tool_name": tool_name,
                                    "error": "Unable to fetch the weather right now.",
                                    "error_type": "ToolExecutionFailed",
                                }
                        else:
                            tool_result = PLUGIN_MANAGER.dispatch_tool(
                                tool_name,
                                tool_request["arguments"],
                                stream_context,
                            )
                        if tool_result is None:
                            error_message = (
                                f"Tool '{tool_name}' is unavailable."
                                if not tool_registered
                                else f"Tool '{tool_name}' failed to execute."
                            )
                            tool_result = {
                                "ok": False,
                                "tool_name": tool_name,
                                "error": error_message,
                                "error_type": "ToolUnavailable" if not tool_registered else "ToolExecutionFailed",
                            }

                        final_prompt = _build_tool_result_prompt(
                            user_message,
                            tool_name,
                            tool_request["arguments"],
                            tool_result,
                        )

            review_trade_id = ""
            for event in _stream_chat_events(final_prompt, session_id=session_id):
                event_type = str(event.get("type") or "")
                event_content = str(event.get("content") or "")
                if event_type == "token":
                    response_chunks.append(event_content)
                if event_type == "review":
                    review_trade_id = _sanitize_trade_id(event.get("trade_id")) or review_trade_id
                    yield event
                else:
                    yield {"type": event_type, "content": event_content}

            assistant_text = "".join(response_chunks)
            PLUGIN_MANAGER.dispatch_after_response(assistant_text, stream_context)
            _remember_user_session(authenticated_user, user_message, assistant_text, review_trade_id)
            yield {"type": "done"}

        try:
            for event in _iter_events_with_keepalives(events()):
                yield sse(event)
        except RuntimeError as exc:
            logger.warning("Gateway runtime error while generating stream response: %s", exc)
            user_error = "Unable to process request right now."
            if "timed out" in str(exc).lower():
                user_error = (
                    "Unable to process request right now. "
                    "The model request timed out; please try again."
                )
            yield sse({"type": "error", "error": user_error})
        except Exception:
            logger.exception("Unhandled error while generating stream response.")
            yield sse({"type": "error", "error": "Unable to process request right now."})

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


if __name__ == "__main__":
    debug = os.getenv("FLASK_DEBUG", "0") == "1"
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "5000"))
    if os.environ.get("WERKZEUG_RUN_MAIN") == "true" or not debug:
        _start_weather_alert_thread()
    app.run(debug=debug, threaded=True, host=host, port=port)
