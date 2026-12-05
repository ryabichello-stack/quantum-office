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


def analysis_window_seconds(duration: float | None) -> float:
    """How far into the clip we sample — longer for long talks, still cheap."""
    if not duration or duration <= 1.5:
        return 1.0
    # Short clips: whole thing. Medium: ~3 min. Long talks: first ~8 min (not full 33).
    if duration <= 90:
        return duration
    if duration <= 600:
        return min(duration, 240.0)
    return min(duration, 480.0)


def _frame_timestamps(duration: float | None, n: int) -> list[float]:
    """Spread frames across the analysis window (not only cold open / thumb)."""
    n = max(1, n)
    if not duration or duration <= 1.5:
        return [0.3]
    window = analysis_window_seconds(duration)
    if n == 1:
        return [min(max(0.5, window * 0.35), max(0.3, window - 0.3))]
    # Bias slightly past the cold-open (skip pure title cards when possible).
    return [max(0.4, window * (0.18 + 0.7 * i / max(n - 1, 1))) for i in range(n)]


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
    start_s: float = 0.0,
    max_seconds: float | None = None,
) -> bytes | None:
    """Mono 16kHz mp3 slice — cheap Whisper input, no full remux watch."""
    secs = max_audio_seconds() if max_seconds is None else max_seconds
    start = max(0.0, float(start_s or 0.0))
    with tempfile.TemporaryDirectory(prefix="curate_av_audio_") as tmp:
        out = Path(tmp) / "slice.mp3"
        cmd = [
            ffmpeg_bin(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{start:.2f}",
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


def _audio_slice_starts(duration: float | None, slice_s: float) -> list[float]:
    """One or two windows: cold-open + mid-window (skip intro music on long talks)."""
    if not duration or duration <= slice_s + 5:
        return [0.0]
    window = analysis_window_seconds(duration)
    second = max(slice_s * 0.6, min(window * 0.45, max(0.0, window - slice_s)))
    if second < slice_s * 0.5:
        return [0.0]
    return [0.0, second]


def transcribe_audio(
    audio_bytes: bytes,
    *,
    openai_api_key: str,
    filename: str = "slice.mp3",
) -> str:
    """Whisper short transcript (ru). Empty on silence / failure."""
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
            with tmp_path.open("rb") as audio_fh:
                resp = client.audio.transcriptions.create(
                    model=whisper_model(),
                    file=audio_fh,
                    language="ru",
                )
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
        text = str(getattr(resp, "text", None) or "").strip()
        if not text or _looks_like_silence_hallucination(text):
            return ""
        # Keep prompt cheap — caption only needs gist of the opening.
        if len(text) > 1800:
            text = text[:1800].rsplit(" ", 1)[0] + "…"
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
    slice_s = min(45.0, max_audio_seconds())
    parts: list[str] = []
    for start in _audio_slice_starts(dur, slice_s):
        audio = extract_audio_slice(video_path, start_s=start, max_seconds=slice_s)
        if not audio:
            continue
        piece = transcribe_audio(audio, openai_api_key=openai_api_key)
        if piece and piece not in parts:
            parts.append(piece)
        # Enough speech already — skip second Whisper call
        if parts and sum(len(p) for p in parts) >= 280:
            break
    transcript = "\n".join(parts).strip()
    if len(transcript) > 1800:
        transcript = transcript[:1800].rsplit(" ", 1)[0] + "…"
    logger.info(
        "av evidence frames=%s transcript_chars=%s duration=%s slices=%s",
        len(frames),
        len(transcript),
        dur,
        len(parts),
    )
    return {"frames": frames, "transcript": transcript, "duration": dur}


AV_CAPTION_SYSTEM = """Ты редактор канала «Заметки эпохи». Тебе дают несколько кадров ролика и (часто) короткий транскрипт звука.

ЗАДАЧА: короткий СМЫСЛОВОЙ комментарий — о чём ролик по сути (тема / тезис), 1–2 предложения.

ГЛАВНОЕ:
• Если есть транскрипт речи — ОН главный источник смысла; кадры уточняют, кто/где.
• Конкретно: кто говорит / о чём спор / какая мысль. Не «атмосфера интервью».
• ЗАПРЕЩЕНО: «красавчик)», «огонь», «топ», «вау», «жесть», одни эмодзи, повтор пустой реплики владельца.
• Не выдумывай имена, цифры, даты, бренды и события, которых нет в кадрах / транскрипте / реплике владельца.
• Реплика владельца — только тон, не замена смысла ролика.
• Обычно 80–220 символов. Без #хештегов и чужих CTA.
• Только Telegram HTML при необходимости: <b> <i> <u> <s> <code> <a href="">.
Без Markdown и без <ul>/<ol>/<li>/<br>/<p>/<div>.
Не добавляй подпись канала. Верни ТОЛЬКО текст комментария."""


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
    senseful_fn=None,
) -> str:
    """One Hermes-stack multimodal call over sampled frames + transcript."""
    if not (openai_api_key or "").strip():
        return ""
    if not frames and not (transcript or "").strip():
        return ""

    from openai import OpenAI

    # Lazy import defaults from channel_curate to avoid circular import at module load.
    if (
        trim_fn is None
        or vision_model_fn is None
        or supports_temperature_fn is None
        or senseful_fn is None
    ):
        import channel_curate as cc

        trim_fn = trim_fn or cc._trim_short_comment
        vision_model_fn = vision_model_fn or cc.vision_model
        supports_temperature_fn = supports_temperature_fn or cc._supports_custom_temperature
        senseful_fn = senseful_fn or cc.caption_is_senseful

    client = OpenAI(api_key=openai_api_key)
    owner = (owner_text or "").strip()
    use_model = vision_model_fn(model)
    bits = [
        "Короткий СМЫСЛОВОЙ комментарий (1–2 предложения) для «Заметки эпохи».",
        "Обязательно: тема/тезис ролика. Запрещены пустой восторг и повтор реплики владельца.",
    ]
    if owner:
        bits.append(f"Реплика владельца (только тон): {owner}")
    if (transcript or "").strip():
        bits.append(
            "Транскрипт звука (главный источник смысла):\n"
            + (transcript or "").strip()
        )
    else:
        bits.append("Транскрипт звука недоступен — опирайся на кадры, всё равно назови тему.")
    bits.append("Без выдуманных фактов и хештегов.")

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
        kwargs["temperature"] = 0.3
    resp = client.chat.completions.create(**kwargs)
    out = trim_fn(resp.choices[0].message.content or "")
    if out and senseful_fn(out, owner_text=owner, transcript=transcript or ""):
        return out
    logger.info("A/V caption rejected as empty praise / quip echo: %s", (out or "")[:80])
    # Prefer a longer non-quip model line over owner echo; else empty → fallback chain.
    if out and len(out) >= 60 and senseful_fn(out, owner_text="", transcript=transcript or ""):
        return out
    return ""


def write_temp_video(data: bytes, *, suffix: str = ".mp4") -> Path:
    fd, raw = tempfile.mkstemp(prefix="curate_av_vid_", suffix=suffix)
    os.close(fd)
    path = Path(raw)
    path.write_bytes(data)
    return path
