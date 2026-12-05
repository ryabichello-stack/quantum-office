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
_MAX_AUDIO_BYTES = 250_000_000
_MAX_FILE_BYTES = 500_000_000  # practical mirror cap (TG getFile is ~20MB anyway)
_VISUAL_KINDS = frozenset({"image", "video"})
_FILE_KINDS = frozenset({"file"})
_AUDIO_KINDS = frozenset({"audio"})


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
        message = data.get("message") if isinstance(data, dict) else data
        out: dict[str, Any] = {"ok": True, "message": message, "raw": data}
        mid = extract_message_mid(out)
        if mid:
            out["mid"] = mid
        return out
    return result


def send_text(text: str, *, timeout: float = 20.0) -> dict[str, Any]:
    """Compose curated HTML + public footer, then post."""
    return send_message(text_html=compose_max_html(text), timeout=timeout)


def extract_message_mid(result: dict[str, Any] | None) -> str | None:
    """Best-effort Max message id (`mid.…`) from send/edit/list payloads."""
    if not isinstance(result, dict):
        return None
    direct = result.get("mid")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()

    def _from_obj(obj: Any) -> str | None:
        if not isinstance(obj, dict):
            return None
        for key in ("mid", "message_id", "id"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        body = obj.get("body")
        if isinstance(body, dict):
            mid = body.get("mid") or body.get("message_id")
            if isinstance(mid, str) and mid.strip():
                return mid.strip()
        return None

    for key in ("message", "raw", "result"):
        mid = _from_obj(result.get(key))
        if mid:
            return mid
    return _from_obj(result)


def build_edit_payload(
    *,
    text_html: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
    replace_attachments: bool = False,
) -> dict[str, Any]:
    """Build PUT /messages body with Max attachment semantics.

    Max docs (PUT /messages):
      - attachments omitted or null → keep existing media
      - attachments=[] → DELETE all attachments

    Caption-only edits MUST omit the attachments key. Passing an empty list
    with replace_attachments=False is rejected so we never drop video/file by accident.
    """
    payload: dict[str, Any] = {"notify": True}
    if text_html is not None:
        text = (text_html or "").strip()
        payload["text"] = text[:_TEXT_LIMIT] if text else ""
        if text:
            payload["format"] = "html"

    if replace_attachments:
        if attachments is None:
            raise ValueError("replace_attachments requires an attachments list")
        payload["attachments"] = list(attachments)
    else:
        if attachments is not None:
            # Empty list is the media-drop footgun Denis hit via Max UI / naive PUT.
            if len(attachments) == 0:
                raise ValueError(
                    "refusing attachments=[] on caption edit — Max deletes all media; "
                    "omit attachments (keep) or pass replace_attachments=True with media"
                )
            raise ValueError(
                "attachments provided without replace_attachments=True; "
                "use edit_caption() for text-only or set replace_attachments=True"
            )
        # Critical: do not include "attachments" at all (null/omit = keep media).
    return payload


def edit_message(
    message_id: str,
    *,
    text_html: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
    replace_attachments: bool = False,
    timeout: float = 40.0,
) -> dict[str, Any]:
    """PUT /messages — edit a bot post. Caption-only never sends attachments."""
    mid = (message_id or "").strip()
    if not mid:
        return {"ok": False, "error": "missing_message_id"}
    if not bot_token():
        return {"ok": False, "error": "missing_token"}
    try:
        payload = build_edit_payload(
            text_html=text_html,
            attachments=attachments,
            replace_attachments=replace_attachments,
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    if "text" not in payload and "attachments" not in payload:
        return {"ok": False, "error": "empty_edit"}

    result = _api_json(
        "messages",
        http="PUT",
        params={"message_id": mid},
        body=payload,
        timeout=timeout,
    )
    if result.get("ok"):
        data = result.get("result") if isinstance(result.get("result"), dict) else {}
        # Max often returns {"success": true} without the message body
        success = True
        if isinstance(data, dict) and "success" in data:
            success = bool(data.get("success"))
        if not success:
            return {"ok": False, "status": 200, "detail": data, "mid": mid}
        out: dict[str, Any] = {"ok": True, "mid": mid, "raw": data, "kept_attachments": "attachments" not in payload}
        return out
    return result


def edit_caption(
    message_id: str,
    telegram_html_or_text: str,
    *,
    timeout: float = 40.0,
) -> dict[str, Any]:
    """Update caption/text only — never touches Max attachments (video/file stay).

    Prefer this over raw PUT. Sending attachments=[] deletes all media.
    """
    if not enabled():
        return {"ok": False, "skipped": True, "reason": "max_disabled"}
    text_html = compose_max_html(telegram_html_or_text)
    if not text_html:
        return {"ok": False, "error": "empty_caption"}
    return edit_message(message_id, text_html=text_html, timeout=timeout)


def edit_message_with_ready_retry(
    message_id: str,
    *,
    text_html: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
    replace_attachments: bool = False,
    attempts: int = 8,
    initial_delay: float = 2.0,
    max_delay: float = 20.0,
) -> dict[str, Any]:
    """PUT with retry when Max returns attachment.not.ready / not.processed."""
    delay = max(0.5, initial_delay)
    last: dict[str, Any] = {"ok": False, "error": "no_attempt"}
    for _ in range(max(1, attempts)):
        last = edit_message(
            message_id,
            text_html=text_html,
            attachments=attachments,
            replace_attachments=replace_attachments,
        )
        if last.get("ok"):
            return last
        if not _attachment_not_ready(last):
            return last
        time.sleep(delay)
        delay = min(delay * 1.6, max_delay)
    return last


def _guess_filename(kind: str, content_type: str, file_path_hint: str = "") -> str:
    if file_path_hint:
        base = Path(file_path_hint).name
        if base:
            return base[:180]
    ext = mimetypes.guess_extension(content_type or "") or (".mp4" if kind == "video" else ".jpg")
    if ext == ".jpe":
        ext = ".jpg"
    return f"curate{ext}"


def _normalize_media_kind(kind: str) -> str:
    k = (kind or "").strip().lower()
    if k in {"photo", "image"}:
        return "image"
    if k in {"video", "animation"}:
        return "video"
    if k in {"audio", "voice"}:
        return "audio"
    if k in {"document", "file"}:
        return "file"
    return k


def _upload_one(item: dict[str, Any]) -> dict[str, Any]:
    kind = _normalize_media_kind(str(item.get("kind") or ""))
    data = item.get("data")
    if not isinstance(data, (bytes, bytearray)) or not data:
        return {"ok": False, "error": "empty_bytes"}
    data_b = bytes(data)
    limits = {
        "image": _MAX_IMAGE_BYTES,
        "video": _MAX_VIDEO_BYTES,
        "audio": _MAX_AUDIO_BYTES,
        "file": _MAX_FILE_BYTES,
    }
    if kind not in limits:
        return {"ok": False, "error": f"skip_kind:{kind}"}
    if len(data_b) > limits[kind]:
        return {"ok": False, "error": f"{kind}_too_large"}
    defaults = {
        "image": "image/jpeg",
        "video": "video/mp4",
        "audio": "audio/mpeg",
        "file": "application/octet-stream",
    }
    ctype = str(item.get("content_type") or defaults[kind])
    filename = str(
        item.get("filename") or _guess_filename(kind, ctype, str(item.get("path") or ""))
    )
    up = upload_media(kind=kind, data=data_b, filename=filename, content_type=ctype)
    if not up.get("ok"):
        return up
    # Max may need a short settle after binary upload (attachment.not.ready)
    if kind in {"video", "file", "audio"} and len(data_b) > 500_000:
        time.sleep(1.0)
    return {"ok": True, "attachment": {"type": kind, "payload": {"token": up["token"]}}, "kind": kind}


def _attachment_not_ready(result: dict[str, Any]) -> bool:
    blob = json.dumps(result, ensure_ascii=False) if isinstance(result, dict) else str(result)
    return "attachment.not.ready" in blob or "not.processed" in blob


def _send_with_ready_retry(
    *,
    text_html: str,
    attachments: list[dict[str, Any]] | None,
    attempts: int = 6,
    initial_delay: float = 1.0,
    max_delay: float = 12.0,
) -> dict[str, Any]:
    delay = max(0.5, initial_delay)
    last: dict[str, Any] = {"ok": False, "error": "no_attempt"}
    for _ in range(max(1, attempts)):
        last = send_message(text_html=text_html, attachments=attachments)
        if last.get("ok"):
            return last
        if not _attachment_not_ready(last):
            return last
        time.sleep(delay)
        delay = min(delay * 1.6, max_delay)
    return last


def _prefer_file_for_video(item: dict[str, Any]) -> bool:
    """Long/heavy clips often never leave Max `video.not.processed` — post as file."""
    data = item.get("data")
    size = len(data) if isinstance(data, (bytes, bytearray)) else int(item.get("file_size") or 0)
    duration = int(item.get("duration") or 0)
    # Empirically: ~33min/73MB never processed as video; short clips (~3MB) OK.
    if size >= 40_000_000:
        return True
    if duration >= 600:  # 10+ minutes
        return True
    return False


def _upload_video_or_file(item: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Upload as Max video, or as `file` when size/duration make video processing unreliable."""
    notes: list[str] = []
    if _prefer_file_for_video(item):
        data = item.get("data")
        size_hint = (
            len(data)
            if isinstance(data, (bytes, bytearray))
            else item.get("file_size")
        )
        logger.info(
            "max video → file (size=%s duration=%s)",
            size_hint,
            item.get("duration"),
        )
        as_file = dict(item)
        as_file["kind"] = "file"
        notes.append("video_as_file:size_or_duration")
        return _upload_one(as_file), notes
    return _upload_one(item), notes


def mirror_curated_post(
    telegram_html_or_text: str,
    *,
    media: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Best-effort Max mirror after a successful Telegram publish.

    media items: {kind: image|video|audio|file, data: bytes, content_type, filename?}

    Max rules: image+video may share one message (≤12). `file` cannot mix with
    image/video — sent as follow-up message(s). Audio goes with the visual/text
    message when possible, else its own message.
    """
    if not enabled():
        return {"ok": False, "skipped": True, "reason": "max_disabled"}

    text_html = compose_max_html(telegram_html_or_text)
    media_errors: list[str] = []
    visual: list[dict[str, Any]] = []
    audios: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []

    for item in media or []:
        if not isinstance(item, dict):
            continue
        kind = _normalize_media_kind(str(item.get("kind") or ""))
        if kind == "video":
            up, notes = _upload_video_or_file(item)
            media_errors.extend(notes)
        else:
            up = _upload_one(item)
        if not up.get("ok"):
            err = str(up.get("error") or "upload_failed")
            logger.warning("max media upload failed: %s detail=%s", err, up)
            media_errors.append(
                err
                if err.startswith(("skip_", "image_", "video_", "audio_", "file_"))
                else f"upload_{kind or 'x'}_failed"
            )
            continue
        att = up["attachment"]
        up_kind = up["kind"]
        if up_kind in _VISUAL_KINDS:
            visual.append(att)
        elif up_kind in _AUDIO_KINDS:
            audios.append(att)
        elif up_kind in _FILE_KINDS:
            files.append(att)

    # Cap visuals at Max's 12 attachments per message
    if len(visual) > 12:
        media_errors.append(f"visual_truncated:{len(visual) - 12}")
        visual = visual[:12]

    primary_atts = list(visual)
    if audios and len(primary_atts) < 12:
        primary_atts.append(audios.pop(0))

    if not text_html and not primary_atts and not files and not audios:
        return {
            "ok": False,
            "skipped": True,
            "reason": "empty_text_and_media",
            "media_errors": media_errors,
        }

    results: list[dict[str, Any]] = []

    # File-only posts: Max forbids mixing file with image/video — put caption on first file.
    if files and not primary_atts:
        first, *rest = files
        results.append(
            _send_with_ready_retry(
                text_html=text_html,
                attachments=[first],
                attempts=8,
                initial_delay=2.0,
            )
        )
        for att in rest:
            results.append(_send_with_ready_retry(text_html="", attachments=[att]))
        for att in audios:
            results.append(_send_with_ready_retry(text_html="", attachments=[att]))
    else:
        if text_html or primary_atts:
            results.append(
                _send_with_ready_retry(
                    text_html=text_html,
                    attachments=primary_atts or None,
                )
            )
        for att in audios:
            results.append(_send_with_ready_retry(text_html="", attachments=[att]))
        for att in files:
            results.append(
                _send_with_ready_retry(
                    text_html="",
                    attachments=[att],
                    attempts=8,
                    initial_delay=2.0,
                )
            )

    ok_any = any(r.get("ok") for r in results)
    mids = [mid for mid in (extract_message_mid(r) for r in results if r.get("ok")) if mid]
    result: dict[str, Any] = {
        "ok": ok_any,
        "messages": len([r for r in results if r.get("ok")]),
        "parts": results,
        "mids": mids,
    }
    if mids:
        result["mid"] = mids[0]
    if not ok_any and results:
        result["detail"] = results[0]
    if media_errors:
        result["media_errors"] = media_errors
    if ok_any:
        logger.info(
            "max curate posted chat_id=%s parts=%s visual=%s files=%s mids=%s",
            chat_id(),
            result["messages"],
            len(visual),
            len(files),
            mids,
        )
    else:
        logger.warning("max curate post failed: %s media_errors=%s", result, media_errors)
    return result
