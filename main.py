from flask import Flask, render_template, request, Response, jsonify, session, make_response
from ollama import Client
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import subprocess  # nosec B404 - subprocess is required for git clone; calls are constrained and validated.
import tempfile
import threading
import time
import ipaddress
import re
import socket
from urllib.parse import urlparse
from urllib import request as urllib_request
from urllib import error as urllib_error
from typing import Any

from werkzeug.middleware.proxy_fix import ProxyFix
from math import sqrt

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
    raw = os.environ.get("CHAT_REQUEST_TIMEOUT_SECONDS", str(minimum_timeout)).strip()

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
}
RATE_LIMIT_STREAM_MAX = int(os.environ.get("RATE_LIMIT_STREAM_MAX", "30"))
RATE_LIMIT_STREAM_WINDOW_SECONDS = int(os.environ.get("RATE_LIMIT_STREAM_WINDOW_SECONDS", "60"))
RATE_LIMIT_UPLOAD_MAX = int(os.environ.get("RATE_LIMIT_UPLOAD_MAX", "10"))
RATE_LIMIT_UPLOAD_WINDOW_SECONDS = int(os.environ.get("RATE_LIMIT_UPLOAD_WINDOW_SECONDS", "60"))
RATE_LIMIT_GIT_MAX = int(os.environ.get("RATE_LIMIT_GIT_MAX", "3"))
RATE_LIMIT_GIT_WINDOW_SECONDS = int(os.environ.get("RATE_LIMIT_GIT_WINDOW_SECONDS", "600"))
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
        for key in ("auth_user_id", "auth_username", "auth_display_name", "auth_role", "auth_has_password", "auth_expires_at", "step_up_expires_at"):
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


def _set_authenticated_user(user: dict[str, Any]) -> None:
    expires_at = _current_epoch_seconds() + AUTH_SESSION_TTL_SECONDS
    session["auth_user_id"] = user["user_id"]
    session["auth_username"] = user["username"]
    session["auth_display_name"] = user["display_name"]
    session["auth_role"] = user["role"]
    session["auth_has_password"] = bool(user.get("has_password", False))
    session["auth_expires_at"] = expires_at
    session["step_up_expires_at"] = 0


def _set_step_up_verified() -> int:
    expires_at = _current_epoch_seconds() + STEP_UP_TTL_SECONDS
    session["step_up_expires_at"] = expires_at
    return expires_at


def _clear_authenticated_user() -> None:
    for key in ("auth_user_id", "auth_username", "auth_display_name", "auth_role", "auth_has_password", "auth_expires_at", "step_up_expires_at"):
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
    }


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
    response.headers["Permissions-Policy"] = "camera=(self), microphone=(self), geolocation=()"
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
        )
    )
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.route("/auth-status", methods=["GET"])
def auth_status():
    return jsonify(_auth_status_payload()), 200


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

    _set_authenticated_user(user)
    return jsonify({"ok": True, "auth": _auth_status_payload()}), 200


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
                        _set_authenticated_user(target_user)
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
                payload[key] = _apply_speech_pronunciations(value.strip())
        fallback_text = str(
            payload.get("text")
            or payload.get("input")
            or payload.get("message")
            or ""
        ).strip()
        selected_voice = _current_tts_voice()
        if selected_voice and not payload.get("voice") and not payload.get("speaker"):
            payload["voice"] = selected_voice

    stream_mode_requested = request.args.get("stream") == "1"

    if stream_mode_requested and isinstance(payload, dict):
        stream_text = str(
            payload.get("text")
            or payload.get("input")
            or payload.get("message")
            or ""
        ).strip()
        if stream_text:
            payload["text"] = _prepare_text_for_streamed_tts(stream_text)

    if TTS_MODE == "qwen3":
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

    req = urllib_request.Request(
        safe_url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )

    last_busy_body = ""
    for attempt in range(1, TTS_BUSY_RETRY_ATTEMPTS + 1):
        try:
            upstream = urllib_request.urlopen(req, timeout=TTS_UPSTREAM_TOTAL_TIMEOUT_SECONDS)  # nosec B310 - URL is validated by _validate_outbound_http_url.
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
        "Incoming /stream request session debug: flask_session_id=%s has_cookie=%s remote_addr=%s",
        _short_session(request_session_id),
        bool(request.cookies.get(app.config.get("SESSION_COOKIE_NAME", "session"))),
        request.remote_addr,
    )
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
    }
    PLUGIN_MANAGER.dispatch_message(user_message, stream_context)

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

    def generate():
        response_chunks: list[str] = []
        try:
            context = _retrieve_context(session_id, user_message)

            final_prompt = user_message
            if context:
                final_prompt = (
                    "Use the provided context to answer the user's question. "
                    "If context is not relevant, respond normally.\n\n"
                    f"{context}\n\nUser question: {user_message}"
                )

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

            for event in _stream_chat_events(final_prompt, session_id=session_id):
                event_type = str(event.get("type") or "")
                event_content = str(event.get("content") or "")
                if event_type == "token":
                    response_chunks.append(event_content)
                yield sse({"type": event_type, "content": event_content})

            PLUGIN_MANAGER.dispatch_after_response("".join(response_chunks), stream_context)
            yield sse({"type": "done"})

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
    app.run(debug=debug, threaded=True, host=host, port=port)
