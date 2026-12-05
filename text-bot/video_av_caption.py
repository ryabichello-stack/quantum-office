"""Cheap A/V evidence for channel-curate video captions.

Path (Hermes stack / OpenAI-compatible, same OPENAI_API_KEY as rewrite):
  1. ffmpeg: sample a few JPEG frames (no full re-encode watch)
  2. ffmpeg: cut a short mono audio slice → Whisper transcript
  3. one multimodal chat call (gpt-6 family) with frames + transcript

Not a Hermes run/agent turn — just the same model creds Hermes already uses.
"""

from __future__ import annotations

import base64
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger("ava-text-bot.video_av_caption")

_SILENCE_HALLUCINATION_MARKERS = (
    "редактор субтитров",
    "корректор а.",
    "синецкая",
    "thank you for watching",
    "thanks for watching",
    "thanks for listening",
    "subscribe to",
    "www.youtube.com",
    "amara.org",
)


def enabled() -> bool:
    flag = (os.getenv("TELEGRAM_CURATE_AV_CAPTION") or "true").strip().lower()
    return flag not in {"0", "false", "no", "off"}


def ffmpeg_bin() -> str:
    return (os.getenv("TELEGRAM_CURATE_FFMPEG") or "ffmpeg").strip() or "ffmpeg"


def ffprobe_bin() -> str:
    return (os.getenv("TELEGRAM_CURATE_FFPROBE") or "ffprobe").strip() or "ffprobe"


def max_audio_seconds() -> float:
    try:
        return max(10.0, min(120.0, float(os.getenv("TELEGRAM_CURATE_AV_AUDIO_S") or "60")))
    except ValueError:
        return 60.0


def frame_count() -> int:
    try:
        return max(1, min(6, int(os.getenv("TELEGRAM_CURATE_AV_FRAMES") or "3")))
    except ValueError:
        return 3


def max_video_bytes() -> int:
    try:
        mb = float(os.getenv("TELEGRAM_CURATE_AV_MAX_VIDEO_MB") or "120")
    except ValueError:
        mb = 120.0
    return int(max(5.0, min(240.0, mb)) * 1_000_000)


def whisper_model() -> str:
    return (os.getenv("TELEGRAM_CURATE_WHISPER_MODEL") or "whisper-1").strip() or "whisper-1"


def whisper_language() -> str | None:
    """Optional Whisper language hint. Empty / `auto` → let Whisper detect."""
    raw = (os.getenv("TELEGRAM_CURATE_WHISPER_LANG") or "").strip().lower()
    if not raw or raw in {"auto", "detect", "-"}:
        return None
    return raw[:16]


def tools_available() -> bool:
    return bool(shutil.which(ffmpeg_bin()) and shutil.which(ffprobe_bin()))


def status() -> dict[str, Any]:
    return {
        "enabled": enabled(),
        "ffmpeg": tools_available(),
        "audio_s": max_audio_seconds(),
        "frames": frame_count(),
        "max_video_mb": round(max_video_bytes() / 1_000_000, 1),
        "whisper_model": whisper_model(),
        "whisper_lang": whisper_language() or "auto",
    }


def _looks_like_silence_hallucination(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in _SILENCE_HALLUCINATION_MARKERS)


def probe_duration_seconds(video_path: Path) -> float | None:
    try:
        out = subprocess.run(
            [
                ffprobe_bin(),
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if out.returncode != 0:
            return None
        val = float((out.stdout or "").strip() or "0")
        return val if val > 0 else None
    except Exception:
        logger.exception("ffprobe duration failed")
        return None


def _frame_timestamps(duration: float | None, n: int) -> list[float]:
    """Spread frames across the full clip (start / mid / end) so payoff scenes count.

    Long clips still get cheap seeks (`-ss` before `-i`); we deliberately do NOT
    confine sampling to the first ~3 minutes — that produced thumb-like captions
    that ignored what the video was actually about.
    """
    n = max(1, n)
    if not duration or duration <= 1.5:
        return [0.3]
    if n == 1:
        return [max(0.2, min(duration - 0.3, duration * 0.2))]
    # Classic thirds: early / middle / late (or evenly for other n).
    if n == 3:
        fracs = (0.08, 0.50, 0.88)
    else:
        fracs = tuple((i + 1) / (n + 1) for i in range(n))
    # Avoid exact 0 / EOF (black frames / encoder flush).
    return [max(0.2, min(duration - 0.4, duration * f)) for f in fracs]


def extract_jpeg_frames(
    video_path: Path,
    *,
    duration: float | None = None,
    count: int | None = None,
) -> list[bytes]:
    """Seek-extract small JPEGs (scale≤512). No full re-encode of the video."""
    n = frame_count() if count is None else count
    dur = duration if duration is not None else probe_duration_seconds(video_path)
    stamps = _frame_timestamps(dur, n)
    frames: list[bytes] = []
    with tempfile.TemporaryDirectory(prefix="curate_av_frames_") as tmp:
        tmp_dir = Path(tmp)
        for i, ts in enumerate(stamps):
            out = tmp_dir / f"f{i}.jpg"
            cmd = [
                ffmpeg_bin(),
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{ts:.2f}",
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                "-vf",
                "scale='min(512,iw)':-2",
                "-q:v",
                "5",
                "-y",
                str(out),
            ]
            try:
                proc = subprocess.run(cmd, check=False, capture_output=True, timeout=45)
            except Exception:
                logger.exception("ffmpeg frame extract failed at t=%.2f", ts)
                continue
            if proc.returncode != 0 or not out.is_file():
                logger.warning(
                    "ffmpeg frame fail t=%.2f rc=%s err=%s",
                    ts,
                    proc.returncode,
                    (proc.stderr or b"")[:200],
                )
                continue
            data = out.read_bytes()
            if data:
                frames.append(data)
    return frames


def extract_audio_slice(
    video_path: Path,
    *,
    max_seconds: float | None = None,
) -> bytes | None:
    """Mono 16kHz mp3 from the start — cheap Whisper input, no full remux watch."""
    secs = max_audio_seconds() if max_seconds is None else max_seconds
    with tempfile.TemporaryDirectory(prefix="curate_av_audio_") as tmp:
        out = Path(tmp) / "slice.mp3"
        cmd = [
            ffmpeg_bin(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(video_path),
            "-t",
            f"{secs:.1f}",
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "32k",
            "-y",
            str(out),
        ]
        try:
            proc = subprocess.run(cmd, check=False, capture_output=True, timeout=90)
        except Exception:
            logger.exception("ffmpeg audio extract failed")
            return None
        if proc.returncode != 0 or not out.is_file():
            logger.warning(
                "ffmpeg audio fail rc=%s err=%s",
                proc.returncode,
                (proc.stderr or b"")[:200],
            )
            return None
        data = out.read_bytes()
        # Tiny / near-empty → treat as no audio
        if len(data) < 800:
            return None
        return data


def transcribe_audio(
    audio_bytes: bytes,
    *,
    openai_api_key: str,
    filename: str = "slice.mp3",
) -> str:
    """Whisper short transcript. Empty on silence / failure.

    Language: `TELEGRAM_CURATE_WHISPER_LANG` or auto-detect (not hard-coded `ru`)
    so English/other speech on the clip is not mangled.
    """
    if not audio_bytes or not (openai_api_key or "").strip():
        return ""
    try:
        from openai import OpenAI

        client = OpenAI(api_key=openai_api_key)
        # NamedTemporaryFile keeps a real .mp3 name so Whisper accepts the MIME.
        with tempfile.NamedTemporaryFile(
            prefix="curate_whisper_", suffix=".mp3", delete=False
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(audio_bytes)
            fh.flush()
        try:
            lang = whisper_language()
            with tmp_path.open("rb") as audio_fh:
                create_kwargs: dict[str, Any] = {
                    "model": whisper_model(),
                    "file": audio_fh,
                }
                if lang:
                    create_kwargs["language"] = lang
                resp = client.audio.transcriptions.create(**create_kwargs)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
        text = str(getattr(resp, "text", None) or "").strip()
        if not text or _looks_like_silence_hallucination(text):
            return ""
        # Keep prompt cheap but leave room for a real gist (not just a teaser).
        if len(text) > 2800:
            text = text[:2800].rsplit(" ", 1)[0] + "…"
        return text
    except Exception:
        logger.exception("whisper transcription failed")
        return ""


def gather_evidence(
    video_path: Path,
    *,
    openai_api_key: str,
    duration_hint: float | None = None,
) -> dict[str, Any]:
    """Return frames (jpeg bytes) + transcript for one video file."""
    if not tools_available():
        logger.warning("ffmpeg/ffprobe missing — A/V evidence skipped")
        return {"frames": [], "transcript": "", "duration": duration_hint}
    dur = duration_hint if duration_hint and duration_hint > 0 else probe_duration_seconds(video_path)
    frames = extract_jpeg_frames(video_path, duration=dur)
    transcript = ""
    audio = extract_audio_slice(video_path)
    if audio:
        transcript = transcribe_audio(audio, openai_api_key=openai_api_key)
    logger.info(
        "av evidence frames=%s transcript_chars=%s duration=%s",
        len(frames),
        len(transcript),
        dur,
    )
    return {"frames": frames, "transcript": transcript, "duration": dur}


AV_CAPTION_SYSTEM = """Ты редактор канала «Заметки эпохи». Тебе дают несколько кадров ролика (начало/середина/конец) и (если есть) транскрипт звука.

ГЛАВНОЕ:
• Смысл ролика = кадры + речь/звук. Превью-кадр сам по себе НЕ источник смысла.
• Если есть транскрипт — сначала сформулируй, о чём говорят / что происходит по звуку, затем сверь с кадрами.
• Короткий комментарий: 1–2 предложения, обычно до ~220 символов, чтобы читатель понял СУТЬ клипа.
• Не выдумывай имена, цифры, даты, бренды и события, которых нет в кадрах / транскрипте / реплике владельца.
• Реплика владельца — только тон/акцент. Если она пустая, шуточная или не про ролик («красавчик», «ого», emoji) — ИГНОРИРУЙ её как источник смысла.
• Запрещено возвращать бессмысленную реплику владельца вместо содержания ролика.
• Без #хештегов и чужих CTA. Без Markdown и без <ul>/<ol>/<li>/<br>/<p>/<div>.
• Только Telegram HTML при необходимости: <b> <i> <u> <s> <code> <a href="">.
Не добавляй подпись канала. Верни ТОЛЬКО текст комментария."""


def _owner_is_thin_quip(owner: str) -> bool:
    """True when owner text is fluff and must not replace A/V meaning."""
    s = (owner or "").strip()
    if not s:
        return True
    if len(s) < 80:
        # short + little alphanumeric content → likely quip
        letters = sum(ch.isalnum() for ch in s)
        if letters < 12:
            return True
        # common empty reactions
        low = s.lower()
        if any(
            q in low
            for q in (
                "красавчик",
                "ого",
                "lol",
                "лол",
                "хаха",
                "🔥",
                "😂",
                "👍",
            )
        ):
            return True
    return False


def caption_from_av(
    *,
    frames: list[bytes],
    transcript: str,
    owner_text: str,
    openai_api_key: str,
    model: str,
    trim_fn=None,
    vision_model_fn=None,
    supports_temperature_fn=None,
) -> str:
    """One Hermes-stack multimodal call over sampled frames + transcript."""
    owner = (owner_text or "").strip()
    if not (openai_api_key or "").strip():
        return owner
    if not frames and not (transcript or "").strip():
        return owner

    from openai import OpenAI

    # Lazy import defaults from channel_curate to avoid circular import at module load.
    if trim_fn is None or vision_model_fn is None or supports_temperature_fn is None:
        import channel_curate as cc

        trim_fn = trim_fn or cc._trim_short_comment
        vision_model_fn = vision_model_fn or cc.vision_model
        supports_temperature_fn = supports_temperature_fn or cc._supports_custom_temperature

    client = OpenAI(api_key=openai_api_key)
    use_model = vision_model_fn(model)
    bits = [
        "Дай короткий комментарий (1–2 предложения) по СУТИ ролика для «Заметки эпохи».",
        "Приоритет: 1) транскрипт звука, 2) кадры по таймлайну, 3) реплика владельца только как тон.",
    ]
    if owner and not _owner_is_thin_quip(owner):
        bits.append(
            f"Реплика владельца (тон/акцент, не замена смысла ролика): {owner}"
        )
    elif owner:
        bits.append(
            "Реплика владельца бессодержательная — не цитируй и не опирайся на неё."
        )
    if (transcript or "").strip():
        bits.append(
            "Транскрипт звука (фрагмент ролика — главный источник смысла):\n"
            f"{(transcript or '').strip()}"
        )
    else:
        bits.append("Транскрипт звука недоступен — опиши суть по кадрам (не по одному превью).")
    bits.append(
        "Отрази идею/смысл так, чтобы было понятно, о чём ролик. Без выдуманных фактов и хештегов."
    )

    content: list[dict[str, Any]] = [{"type": "text", "text": "\n".join(bits)}]
    for raw in frames[: frame_count()]:
        b64 = base64.b64encode(raw).decode("ascii")
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
            }
        )

    kwargs: dict[str, Any] = {
        "model": use_model,
        "messages": [
            {"role": "system", "content": AV_CAPTION_SYSTEM},
            {"role": "user", "content": content},
        ],
    }
    if supports_temperature_fn(use_model):
        kwargs["temperature"] = 0.4
    resp = client.chat.completions.create(**kwargs)
    out = trim_fn(resp.choices[0].message.content or "")
    # Prefer A/V-derived caption; never fall back to a thin owner quip.
    if out:
        return out
    if owner and not _owner_is_thin_quip(owner):
        return owner
    return out or owner


def write_temp_video(data: bytes, *, suffix: str = ".mp4") -> Path:
    fd, raw = tempfile.mkstemp(prefix="curate_av_vid_", suffix=suffix)
    os.close(fd)
    path = Path(raw)
    path.write_bytes(data)
    return path
