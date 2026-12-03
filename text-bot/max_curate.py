"""MAX messenger publisher for channel-curate (mirror of Telegram posts).

Posts curated text to a Max channel via Bot API:
  POST https://platform-api2.max.ru/messages?chat_id=…
  Authorization: <access_token>  (no Bearer)

Secrets only via env — never commit tokens.
Requires Russian Trusted Root CA for verified TLS (see certs/).
"""

from __future__ import annotations

import json
import logging
import os
import re
import ssl
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

logger = logging.getLogger("ava-text-bot.max_curate")

_DEFAULT_API_BASE = "https://platform-api2.max.ru"
_CERT_PATH = Path(__file__).resolve().parent / "certs" / "russian-trusted-root.pem"
_TEXT_LIMIT = 4000


def api_base() -> str:
    return (os.getenv("MAX_CURATE_API_BASE") or _DEFAULT_API_BASE).strip().rstrip("/")


def bot_token() -> str:
    return (os.getenv("MAX_CURATE_BOT_TOKEN") or "").strip()


def chat_id() -> str:
    return (os.getenv("MAX_CURATE_CHAT_ID") or "").strip()


def channel_link() -> str:
    return (os.getenv("MAX_CURATE_CHANNEL_LINK") or "").strip()


def channel_title() -> str:
    return (os.getenv("MAX_CURATE_CHANNEL_TITLE") or os.getenv("TELEGRAM_CURATE_CHANNEL_TITLE") or "Заметки эпохи").strip()


def enabled() -> bool:
    """On when token+chat_id present, unless MAX_CURATE_ENABLED explicitly off."""
    flag = (os.getenv("MAX_CURATE_ENABLED") or "").strip().lower()
    if flag in {"0", "false", "no", "off"}:
        return False
    if not bot_token() or not chat_id():
        return False
    if flag in {"1", "true", "yes", "on"}:
        return True
    # Auto-enable once credentials are present (explicit false still wins above).
    return True


def status() -> dict[str, Any]:
    return {
        "enabled": enabled(),
        "chat_id": chat_id() or None,
        "channel_link": channel_link() or None,
        "channel_title": channel_title(),
        "api_base": api_base(),
        "has_token": bool(bot_token()),
    }


def _tls_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if _CERT_PATH.is_file():
        ctx.load_verify_locations(cafile=str(_CERT_PATH))
    return ctx


def signature() -> str:
    raw = (os.getenv("MAX_CURATE_SIGNATURE") or "").strip()
    if raw:
        return raw.replace("\\n", "\n")
    link = channel_link()
    name = channel_title()
    if not link:
        return f"\n\n📣 {name}" if name else ""
    return f"\n\n📣 {name}\n{link}"


def compose_max_text(telegram_html_or_text: str) -> str:
    """Plain text for Max: drop TG HTML/footer, append Max channel footer."""
    # Local import avoids circular import at module load for tests that only touch Max helpers.
    from channel_curate import strip_html_to_plain

    plain = strip_html_to_plain(telegram_html_or_text or "")
    # Drop Telegram epoch footer / t.me links so Max gets its own CTA.
    plain = re.sub(r"\n*📣\s*[^\n]*", "", plain)
    plain = re.sub(r"https?://t\.me/\S+", "", plain)
    plain = re.sub(r"\n{3,}", "\n\n", plain).strip()
    sig = signature()
    if not plain:
        out = sig.lstrip("\n")
    elif "📣" in plain or (channel_link() and channel_link() in plain):
        out = plain
    else:
        out = f"{plain}{sig}"
    return out[:_TEXT_LIMIT]


def send_text(text: str, *, timeout: float = 20.0) -> dict[str, Any]:
    """POST /messages?chat_id=… with Authorization header."""
    token = bot_token()
    cid = chat_id()
    if not token or not cid:
        return {"ok": False, "error": "missing_token_or_chat_id"}
    try:
        chat_id_int = int(cid)
    except ValueError:
        return {"ok": False, "error": "invalid_chat_id"}

    body = json.dumps({"text": (text or "")[:_TEXT_LIMIT]}, ensure_ascii=False).encode("utf-8")
    url = f"{api_base()}/messages?chat_id={chat_id_int}"
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": token,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_tls_context()) as resp:
            raw = resp.read().decode("utf-8")
            data = json.loads(raw) if raw else {}
            if resp.status != 200:
                return {"ok": False, "status": resp.status, "detail": data}
            return {"ok": True, "message": data.get("message") if isinstance(data, dict) else data, "raw": data}
    except urllib.error.HTTPError as exc:
        detail: Any
        try:
            detail = json.loads(exc.read().decode("utf-8"))
        except Exception:
            detail = str(exc)
        return {"ok": False, "status": exc.code, "detail": detail}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}


def mirror_curated_post(telegram_html_or_text: str) -> dict[str, Any]:
    """Best-effort Max mirror after a successful Telegram publish.

    Text-first: Max gets the curated caption/body (+ Max footer). Media binary
    upload is not mirrored in v1 (Telegram still carries photos/videos).
    """
    if not enabled():
        return {"ok": False, "skipped": True, "reason": "max_disabled"}
    text = compose_max_text(telegram_html_or_text)
    if not text.strip():
        return {"ok": False, "skipped": True, "reason": "empty_text"}
    result = send_text(text)
    if result.get("ok"):
        logger.info("max curate posted chat_id=%s", chat_id())
    else:
        logger.warning("max curate post failed: %s", result)
    return result
