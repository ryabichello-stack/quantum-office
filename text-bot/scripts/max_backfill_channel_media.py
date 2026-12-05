#!/usr/bin/env python3
"""Backfill Max mirror media for a Telegram channel message (large-file path).

Usage on C4B (/opt/channel-curate):

  PYTHONPATH=/opt/channel-curate \\
    /opt/channel-curate/venv/bin/python scripts/max_backfill_channel_media.py \\
    --message-id 814 [--text 'caption'] [--as-file]

Requires MAX_CURATE_* and TELEGRAM_API_ID/HASH (+ proxy) in env.
Never prints tokens.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

# Allow running from scripts/ with install root on PYTHONPATH
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
)
logger = logging.getLogger("max-backfill")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--message-id", type=int, required=True)
    parser.add_argument(
        "--chat",
        default=os.getenv("TELEGRAM_CURATE_CHANNEL_ID") or "@epoch_z",
        help="Telegram channel id/username",
    )
    parser.add_argument("--text", default="", help="Caption body (footer added)")
    parser.add_argument(
        "--as-file",
        action="store_true",
        help="Force Max attachment kind=file (default: auto by size/duration)",
    )
    args = parser.parse_args()

    import max_curate
    import tg_mtproto

    if not max_curate.enabled():
        logger.error("Max mirror disabled (MAX_CURATE_BOT_TOKEN / CHAT_ID)")
        return 2
    if not tg_mtproto.enabled():
        logger.error("MTProto disabled (TELEGRAM_API_ID / TELEGRAM_API_HASH)")
        return 2

    downloaded = tg_mtproto.download_channel_media(
        chat_id=args.chat,
        message_id=args.message_id,
        max_bytes=500_000_000,
    )
    if not downloaded:
        logger.error("download failed for %s/%s", args.chat, args.message_id)
        return 1
    data, mime, fname = downloaded
    kind = "file" if args.as_file or not mime.startswith("video/") else "video"
    media = [
        {
            "kind": kind,
            "data": data,
            "content_type": mime,
            "filename": fname or ("video.mp4" if kind == "video" else "file.bin"),
            "file_size": len(data),
        }
    ]
    # Prefer file for heavy clips even without --as-file (mirrors max_curate heuristic)
    if kind == "video":
        media[0]["duration"] = 0
    text = (args.text or "").strip()
    result = max_curate.mirror_curated_post(text, media=media)
    logger.info(
        "backfill ok=%s messages=%s media_errors=%s bytes=%s kind=%s",
        result.get("ok"),
        result.get("messages"),
        result.get("media_errors"),
        len(data),
        kind,
    )
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
