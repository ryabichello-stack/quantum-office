"""Optional MTProto (Telethon) downloads for channel-curate Max mirror.

Telegram Bot API `getFile` refuses files ≳20MB. When TELEGRAM_API_ID +
TELEGRAM_API_HASH are set, we download the same media via MTProto (bot token)
through the HTTP/SOCKS proxy C4B already uses for Telegram HTTPS.

Secrets stay in env — never log tokens or api_hash.
"""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger("ava-text-bot.tg_mtproto")

# Soft ceiling for a single Max mirror download (Max video cap is 240MB).
_DEFAULT_MAX_BYTES = 240_000_000


def enabled() -> bool:
    flag = (os.getenv("TELEGRAM_MTPROTO_ENABLED") or "").strip().lower()
    if flag in {"0", "false", "no", "off"}:
        return False
    if not api_id() or not api_hash():
        return False
    if flag in {"1", "true", "yes", "on"}:
        return True
    # Auto-enable when credentials exist (prod path).
    return True


def api_id() -> int | None:
    raw = (os.getenv("TELEGRAM_API_ID") or os.getenv("TG_API_ID") or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def api_hash() -> str:
    return (os.getenv("TELEGRAM_API_HASH") or os.getenv("TG_API_HASH") or "").strip()


def bot_token() -> str:
    return (
        os.getenv("TELEGRAM_CHANNEL_BOT_TOKEN")
        or os.getenv("TELEGRAM_BOT_TOKEN")
        or ""
    ).strip()


def session_path() -> str:
    raw = (os.getenv("TELEGRAM_MTPROTO_SESSION") or "").strip()
    if raw:
        return raw
    data = Path(os.getenv("DATA_DIR") or "/tmp")
    data.mkdir(parents=True, exist_ok=True)
    return str(data / "channel_curate_mtproto")


def _proxy_tuple() -> tuple[Any, ...] | None:
    """Telethon proxy from TELEGRAM_MTPROTO_PROXY or HTTPS_PROXY/HTTP_PROXY."""
    raw = (
        os.getenv("TELEGRAM_MTPROTO_PROXY")
        or os.getenv("HTTPS_PROXY")
        or os.getenv("https_proxy")
        or os.getenv("HTTP_PROXY")
        or os.getenv("http_proxy")
        or ""
    ).strip()
    if not raw:
        return None
    try:
        from python_socks import ProxyType
    except ImportError:
        logger.warning("python-socks missing — MTProto proxy disabled")
        return None
    u = urlparse(raw)
    host = u.hostname
    if not host:
        return None
    port = u.port or (443 if u.scheme == "https" else 80)
    scheme = (u.scheme or "http").lower()
    if scheme in {"socks5", "socks5h"}:
        ptype = ProxyType.SOCKS5
    elif scheme in {"socks4", "socks4a"}:
        ptype = ProxyType.SOCKS4
    else:
        ptype = ProxyType.HTTP
    if u.username:
        return (ptype, host, port, True, u.username, u.password or "")
    return (ptype, host, port)


def status() -> dict[str, Any]:
    return {
        "enabled": enabled(),
        "has_api_id": bool(api_id()),
        "has_api_hash": bool(api_hash()),
        "has_bot_token": bool(bot_token()),
        "has_proxy": _proxy_tuple() is not None,
        "session": session_path(),
    }


def _guess_mime(path: str, fallback: str = "application/octet-stream") -> str:
    low = (path or "").lower()
    if low.endswith((".mp4", ".m4v", ".mov")):
        return "video/mp4"
    if low.endswith(".webm"):
        return "video/webm"
    if low.endswith(".png"):
        return "image/png"
    if low.endswith(".webp"):
        return "image/webp"
    if low.endswith(".gif"):
        return "image/gif"
    if low.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if low.endswith((".mp3", ".m4a")):
        return "audio/mpeg"
    if low.endswith(".ogg"):
        return "audio/ogg"
    return fallback


async def _download_channel_message_async(
    *,
    chat_id: int | str,
    message_id: int,
    max_bytes: int,
) -> tuple[bytes, str, str] | None:
    try:
        from telethon import TelegramClient
    except ImportError:
        logger.warning("telethon not installed — cannot MTProto-download large media")
        return None

    aid = api_id()
    ah = api_hash()
    token = bot_token()
    if not aid or not ah or not token:
        return None

    proxy = _proxy_tuple()
    client = TelegramClient(
        session_path(),
        aid,
        ah,
        proxy=proxy,
        connection_retries=3,
        retry_delay=1,
    )
    tmp_path: Path | None = None
    try:
        await client.start(bot_token=token)
        msg = await client.get_messages(chat_id, ids=int(message_id))
        if not msg or not getattr(msg, "media", None):
            logger.warning(
                "mtproto: no media chat=%s msg=%s", chat_id, message_id
            )
            return None
        media = getattr(msg, "video", None) or getattr(msg, "document", None)
        size = int(getattr(media, "size", 0) or 0)
        if size and size > max_bytes:
            logger.warning(
                "mtproto: media too large size=%s max=%s chat=%s msg=%s",
                size,
                max_bytes,
                chat_id,
                message_id,
            )
            return None
        suffix = ".bin"
        fname = ""
        if getattr(msg, "video", None):
            suffix = ".mp4"
            fname = "video.mp4"
        elif getattr(msg, "document", None):
            for attr in getattr(msg.document, "attributes", []) or []:
                name = getattr(attr, "file_name", None)
                if name:
                    fname = str(name)
                    if "." in fname:
                        suffix = "." + fname.rsplit(".", 1)[-1]
                    break
        fd, raw_path = tempfile.mkstemp(prefix="curate_mtproto_", suffix=suffix)
        os.close(fd)
        tmp_path = Path(raw_path)
        await client.download_media(msg, file=str(tmp_path))
        data = tmp_path.read_bytes()
        if not data:
            return None
        if len(data) > max_bytes:
            logger.warning(
                "mtproto: downloaded bytes exceed max (%s > %s)",
                len(data),
                max_bytes,
            )
            return None
        mime = _guess_mime(fname or str(tmp_path), "video/mp4" if suffix == ".mp4" else "application/octet-stream")
        return data, mime, fname
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass


def download_channel_media(
    *,
    chat_id: int | str,
    message_id: int,
    max_bytes: int = _DEFAULT_MAX_BYTES,
) -> tuple[bytes, str, str] | None:
    """Download media from a channel message the bot can read.

    Returns (bytes, content_type, filename) or None.
    """
    if not enabled():
        return None
    if not chat_id or not message_id:
        return None
    try:
        return asyncio.run(
            _download_channel_message_async(
                chat_id=chat_id,
                message_id=int(message_id),
                max_bytes=max_bytes,
            )
        )
    except Exception:
        logger.exception(
            "mtproto download failed chat=%s msg=%s", chat_id, message_id
        )
        return None
