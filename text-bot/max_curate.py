"""MAX messenger publisher for channel-curate (mirror of Telegram posts).

Posts curated text (+ optional image/video) to a Max channel via Bot API:
  POST https://platform-api2.max.ru/messages?chat_id=…
  Authorization: <access_token>  (no Bearer)

Footer uses the public Max channel URL (https://max.ru/channel_epoch_z), never a join invite.
Secrets only via env — never commit tokens.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import secrets
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

logger = logging.getLogger("ava-text-bot.max_curate")

_DEFAULT_API_BASE = "https://platform-api2.max.ru"
_DEFAULT_PUBLIC_LINK = "https://max.ru/channel_epoch_z"
_CERT_PATH = Path(__file__).resolve().parent / "certs" / "russian-trusted-root.pem"
_TEXT_LIMIT = 4000
_MAX_IMAGE_BYTES = 45_000_000
_MAX_VIDEO_BYTES = 240_000_000


def api_base() -> str:
    return (os.getenv("MAX_CURATE_API_BASE") or _DEFAULT_API_BASE).strip().rstrip("/")


def bot_token() -> str:
    return (os.getenv("MAX_CURATE_BOT_TOKEN") or "").strip()


def chat_id() -> str:
    return (os.getenv("MAX_CURATE_CHAT_ID") or "").strip()


def channel_link() -> str:
    """Public channel URL for footer — never a max.ru/join invite."""
    raw = (os.getenv("MAX_CURATE_CHANNEL_LINK") or "").strip()
    if not raw or "/join/" in raw:
        return _DEFAULT_PUBLIC_LINK
    return raw


def channel_title() -> str:
    return (
        os.getenv("MAX_CURATE_CHANNEL_TITLE")
        or os.getenv("TELEGRAM_CURATE_CHANNEL_TITLE")
        or "Заметки эпохи"
    ).strip()


def enabled() -> bool:
    flag = (os.getenv("MAX_CURATE_ENABLED") or "").strip().lower()
    if flag in {"0", "false", "no", "off"}:
        return False
    if not bot_token() or not chat_id():
        return False
    if flag in {"1", "true", "yes", "on"}:
        return True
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


def _platform_tls() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if _CERT_PATH.is_file():
        ctx.load_verify_locations(cafile=str(_CERT_PATH))
    return ctx


def _default_tls() -> ssl.SSLContext:
    return ssl.create_default_context()


def _html_escape(s: str) -> str:
    return (
        (s or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def signature_html() -> str:
    raw = (os.getenv("MAX_CURATE_SIGNATURE") or "").strip()
    if raw:
        return raw.replace("\\n", "\n")
    link = channel_link()
    name = channel_title()
    if not link:
        return f"\n\n📣 {_html_escape(name)}" if name else ""
    return f'\n\n📣 <a href="{_html_escape(link)}">{_html_escape(name)}</a>'


def _strip_epoch_footer(html: str) -> str:
    """Remove curate footer (📣 …) and join-invite leftovers; keep news body."""
    s = html or ""
    # Footer block we append (megaphone line ± link)
    s = re.sub(r"(?:\r?\n)*📣(?:\s|<)[\s\S]*$", "", s)
    s = re.sub(r"https?://(?:t\.me|telegram\.me)/\S+", "", s, flags=re.I)
    s = re.sub(r"https?://max\.ru/join/\S+", "", s, flags=re.I)
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    return s


def compose_max_html(telegram_html_or_text: str) -> str:
    """Keep Telegram-safe HTML for Max format=html; replace footer with public Max link.

    Empty body → empty string (never footer-only / join-invite posts).
    """
    # Lazy import: channel_curate imports this module
    from channel_curate import sanitize_telegram_html

    raw = (telegram_html_or_text or "").strip()
    if not raw:
        return ""
    if "<" in raw and ">" in raw:
        body = sanitize_telegram_html(raw)
    else:
        body = _html_escape(raw)
    body = _strip_epoch_footer(body)
    if not body:
        return ""
    if "📣" in body and channel_link() in body:
        return body[:_TEXT_LIMIT]
    return f"{body}{signature_html()}"[:_TEXT_LIMIT]


def compose_max_text(telegram_html_or_text: str) -> str:
    """Plain-text view of Max HTML (tests / logs); posting uses compose_max_html."""
    from channel_curate import strip_html_to_plain

    return strip_html_to_plain(compose_max_html(telegram_html_or_text))

def _api_json(
    method: str,
    *,
    http: str = "GET",
    params: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    token = bot_token()
    if not token:
        return {"ok": False, "error": "missing_token"}
    url = f"{api_base()}/{method.lstrip('/')}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = None
    headers = {"Authorization": token}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=http, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_platform_tls()) as resp:
            raw = resp.read().decode("utf-8") if resp.length != 0 else ""
            payload = json.loads(raw) if raw else {}
            if resp.status != 200:
                return {"ok": False, "status": resp.status, "detail": payload}
            return {"ok": True, "result": payload}
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8"))
        except Exception:
            detail = str(exc)
        return {"ok": False, "status": exc.code, "detail": detail}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}


def _multipart_form(file_field: str, filename: str, content: bytes, content_type: str) -> tuple[bytes, str]:
    boundary = "----CurateMax" + secrets.token_hex(12)
    disposition = (
        f'--{boundary}\r\n'
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode("utf-8")
    closing = f"\r\n--{boundary}--\r\n".encode("utf-8")
    return disposition + content + closing, f"multipart/form-data; boundary={boundary}"


def _extract_upload_token(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    tok = payload.get("token")
    if isinstance(tok, str) and tok.strip():
        return tok.strip()
    photos = payload.get("photos")
    if isinstance(photos, dict):
        # shapes: {photoIds: {token}}, {id: {token}}, or nested
        for v in photos.values():
            if isinstance(v, dict):
                t = v.get("token")
                if isinstance(t, str) and t.strip():
                    return t.strip()
            elif isinstance(v, str) and v.strip():
                return v.strip()
    return None


def upload_media(
    *,
    kind: str,
    data: bytes,
    filename: str,
    content_type: str,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """POST /uploads?type=… then multipart PUT/POST file to returned URL."""
    kind = "image" if kind in {"image", "photo"} else kind
    if kind not in {"image", "video", "audio", "file"}:
        return {"ok": False, "error": f"unsupported_kind:{kind}"}
    if not data:
        return {"ok": False, "error": "empty_bytes"}

    init = _api_json("uploads", http="POST", params={"type": kind}, timeout=30.0)
    if not init.get("ok"):
        return {"ok": False, "error": "upload_init_failed", "detail": init}
    info = init.get("result") if isinstance(init.get("result"), dict) else {}
    upload_url = str(info.get("url") or "").strip()
    # video/audio/file often return token at init; image may only after binary upload
    token_early = _extract_upload_token(info)
    if not upload_url:
        return {"ok": False, "error": "missing_upload_url", "detail": info}

    body, ctype = _multipart_form("data", filename, data, content_type)
    headers = {"Content-Type": ctype, "Authorization": bot_token()}
    req = urllib.request.Request(upload_url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_default_tls()) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            # image JSON token vs video XML <retval>1</retval>
            token = token_early
            if raw.strip().startswith("{"):
                try:
                    parsed = json.loads(raw)
                    token = _extract_upload_token(parsed) or token
                except Exception:
                    pass
            if not token:
                # some image endpoints nest differently
                m = re.search(r'"token"\s*:\s*"([^"]+)"', raw)
                if m:
                    token = m.group(1)
            if not token:
                return {"ok": False, "error": "missing_media_token", "raw": raw[:300], "init": info}
            # brief settle for server-side processing on larger files
            if kind == "video" and len(data) > 2_000_000:
                time.sleep(1.5)
            return {"ok": True, "token": token, "kind": kind}
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
        except Exception:
            detail = str(exc)
        return {"ok": False, "status": exc.code, "detail": detail, "init_token": token_early}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}


def send_message(
    *,
    text_html: str,
    attachments: list[dict[str, Any]] | None = None,
    timeout: float = 40.0,
) -> dict[str, Any]:
    cid = chat_id()
    if not bot_token() or not cid:
        return {"ok": False, "error": "missing_token_or_chat_id"}
    try:
        chat_id_int = int(cid)
    except ValueError:
        return {"ok": False, "error": "invalid_chat_id"}

    payload: dict[str, Any] = {"notify": True}
    text = (text_html or "").strip()
    if text:
        payload["text"] = text[:_TEXT_LIMIT]
        payload["format"] = "html"
    if attachments:
        payload["attachments"] = attachments
    if not text and not attachments:
        return {"ok": False, "error": "empty_message"}

    # Prefer query chat_id (official); body also fine
    result = _api_json(
        "messages",
        http="POST",
        params={"chat_id": chat_id_int},
        body=payload,
        timeout=timeout,
    )
    if result.get("ok"):
        data = result.get("result") if isinstance(result.get("result"), dict) else {}
        return {"ok": True, "message": data.get("message") if isinstance(data, dict) else data, "raw": data}
    return result


def send_text(text: str, *, timeout: float = 20.0) -> dict[str, Any]:
    """Compose curated HTML + public footer, then post."""
    return send_message(text_html=compose_max_html(text), timeout=timeout)


def _guess_filename(kind: str, content_type: str, file_path_hint: str = "") -> str:
    if file_path_hint:
        base = Path(file_path_hint).name
        if base:
            return base[:180]
    ext = mimetypes.guess_extension(content_type or "") or (".mp4" if kind == "video" else ".jpg")
    if ext == ".jpe":
        ext = ".jpg"
    return f"curate{ext}"


def mirror_curated_post(
    telegram_html_or_text: str,
    *,
    media: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Best-effort Max mirror after a successful Telegram publish.

    media items: {kind: image|video, data: bytes, content_type: str, filename?: str}
    """
    if not enabled():
        return {"ok": False, "skipped": True, "reason": "max_disabled"}

    text_html = compose_max_html(telegram_html_or_text)
    attachments: list[dict[str, Any]] = []
    media_errors: list[str] = []

    for item in media or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        if kind == "photo":
            kind = "image"
        data = item.get("data")
        if not isinstance(data, (bytes, bytearray)) or not data:
            continue
        data_b = bytes(data)
        if kind == "image" and len(data_b) > _MAX_IMAGE_BYTES:
            media_errors.append("image_too_large")
            continue
        if kind == "video" and len(data_b) > _MAX_VIDEO_BYTES:
            media_errors.append("video_too_large")
            continue
        if kind not in {"image", "video"}:
            media_errors.append(f"skip_kind:{kind}")
            continue
        ctype = str(item.get("content_type") or ("video/mp4" if kind == "video" else "image/jpeg"))
        filename = str(item.get("filename") or _guess_filename(kind, ctype, str(item.get("path") or "")))
        up = upload_media(kind=kind, data=data_b, filename=filename, content_type=ctype)
        if not up.get("ok"):
            logger.warning("max media upload failed kind=%s detail=%s", kind, up)
            media_errors.append(f"upload_{kind}_failed")
            continue
        attachments.append({"type": kind, "payload": {"token": up["token"]}})

    if not text_html and not attachments:
        return {"ok": False, "skipped": True, "reason": "empty_text_and_media", "media_errors": media_errors}

    # Max: avoid footer-only posts when body empty but we still have media — caption optional
    result = send_message(text_html=text_html, attachments=attachments or None)
    if result.get("ok"):
        logger.info(
            "max curate posted chat_id=%s attachments=%s",
            chat_id(),
            len(attachments),
        )
    else:
        logger.warning("max curate post failed: %s media_errors=%s", result, media_errors)
    if media_errors:
        result = dict(result)
        result["media_errors"] = media_errors
    return result
