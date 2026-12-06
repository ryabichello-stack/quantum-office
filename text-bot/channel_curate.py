"""Owner curates news: forward post to channel-bot → rewrite → auto-publish.

Uses TELEGRAM_CHANNEL_BOT_TOKEN (channel admin bot).
Posts as *new* channel messages (sendPhoto/sendVideo/sendMessage) — not forwardMessage,
so they look native. Signature with channel link appended to every post.

Optional Max mirror (same curated text → Max channel) via max_curate /
MAX_CURATE_* env (token + chat_id; secrets only in env, never git).
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

import max_curate
import tg_mtproto
import video_av_caption

TgPostFn = Callable[..., dict[str, Any]]

logger = logging.getLogger("ava-text-bot.channel_curate")

# Telegram Bot API getFile hard limit (~20 MiB). Soft margin for downloads.
BOT_API_GETFILE_LIMIT = 20_000_000
BOT_API_GETFILE_SOFT = 19_500_000

DATA_DIR = Path(os.getenv("DATA_DIR", "/opt/ava-text-bot/data"))
STATE_PATH = DATA_DIR / "channel_curate.json"

_MEDIA_GROUP_LOCK = threading.Lock()
_MEDIA_GROUPS: dict[str, dict[str, Any]] = {}
_MEDIA_GROUP_TIMERS: dict[str, threading.Timer] = {}
MEDIA_GROUP_WAIT_S = float(os.getenv("TELEGRAM_CURATE_ALBUM_WAIT_S", "2.8"))

REWRITE_SYSTEM = """Ты редактор канала «Заметки эпохи».

Задача: слегка перефразировать УЖЕ данный текст для Telegram — не копировать дословно и не сочинять новость заново.

ГЛАВНОЕ:
• Лёгкий парафраз на 1 проход: другие слова/порядок там, где уместно, но смысл тот же.
• Сохрани факты, имена, цифры, даты, тон, иронию и живой голос автора.
• Не сглаживай иронию и не делай «нейтральный пресс-релиз».
• Короткий вход → короткий выход. Одну фразу не раздувай в статью.
• Не придумывай заголовок, хук, лид, вывод, списки и хештеги, если их не было во входе.
• Убери чужие «подписывайтесь», рекламу и ссылки на чужие каналы.

ЖЁСТКИЕ ЗАПРЕТЫ:
• Не выдумывай факты, которых нет во входе.
• Не добавляй #хештеги, если их не было.
• Не используй Markdown и мусорные теги (<ul> <ol> <li> <br> <p> <div> <h1>–<h6>).
• Не добавляй подпись канала — её приклеит система.
• Если вход пустой — верни пустую строку.

ОФОРМЛЕНИЕ: только Telegram HTML <b> <i> <u> <s> <code> <a href="">.
Верни ТОЛЬКО текст поста, без пояснений и без ```."""

VISION_SYSTEM = """Ты редактор канала «Заметки эпохи». Смотришь фото / кадр видео / превью файла и пишешь КОРОТКИЙ смысловой комментарий.

ГЛАВНОЕ:
• Скажи О ЧЁМ материал: тема, суть, идея — конкретно (кто/что/о чём), не «атмосфера» и не пустой восторг.
• Запрещено: «красавчик)», «огонь», «топ», «вау», «жесть», «имба», одни эмодзи, пересказ пустой реплики владельца без смысла кадра.
• Если у владельца короткая реплика — учти тон, но смысл бери из того, что видно.
• Умный юмор уместен только поверх факта; без пошлости и без выдуманных новостей.
• Не выдумывай имена, цифры, даты, бренды и события, которых не видно и нет во фразе владельца.
• Не добавляй #хештеги и чужие CTA.
• ЖЁСТКО коротко: 1–2 предложения, обычно 80–220 символов. Не пресс-релиз.

ОФОРМЛЕНИЕ: только Telegram HTML <b> <i> <u> <s> <code> <a href="">.
Без Markdown и без <ul>/<ol>/<li>/<br>/<p>/<div>.
Не добавляй подпись канала. Верни ТОЛЬКО текст комментария."""

TEXT_ESSENCE_SYSTEM = """Ты редактор канала «Заметки эпохи».

Задача: по материалу (текст / имя файла / короткая реплика) дать КОРОТКИЙ смысловой комментарий — о чём это по сути, 1–2 предложения.

ГЛАВНОЕ:
• Конкретная тема/суть, не пустой восторг и не повтор восклицания владельца («красавчик)» и т.п.).
• Не раздувай. Обычно 80–220 символов.
• Сохрани факты из входа; не выдумывай новое.
• Лёгкая ирония уместна, без пошлости.
• Не добавляй #хештеги и чужие CTA.
• Не добавляй подпись канала.

ОФОРМЛЕНИЕ: только Telegram HTML <b> <i> <u> <s> <code> <a href="">.
Верни ТОЛЬКО текст комментария."""


def rewrite_mode() -> str:
    """smart (default) | off | light | full.

    smart — лёгкий парафраз (тон/ирония/факты) + vision/A/V для тонкого текста.
    off/light — исходный текст как есть (только срезать чужой CTA); light ≠ paraphrase.
    full — устаревший алиас smart.
    """
    raw = (os.getenv("TELEGRAM_CURATE_REWRITE_MODE") or "smart").strip().lower()
    if raw in {"off", "false", "none", "passthrough", "keep"}:
        return "off"
    if raw in {"light", "soft", "cta"}:
        return "light"
    if raw in {"full", "copywriter", "aggressive", "llm", "smart", "vision", "format"}:
        return "smart"
    return "smart"


def _canon_model() -> str:
    """Same family as Hermes default — never below gpt-6."""
    return (os.getenv("OPENAI_MODEL") or "gpt-6.1-terra").strip() or "gpt-6.1-terra"


def vision_model(default_model: str = "") -> str:
    """Prefer the stack canon model (gpt-6.1-terra); never fall back below gpt-6."""
    explicit = (os.getenv("TELEGRAM_CURATE_VISION_MODEL") or "").strip()
    if explicit:
        return explicit
    base = (default_model or _canon_model()).strip()
    low = base.lower()
    # Reject weak/mini/4.x defaults — owner asked: model not below gpt-6
    if (
        not low.startswith("gpt-6")
        or "mini" in low
        or low.startswith(("gpt-4", "gpt-5", "gpt-3"))
    ):
        return "gpt-6.1-terra"
    return base or "gpt-6.1-terra"


def _supports_custom_temperature(model: str) -> bool:
    low = (model or "").lower()
    return not low.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))

def enabled() -> bool:
    flag = (os.getenv("TELEGRAM_CURATE_ENABLED") or "true").strip().lower()
    if flag in {"0", "false", "no", "off"}:
        return False
    return bool((os.getenv("TELEGRAM_CHANNEL_BOT_TOKEN") or "").strip())


def bot_token() -> str:
    return (os.getenv("TELEGRAM_CHANNEL_BOT_TOKEN") or "").strip()


def owner_ids() -> set[str]:
    raw = (
        os.getenv("TELEGRAM_CURATE_OWNER_IDS")
        or os.getenv("SECRETARY_OWNER_IDS")
        or ""
    )
    return {x.strip() for x in raw.split(",") if x.strip()}


def default_channel_id() -> str:
    return (os.getenv("TELEGRAM_CURATE_CHANNEL_ID") or "").strip() or "@epoch_z"


def channel_link(channel_id: str | None = None) -> str:
    ch = (channel_id or default_channel_id() or "").strip()
    if ch.startswith("@"):
        return f"https://t.me/{ch[1:]}"
    custom = (os.getenv("TELEGRAM_CURATE_CHANNEL_LINK") or "").strip()
    return custom


def html_escape(s: str) -> str:
    return (
        (s or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )

def _md_to_telegram_html(text: str) -> str:
    """Convert leftover Markdown emphasis to Telegram HTML."""
    s = text or ""
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s, flags=re.S)
    s = re.sub(r"__(.+?)__", r"<b>\1</b>", s, flags=re.S)
    s = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<i>\1</i>", s, flags=re.S)
    s = re.sub(
        r"(?<![A-Za-z0-9_])_(?!_)(.+?)(?<!_)_(?![A-Za-z0-9_])",
        r"<i>\1</i>",
        s,
        flags=re.S,
    )
    s = re.sub(r"(?m)^\s*[-*]\s+", "• ", s)
    s = re.sub(r"(?m)^\s*\d+[.)]\s+", "• ", s)
    return s


_ALLOWED_TG_TAGS = {
    "b",
    "strong",
    "i",
    "em",
    "u",
    "ins",
    "s",
    "strike",
    "del",
    "code",
    "pre",
    "a",
    "tg-spoiler",
}

# LLM/CMS junk that must become newlines / disappear — never show as literal tags.
_BLOCK_TAG_TO_NL = re.compile(
    r"</?(?:br|p|div|section|article|header|footer|h[1-6]|li|tr|blockquote)(?:\s[^>]*)?/?>",
    flags=re.I,
)
_STRIP_TAG = re.compile(
    r"</?(?:span|ul|ol|table|thead|tbody|td|th|font|center|hr|img|html|body|head|meta|style|script)(?:\s[^>]*)?/?>",
    flags=re.I,
)
# Also kill escaped / spaced junk the model sometimes emits as visible text
_LITERAL_JUNK_TAG = re.compile(
    r"(?i)&lt;/?(?:ul|ol|li|br|p|div|span|h[1-6]|blockquote)\b[^&]*&gt;"
    r"|</?\s*(?:ul|ol|li|br|p|div|span|h[1-6]|blockquote)\b[^>]*>"
)


def strip_html_to_plain(text: str) -> str:
    """Drop all tags; keep readable plain text (fallback when HTML parse fails)."""
    s = text or ""
    s = _BLOCK_TAG_TO_NL.sub("\n", s)
    s = _STRIP_TAG.sub("", s)
    s = re.sub(r"</?(?:b|strong|i|em|u|ins|s|strike|del|code|pre|a|tg-spoiler)(?:\s[^>]*)?/?>", "", s, flags=re.I)
    s = (
        s.replace("&nbsp;", " ")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
    )
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def sanitize_telegram_html(text: str) -> str:
    """Keep safe Telegram HTML tags; never leave raw <br>/<p>/<ul>/… visible in the post."""
    s = (text or "").strip()
    if not s:
        return ""
    # Drop fences / accidental wrappers from the model
    s = re.sub(r"^```(?:html|xml|markdown)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    # Pass 1: turn block tags into newlines / drop wrappers
    s = _BLOCK_TAG_TO_NL.sub("\n", s)
    s = _STRIP_TAG.sub("", s)
    s = _LITERAL_JUNK_TAG.sub("", s)
    s = _md_to_telegram_html(s)
    s = s.replace("<strong>", "<b>").replace("</strong>", "</b>")
    s = s.replace("<em>", "<i>").replace("</em>", "</i>")
    s = re.sub(r"\n{3,}", "\n\n", s)

    tokens: list[str] = []

    def protect(tag_html: str, name: str) -> str:
        name = name.lower()
        if name not in _ALLOWED_TG_TAGS:
            # Unknown tag → drop entirely (never show literal <tag> in the channel)
            return ""
        low = tag_html.lower()
        if name == "a" and not low.startswith("</"):
            if not re.match(
                r'^<a\s+href="(https?://[^"]+|tg://[^"]+)">$',
                tag_html,
                flags=re.I,
            ):
                return ""
        tokens.append(tag_html)
        return f"\x00TG{len(tokens) - 1}\x00"

    def repl(m: re.Match[str]) -> str:
        return protect(m.group(0), m.group(1))

    s = re.sub(r"</?([a-zA-Z0-9\-]+)(?:\s+[^>]*)?>", repl, s)
    parts = re.split(r"(\x00TG\d+\x00)", s)
    out: list[str] = []
    for part in parts:
        tm = re.match(r"\x00TG(\d+)\x00", part or "")
        if tm:
            out.append(tokens[int(tm.group(1))])
        else:
            out.append(html_escape(part))
    cleaned = "".join(out)
    # Drop empty / unpaired emphasis leftovers that Telegram rejects
    cleaned = re.sub(r"</?(?:b|i|u|s|code|pre)>\s*</?(?:b|i|u|s|code|pre)>", "", cleaned)
    # Final sweep: any leftover junk tags (LLM sometimes re-emits after md convert)
    cleaned = _LITERAL_JUNK_TAG.sub("", cleaned)
    cleaned = _STRIP_TAG.sub("", cleaned)
    cleaned = _BLOCK_TAG_TO_NL.sub("\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _has_list_bullets(text: str) -> bool:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    bullets = sum(1 for ln in lines if ln.startswith(("•", "·", "- ", "* ", "— ")))
    return bullets >= 2


def rewrite_is_faithful(source: str, rewritten: str) -> bool:
    """Reject soulless copywriter rewrites (invented lists/hooks/HTML junk/hashtags)."""
    src = (source or "").strip()
    out = (rewritten or "").strip()
    if not out:
        return False
    # Never accept visible/leftover list markup
    if re.search(r"(?i)</?\s*(?:ul|ol|li)\b", out):
        return False
    if re.search(r"(?i)&lt;/?\s*(?:ul|ol|li)\b", out):
        return False
    # Invented bullet block when source had none
    if _has_list_bullets(out) and not _has_list_bullets(src):
        return False
    # Invented hashtags when source had none
    src_tags = set(re.findall(r"(?<!\w)#\w+", src, flags=re.U))
    out_tags = set(re.findall(r"(?<!\w)#\w+", out, flags=re.U))
    if out_tags - src_tags:
        return False
    # Short owner phrase must stay short — do not pad into an essay
    if 0 < len(src) < 80 and len(out) > max(220, int(len(src) * 3.5)):
        return False
    # Length swung too hard on longer posts → rewrite, not an edit
    if len(src) >= 80:
        ratio = len(out) / max(len(src), 1)
        if ratio < 0.55 or ratio > 1.85:
            return False
    # Generic closing platitudes the model loves to invent
    platitudes = (
        "ключ к безопасности",
        "в условиях нестабильности",
        "готовность — ключ",
        "важно, чтобы все были готовы",
    )
    out_l = out.lower()
    src_l = src.lower()
    for p in platitudes:
        if p in out_l and p not in src_l:
            return False
    return True


def entities_to_html(text: str, entities: list[Any] | None) -> str:
    """Rebuild Telegram HTML from message entities (UTF-16 offsets)."""
    raw = text or ""
    if not raw:
        return ""
    if not entities:
        return html_escape(raw)

    # Work in UTF-16 code units (Telegram entity offsets).
    # Encoding may need surrogatepass if TG text already carries lone surrogates.
    encoded = raw.encode("utf-16-le", errors="surrogatepass")
    units = [encoded[i : i + 2] for i in range(0, len(encoded), 2)]

    opens: dict[int, list[str]] = {}
    closes: dict[int, list[str]] = {}

    def add_open(pos: int, tag: str) -> None:
        opens.setdefault(pos, []).append(tag)

    def add_close(pos: int, tag: str) -> None:
        closes.setdefault(pos, []).insert(0, tag)

    for ent in entities:
        if not isinstance(ent, dict):
            continue
        et = str(ent.get("type") or "")
        try:
            off = int(ent.get("offset") or 0)
            length = int(ent.get("length") or 0)
        except (TypeError, ValueError):
            continue
        if length <= 0 or off < 0 or off + length > len(units):
            continue
        end = off + length
        if et in {"bold", "strong"}:
            add_open(off, "<b>")
            add_close(end, "</b>")
        elif et in {"italic", "em"}:
            add_open(off, "<i>")
            add_close(end, "</i>")
        elif et in {"underline", "ins"}:
            add_open(off, "<u>")
            add_close(end, "</u>")
        elif et in {"strikethrough", "strike", "s"}:
            add_open(off, "<s>")
            add_close(end, "</s>")
        elif et == "code":
            add_open(off, "<code>")
            add_close(end, "</code>")
        elif et == "pre":
            add_open(off, "<pre>")
            add_close(end, "</pre>")
        elif et == "spoiler":
            add_open(off, "<tg-spoiler>")
            add_close(end, "</tg-spoiler>")
        elif et == "text_link":
            url = str(ent.get("url") or "").strip()
            if url.startswith(("http://", "https://", "tg://")):
                add_open(off, f'<a href="{html_escape(url)}">')
                add_close(end, "</a>")
        elif et == "text_mention":
            user = ent.get("user") or {}
            uid = user.get("id")
            if uid:
                add_open(off, f'<a href="tg://user?id={uid}">')
                add_close(end, "</a>")
        # mention / hashtag / cashtag / url / email / phone / bot_command — leave plain

    out: list[str] = []
    for i, unit in enumerate(units):
        for tag in closes.get(i, []):
            out.append(tag)
        for tag in opens.get(i, []):
            out.append(tag)
        # Unpaired UTF-16 surrogates appear in some TG entity slices — keep going.
        ch = unit.decode("utf-16-le", errors="surrogatepass")
        out.append(html_escape(ch))
    for tag in closes.get(len(units), []):
        out.append(tag)
    return "".join(out)




def max_public_link() -> str:
    """Public Max channel URL for Telegram footer (never join invite)."""
    raw = (os.getenv("MAX_CURATE_CHANNEL_LINK") or "").strip()
    if raw and "/join/" not in raw:
        return raw
    return "https://max.ru/channel_epoch_z"


def signature(channel_id: str | None = None) -> str:
    """HTML footer: megaphone + Telegram channel | Max (same style, | separator)."""
    raw = (os.getenv("TELEGRAM_CURATE_SIGNATURE") or "").strip()
    if raw:
        return raw.replace("\\n", "\n")
    link = channel_link(channel_id) or "https://t.me/epoch_z"
    name = (os.getenv("TELEGRAM_CURATE_CHANNEL_TITLE") or "Заметки эпохи").strip()
    max_link = max_public_link()
    max_label = (os.getenv("TELEGRAM_CURATE_MAX_LABEL") or "Max").strip() or "Max"
    parts = [f'<a href="{html_escape(link)}">{html_escape(name)}</a>']
    if max_link:
        parts.append(f'<a href="{html_escape(max_link)}">{html_escape(max_label)}</a>')
    return "\n\n📣 " + " | ".join(parts)


def confirm_required() -> bool:
    # Default: auto-publish without confirmation (owner asked for instant rewrite+post)
    flag = (os.getenv("TELEGRAM_CURATE_CONFIRM") or "false").strip().lower()
    return flag in {"1", "true", "yes", "on"}


def _load_state() -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not STATE_PATH.exists():
        return {"channel_id": default_channel_id(), "pending": {}}
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"channel_id": default_channel_id(), "pending": {}}
        data.setdefault("channel_id", default_channel_id())
        data.setdefault("pending", {})
        return data
    except Exception:
        logger.exception("curate state load failed")
        return {"channel_id": default_channel_id(), "pending": {}}


def _save_state(state: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def target_channel() -> str:
    state = _load_state()
    return str(state.get("channel_id") or default_channel_id() or "").strip()


def set_target_channel(channel_id: str) -> str:
    ch = (channel_id or "").strip()
    if (
        ch
        and not ch.startswith("@")
        and not ch.startswith("-")
        and not ch.lstrip("-").isdigit()
    ):
        ch = f"@{ch}"
    state = _load_state()
    state["channel_id"] = ch
    _save_state(state)
    return ch


def status() -> dict[str, Any]:
    return {
        "enabled": enabled(),
        "channel_id": target_channel() or None,
        "channel_link": channel_link(target_channel()),
        "confirm": confirm_required(),
        "owners": len(owner_ids()),
        "auto_publish": not confirm_required(),
        "max": max_curate.status(),
        "mtproto": tg_mtproto.status(),
        "av_caption": video_av_caption.status(),
    }


def _max_kind_for(kind: str) -> str:
    return {
        "image": "image",
        "photo": "image",
        "video": "video",
        "animation": "video",
        "audio": "audio",
        "voice": "audio",
        "document": "file",
        "file": "file",
    }.get(kind, "file")


def _pack_max_media(
    data: bytes,
    mime: str,
    *,
    kind: str,
    filename: str = "",
    source: str = "bot_api",
    file_size: int | None = None,
    duration: int | None = None,
) -> dict[str, Any]:
    max_kind = _max_kind_for(kind)
    ctype = mime or ""
    if max_kind == "video" and not ctype.startswith("video/"):
        ctype = "video/mp4"
    elif max_kind == "image" and not ctype.startswith("image/"):
        ctype = "image/jpeg"
    elif max_kind == "audio" and not ctype.startswith("audio/"):
        ctype = "audio/mpeg"
    elif max_kind == "file" and not ctype:
        ctype = "application/octet-stream"
    item: dict[str, Any] = {
        "kind": max_kind,
        "data": data,
        "content_type": ctype,
        "filename": (filename or "").strip()[:180],
        "source": source,
    }
    if file_size is not None:
        item["file_size"] = int(file_size)
    if duration is not None:
        item["duration"] = int(duration)
    return item


def _mtproto_download_for_max(
    *,
    kind: str,
    channel_message_id: int | None,
    filename: str = "",
    file_size: int | None = None,
    duration: int | None = None,
) -> dict[str, Any] | None:
    """Fallback when Bot API getFile cannot serve the file (≳20MB)."""
    if not channel_message_id:
        logger.warning(
            "max media skip: Bot API getFile limit and no channel_message_id for MTProto"
        )
        return None
    if not tg_mtproto.enabled():
        logger.warning(
            "max media skip: file exceeds Bot API ~20MB and MTProto is disabled "
            "(set TELEGRAM_API_ID/HASH); size=%s",
            file_size,
        )
        return None
    channel = target_channel() or ""
    downloaded = tg_mtproto.download_channel_media(
        chat_id=channel,
        message_id=int(channel_message_id),
        max_bytes=240_000_000 if _max_kind_for(kind) == "video" else 500_000_000,
    )
    if not downloaded:
        return None
    data, mime, mt_name = downloaded
    logger.info(
        "mtproto downloaded channel=%s msg=%s bytes=%s for Max",
        channel,
        channel_message_id,
        len(data),
    )
    return _pack_max_media(
        data,
        mime,
        kind=kind,
        filename=filename or mt_name,
        source="mtproto",
        file_size=file_size or len(data),
        duration=duration,
    )


def _download_for_max(
    tg_post: TgPostFn,
    file_id: str,
    *,
    kind: str,
    filename: str = "",
    file_size: int | None = None,
    duration: int | None = None,
    channel_message_id: int | None = None,
) -> dict[str, Any] | None:
    """Download Telegram media for Max mirror.

    Bot API getFile ≈20MB. Larger files use MTProto when configured.
    """
    size = int(file_size or 0)
    if size and size >= BOT_API_GETFILE_LIMIT:
        logger.info(
            "telegram getFile skip (size=%s ≥ %s) — trying MTProto",
            size,
            BOT_API_GETFILE_LIMIT,
        )
        return _mtproto_download_for_max(
            kind=kind,
            channel_message_id=channel_message_id,
            filename=filename,
            file_size=size,
            duration=duration,
        )

    downloaded = download_telegram_file(
        tg_post, file_id, max_bytes=BOT_API_GETFILE_SOFT
    )
    if downloaded:
        data, mime = downloaded
        return _pack_max_media(
            data,
            mime,
            kind=kind,
            filename=filename,
            source="bot_api",
            file_size=size or len(data),
            duration=duration,
        )

    # getFile 400 "file is too big" or empty path — MTProto fallback
    return _mtproto_download_for_max(
        kind=kind,
        channel_message_id=channel_message_id,
        filename=filename,
        file_size=size or None,
        duration=duration,
    )


def collect_max_media_from_post(
    tg_post: TgPostFn,
    post: dict[str, Any],
    *,
    channel_message_id: int | None = None,
) -> list[dict[str, Any]]:
    """Best-effort bytes for Max: photo, video, animation, audio, document."""
    out: list[dict[str, Any]] = []
    photo = str(post.get("photo_file_id") or "").strip()
    video = str(post.get("video_file_id") or "").strip()
    animation = str(post.get("animation_file_id") or "").strip()
    document = str(post.get("document_file_id") or "").strip()
    audio = str(post.get("audio_file_id") or "").strip()
    voice = str(post.get("voice_file_id") or "").strip()
    doc_name = str(post.get("document_file_name") or "").strip()
    video_name = str(post.get("video_file_name") or "").strip()
    video_size = post.get("video_file_size")
    doc_size = post.get("document_file_size")
    video_duration = post.get("video_duration")
    channel_mid = channel_message_id or post.get("channel_message_id")

    if photo:
        item = _download_for_max(
            tg_post,
            photo,
            kind="image",
            file_size=post.get("photo_file_size"),
            channel_message_id=channel_mid,
        )
        if item:
            out.append(item)
    if video:
        item = _download_for_max(
            tg_post,
            video,
            kind="video",
            filename=video_name,
            file_size=int(video_size) if video_size else None,
            duration=int(video_duration) if video_duration else None,
            channel_message_id=channel_mid,
        )
        if item:
            out.append(item)
    elif animation:
        item = _download_for_max(
            tg_post,
            animation,
            kind="animation",
            channel_message_id=channel_mid,
        )
        if item:
            out.append(item)
    if document:
        item = _download_for_max(
            tg_post,
            document,
            kind="document",
            filename=doc_name,
            file_size=int(doc_size) if doc_size else None,
            channel_message_id=channel_mid,
        )
        if item:
            out.append(item)
    if audio:
        item = _download_for_max(
            tg_post,
            audio,
            kind="audio",
            file_size=post.get("audio_file_size"),
            channel_message_id=channel_mid,
        )
        if item:
            out.append(item)
    if voice:
        item = _download_for_max(
            tg_post, voice, kind="voice", channel_message_id=channel_mid
        )
        if item:
            out.append(item)
    return out


def collect_max_media_from_album(
    tg_post: TgPostFn,
    media_items: list[dict[str, Any]],
    *,
    limit: int = 10,
    channel_message_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    """Download up to `limit` album items for Max attachments (≤12 Max cap)."""
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(media_items or []):
        if len(out) >= limit:
            break
        typ = str(item.get("type") or "").strip().lower()
        file_id = str(item.get("media") or "").strip()
        if not file_id:
            continue
        if typ == "video":
            kind = "video"
        elif typ == "photo":
            kind = "image"
        elif typ == "document":
            kind = "document"
        else:
            continue
        channel_mid = None
        if channel_message_ids and idx < len(channel_message_ids):
            channel_mid = channel_message_ids[idx]
        downloaded = _download_for_max(
            tg_post,
            file_id,
            kind=kind,
            file_size=item.get("file_size"),
            channel_message_id=channel_mid,
        )
        if downloaded:
            out.append(downloaded)
    return out

def _mirror_max_after_telegram(
    text: str,
    *,
    media: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Best-effort Max publish; never fails the Telegram path."""
    try:
        return max_curate.mirror_curated_post(text, media=media)
    except Exception:
        logger.exception("max mirror unexpected error")
        return {"ok": False, "error": "max_mirror_exception"}


def _max_owner_note(result: dict[str, Any]) -> str:
    if result.get("skipped"):
        return ""
    if result.get("ok"):
        note = " · Max ✓"
        errors = result.get("media_errors") or []
        if any(str(e).startswith("video_as_file") for e in errors):
            note += " (video as file)"
        elif errors:
            note += " (media partial)"
        return note
    return " · Max ✗"


def extract_media_item(message: dict[str, Any]) -> dict[str, Any] | None:
    """One InputMedia* item for sendMediaGroup (photo/video)."""
    photos = message.get("photo") or []
    if isinstance(photos, list) and photos:
        last = photos[-1] if isinstance(photos[-1], dict) else None
        if last and last.get("file_id"):
            return {"type": "photo", "media": last["file_id"]}

    video = message.get("video") or {}
    if isinstance(video, dict) and video.get("file_id"):
        return {"type": "video", "media": video["file_id"]}

    document = message.get("document") or {}
    if isinstance(document, dict) and document.get("file_id"):
        mime = str(document.get("mime_type") or "")
        if mime.startswith("video/"):
            return {"type": "video", "media": document["file_id"]}
        if mime.startswith("image/"):
            return {"type": "photo", "media": document["file_id"]}
    return None


def extract_post(message: dict[str, Any]) -> dict[str, Any]:
    """Text/caption + media file_ids. Never use forwardMessage — re-send as new posts."""
    raw_text = str(message.get("text") or message.get("caption") or "")
    text = raw_text.strip()
    entities = message.get("entities") or message.get("caption_entities") or []
    if not isinstance(entities, list):
        entities = []
    photo_file_id = None
    photo_file_size = None
    video_file_id = None
    video_file_size = None
    video_file_name = None
    video_duration = None
    animation_file_id = None
    document_file_id = None
    document_file_name = None
    document_file_size = None
    audio_file_id = None
    audio_file_size = None
    voice_file_id = None
    media_kind = None
    media_group_id = str(message.get("media_group_id") or "").strip() or None

    item = extract_media_item(message)
    if item and item["type"] == "photo":
        photo_file_id = item["media"]
        media_kind = "photo"
    elif item and item["type"] == "video":
        video_file_id = item["media"]
        media_kind = "video"

    animation = message.get("animation") or {}
    if isinstance(animation, dict) and animation.get("file_id"):
        animation_file_id = animation.get("file_id")
        media_kind = "animation"

    document = message.get("document") or {}
    if isinstance(document, dict) and document.get("file_id"):
        mime = str(document.get("mime_type") or "")
        if not media_kind:
            if mime.startswith("video/"):
                video_file_id = document.get("file_id")
                video_file_size = document.get("file_size")
                video_file_name = str(document.get("file_name") or "").strip() or None
                media_kind = "video"
            elif mime.startswith("image/"):
                photo_file_id = document.get("file_id")
                photo_file_size = document.get("file_size")
                media_kind = "photo"
            else:
                document_file_id = document.get("file_id")
                document_file_name = str(document.get("file_name") or "").strip() or None
                document_file_size = document.get("file_size")
                media_kind = "document"
        elif media_kind in {"photo", "video", "animation"} and not mime.startswith(
            ("image/", "video/")
        ):
            # Rare: document alongside other media — still capture for Max
            document_file_id = document.get("file_id")
            document_file_name = str(document.get("file_name") or "").strip() or None
            document_file_size = document.get("file_size")

    audio = message.get("audio") or {}
    if isinstance(audio, dict) and audio.get("file_id"):
        audio_file_id = audio.get("file_id")
        audio_file_size = audio.get("file_size")
        media_kind = media_kind or "audio"

    voice = message.get("voice") or {}
    if isinstance(voice, dict) and voice.get("file_id"):
        voice_file_id = voice.get("file_id")
        media_kind = media_kind or "voice"

    # single-photo path if extract_media_item already set kinds above; keep animation
    photos = message.get("photo") or []
    if not photo_file_id and isinstance(photos, list) and photos:
        last = photos[-1] if isinstance(photos[-1], dict) else None
        if last and last.get("file_id"):
            photo_file_id = last.get("file_id")
            photo_file_size = last.get("file_size")
            media_kind = media_kind or "photo"
    elif photo_file_id and photo_file_size is None and isinstance(photos, list) and photos:
        last = photos[-1] if isinstance(photos[-1], dict) else None
        if last:
            photo_file_size = last.get("file_size")

    video = message.get("video") or {}
    if isinstance(video, dict) and video.get("file_id"):
        if not video_file_id:
            video_file_id = video.get("file_id")
            media_kind = media_kind or "video"
        video_file_size = video.get("file_size") or video_file_size
        video_duration = video.get("duration") or video_duration
        video_file_name = (
            str(video.get("file_name") or "").strip() or video_file_name
        )

    forward_from = None
    if message.get("forward_from_chat"):
        fc = message["forward_from_chat"] or {}
        forward_from = fc.get("title") or fc.get("username") or str(fc.get("id") or "")
    elif message.get("forward_from"):
        fu = message["forward_from"] or {}
        forward_from = (
            " ".join(x for x in [fu.get("first_name"), fu.get("last_name")] if x).strip()
            or fu.get("username")
        )
    elif message.get("forward_sender_name"):
        forward_from = str(message.get("forward_sender_name"))

    # Prefer original Telegram formatting when we publish without LLM rewrite
    text_html = ""
    if text:
        try:
            text_html = entities_to_html(raw_text, entities)
        except Exception:
            logger.exception("entities_to_html failed — using plain text")
            text_html = html_escape(raw_text)

    return {
        "text": text,
        "text_html": text_html,
        "photo_file_id": photo_file_id,
        "photo_file_size": photo_file_size,
        "video_file_id": video_file_id,
        "video_file_size": video_file_size,
        "video_file_name": video_file_name,
        "video_duration": video_duration,
        "animation_file_id": animation_file_id,
        "document_file_id": document_file_id,
        "document_file_name": document_file_name,
        "document_file_size": document_file_size,
        "audio_file_id": audio_file_id,
        "audio_file_size": audio_file_size,
        "voice_file_id": voice_file_id,
        "media_kind": media_kind,
        "media_group_id": media_group_id,
        "message_id": message.get("message_id"),
        "media_item": item,
        "forward_from": forward_from,
        "is_forward": bool(
            message.get("forward_date")
            or message.get("forward_from")
            or message.get("forward_from_chat")
            or message.get("forward_sender_name")
        ),
    }


_FOREIGN_CTA_LINE = re.compile(
    r"(?im)^(?:\s*(?:👉|➡️|❗️|‼️|📢|📣)?\s*)?(?:"
    r"подпис(?:ывайтесь|ка|итесь)|"
    r"наш\s+канал|"
    r"читать\s+далее\s+в\s+канале|"
    r"(?:https?://)?t\.me/(?!epoch_z)[A-Za-z0-9_]+"
    r").*$"
)


def strip_foreign_cta(text: str) -> str:
    """Drop obvious foreign subscribe/promo lines; keep the rest intact."""
    s = text or ""
    lines = []
    for line in s.splitlines():
        if _FOREIGN_CTA_LINE.search(line.strip()):
            continue
        lines.append(line)
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def _clean_model_text(out: str, *, fallback: str = "") -> str:
    text = (out or "").strip()
    text = re.sub(r"^```(?:\w+)?\n|\n```$", "", text).strip()
    if (text.startswith("«") and text.endswith("»")) or (
        len(text) >= 2 and text[0] == '"' and text[-1] == '"'
    ):
        text = text[1:-1].strip()
    return text or fallback


def rewrite_text(source: str, *, openai_api_key: str, model: str) -> str:
    src = (source or "").strip()
    if not src:
        return ""
    if not (openai_api_key or "").strip():
        logger.warning("rewrite skipped: OPENAI_API_KEY missing — publishing source text")
        return src
    from openai import OpenAI

    client = OpenAI(api_key=openai_api_key)
    user = (
        "Слегка перефразируй текст для Telegram: не копируй дословно, "
        "сохрани суть, тон и иронию, не выдумывай фактов. "
        "Короткий вход — короткий выход. Без новых хештегов и списков.\n\n"
        f"{src[:6000]}"
    )
    use_model = vision_model(model or _canon_model())
    kwargs: dict[str, Any] = {
        "model": use_model,
        "messages": [
            {"role": "system", "content": REWRITE_SYSTEM},
            {"role": "user", "content": user},
        ],
    }
    if _supports_custom_temperature(use_model):
        kwargs["temperature"] = 0.45
    resp = client.chat.completions.create(**kwargs)
    return _clean_model_text(resp.choices[0].message.content or "", fallback=src)


def _trim_short_comment(text: str, *, limit: int = 280) -> str:
    """Keep short essence comments compact (1–2 sentences)."""
    s = _clean_model_text(text or "")
    if len(s) <= limit:
        return s
    cut = s[: limit + 1]
    # Prefer sentence boundary
    for sep in (". ", "! ", "? ", ".\n", "!\n", "?\n"):
        idx = cut.rfind(sep)
        if idx >= 40:
            return cut[: idx + 1].strip()
    sp = cut.rfind(" ")
    if sp >= 40:
        return cut[:sp].rstrip(" ,;:") + "…"
    return cut[:limit].rstrip() + "…"


_EMPTY_PRAISE = (
    "красавчик",
    "красава",
    "огонь",
    "имба",
    "топчик",
    "вау",
    "жесть",
    "пиздец",
    "ахаха",
    "лол",
    "lol",
    "lmao",
    "🔥",
    "😂",
    "🤣",
    "❤️",
    "💯",
)


def caption_is_senseful(
    caption: str,
    *,
    owner_text: str = "",
    transcript: str = "",
    min_chars: int = 40,
) -> bool:
    """Reject empty praise / owner-quip echoes that ignore content meaning."""
    out = _clean_model_text(caption or "")
    if len(out) < min_chars:
        return False
    low = out.lower()
    # Pure emoji / punctuation
    letters = re.sub(r"[^\wа-яё]+", "", low, flags=re.I | re.U)
    if len(letters) < 24:
        return False
    # Caption is mostly empty praise tokens
    praise_hits = sum(1 for p in _EMPTY_PRAISE if p in low)
    if praise_hits and len(letters) < 60:
        return False
    owner = (owner_text or "").strip()
    if owner and len(owner) < 80:
        # Near-copy of thin owner quip → not a content caption
        o = re.sub(r"[^\wа-яё]+", "", owner.lower(), flags=re.I | re.U)
        if o and (o in letters or letters in o or letters.startswith(o[: max(8, len(o) // 2)])):
            # Allow if transcript clearly informs a longer meaningful line
            if not (transcript or "").strip() or len(out) < max(60, len(owner) + 25):
                return False
    # Must look like a statement about a topic (has a content word beyond filler)
    fillers = ("это", "вот", "ну", "просто", "короче", "смотрите", "смотрите")
    content = letters
    for f in fillers:
        content = content.replace(f, "")
    if len(content) < 20:
        return False
    return True


def caption_from_vision(
    *,
    image_bytes: bytes,
    mime: str,
    owner_text: str,
    openai_api_key: str,
    model: str,
) -> str:
    """Short content-aware comment from image/video frame (+ optional owner phrase)."""
    if not image_bytes or not (openai_api_key or "").strip():
        return (owner_text or "").strip()
    import base64
    from openai import OpenAI

    client = OpenAI(api_key=openai_api_key)
    b64 = base64.b64encode(image_bytes).decode("ascii")
    media_type = (mime or "image/jpeg").split(";")[0].strip() or "image/jpeg"
    owner = (owner_text or "").strip()
    prompt = (
        "Напиши короткий СМЫСЛОВОЙ комментарий (1–2 предложения) для «Заметки эпохи».\n"
        "Обязательно: о чём кадр / о чём речь по сути (тема), не пустой восторг.\n"
        "Запрещено: «красавчик)», «огонь», «топ», одни эмодзи, повтор реплики владельца без смысла.\n"
        + (
            f"Реплика владельца (только тон, не замена смысла): {owner}\n"
            if owner
            else ""
        )
        + "Без выдуманных фактов и хештегов."
    )
    use_model = vision_model(model)
    kwargs: dict[str, Any] = {
        "model": use_model,
        "messages": [
            {"role": "system", "content": VISION_SYSTEM},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{media_type};base64,{b64}"},
                    },
                ],
            },
        ],
    }
    if _supports_custom_temperature(use_model):
        kwargs["temperature"] = 0.35
    resp = client.chat.completions.create(**kwargs)
    out = _trim_short_comment(resp.choices[0].message.content or "")
    if out and caption_is_senseful(out, owner_text=owner):
        return out
    logger.info("vision caption rejected as empty praise / quip echo: %s", (out or "")[:80])
    # Never fall back to thin owner quip — let prepare_body try essence / footer.
    return ""


def essence_from_text(
    *,
    source: str,
    openai_api_key: str,
    model: str,
    file_name: str = "",
) -> str:
    """Short essence comment when there is no vision frame (text / file name)."""
    src = (source or "").strip()
    fname = (file_name or "").strip()
    if not (openai_api_key or "").strip():
        return src
    if not src and not fname:
        return ""
    from openai import OpenAI

    client = OpenAI(api_key=openai_api_key)
    use_model = (model or "").strip() or "gpt-6.1-terra"
    user_bits = [
        "Короткий смысловой комментарий (1–2 предложения): о чём материал по сути.",
        "Не повторяй пустые восклицания. Без хештегов.",
    ]
    if fname:
        user_bits.append(f"Имя файла: {fname}")
    if src:
        user_bits.append(f"Текст/реплика:\n{src}")
    kwargs: dict[str, Any] = {
        "model": use_model,
        "messages": [
            {"role": "system", "content": TEXT_ESSENCE_SYSTEM},
            {"role": "user", "content": "\n".join(user_bits)},
        ],
    }
    if _supports_custom_temperature(use_model):
        kwargs["temperature"] = 0.35
    resp = client.chat.completions.create(**kwargs)
    out = _trim_short_comment(resp.choices[0].message.content or "")
    owner_for_gate = src if len(src) < 80 else ""
    if out and caption_is_senseful(out, owner_text=owner_for_gate):
        return out
    if out and len(out) >= 60 and caption_is_senseful(out, owner_text=""):
        return out
    # Do not echo thin empty praise; richer source text can still pass through.
    if src and len(src) >= 80:
        return out or src
    return out if out and caption_is_senseful(out, owner_text="") else ""


def download_telegram_file(
    tg_post: TgPostFn,
    file_id: str,
    *,
    max_bytes: int = 4_500_000,
) -> tuple[bytes, str] | None:
    """Download a Telegram file (vision / Max mirror). Returns (bytes, mime) or None.

    Bot API getFile returns HTTP 400 ``file is too big`` above ~20MB — callers that
    need larger media should use ``tg_mtproto.download_channel_media``.
    """
    file_id = (file_id or "").strip()
    if not file_id:
        return None
    try:
        meta = tg_post("getFile", {"file_id": file_id}, token=bot_token(), timeout=30.0)
        if isinstance(meta, dict) and meta.get("ok") is False:
            desc = str(meta.get("description") or meta.get("body") or meta)
            if "too big" in desc.lower():
                logger.warning("telegram getFile refused: file is too big")
            else:
                logger.warning("telegram getFile failed: %s", desc[:200])
            return None
        result = meta.get("result") if isinstance(meta, dict) else None
        path = str((result or {}).get("file_path") or "").strip()
        if not path:
            return None
        import urllib.request

        url = f"https://api.telegram.org/file/bot{bot_token()}/{path}"
        # Videos for Max can be large — allow longer read timeout
        read_timeout = 120 if max_bytes > 5_000_000 else 45
        with urllib.request.urlopen(url, timeout=read_timeout) as resp:
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                logger.warning("telegram file too large (>%s): %s", max_bytes, path)
                return None
            ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
        if not ctype or ctype == "application/octet-stream":
            low = path.lower()
            if low.endswith(".png"):
                ctype = "image/png"
            elif low.endswith(".webp"):
                ctype = "image/webp"
            elif low.endswith(".gif"):
                ctype = "image/gif"
            elif low.endswith((".mp4", ".m4v", ".mov")):
                ctype = "video/mp4"
            elif low.endswith(".webm"):
                ctype = "video/webm"
            else:
                ctype = "image/jpeg"
        return data, ctype
    except Exception as exc:
        # urllib HTTPError 400 body often contains "file is too big"
        body = ""
        try:
            import urllib.error

            if isinstance(exc, urllib.error.HTTPError):
                body = exc.read().decode("utf-8", "replace")
        except Exception:
            body = ""
        if "too big" in body.lower() or "too big" in str(exc).lower():
            logger.warning("telegram getFile refused: file is too big")
        else:
            logger.exception("telegram file download failed")
        return None

def vision_file_id_from_message(message: dict[str, Any]) -> str | None:
    """Best image file_id for vision: photo, or video/animation thumbnail."""
    photos = message.get("photo")
    if isinstance(photos, list) and photos:
        last = photos[-1] if isinstance(photos[-1], dict) else None
        if last and last.get("file_id"):
            return str(last["file_id"])
    for key in ("video", "animation", "document"):
        blob = message.get(key)
        if not isinstance(blob, dict):
            continue
        thumb = blob.get("thumb") or blob.get("thumbnail")
        if isinstance(thumb, dict) and thumb.get("file_id"):
            return str(thumb["file_id"])
    return None


def _video_blob_from_message(message: dict[str, Any]) -> dict[str, Any] | None:
    """Return Telegram video/animation/video-document blob if present."""
    for key in ("video", "animation"):
        blob = message.get(key)
        if isinstance(blob, dict) and blob.get("file_id"):
            return blob
    document = message.get("document")
    if isinstance(document, dict) and document.get("file_id"):
        mime = str(document.get("mime_type") or "").lower()
        name = str(document.get("file_name") or "").lower()
        if mime.startswith("video/") or name.endswith((".mp4", ".m4v", ".mov", ".webm")):
            return document
    return None


def _download_video_to_temp(
    tg_post: TgPostFn,
    message: dict[str, Any],
    *,
    chat_id: Any,
) -> Path | None:
    """Fetch video bytes for A/V sampling: Bot API first, else MTProto on this message."""
    blob = _video_blob_from_message(message)
    if not blob:
        return None
    file_id = str(blob.get("file_id") or "").strip()
    size = int(blob.get("file_size") or 0)
    max_bytes = video_av_caption.max_video_bytes()
    if size and size > max_bytes:
        logger.warning(
            "A/V skip: video too large for caption path size=%s max=%s",
            size,
            max_bytes,
        )
        return None

    data: bytes | None = None
    mime = "video/mp4"
    # Bot API works under ~20MB; skip the doomed getFile when size is known-large.
    if file_id and (not size or size <= BOT_API_GETFILE_SOFT):
        downloaded = download_telegram_file(
            tg_post, file_id, max_bytes=min(max_bytes, BOT_API_GETFILE_LIMIT)
        )
        if downloaded:
            data, mime = downloaded

    if data is None and tg_mtproto.enabled():
        mid = int(message.get("message_id") or 0)
        if chat_id is not None and mid:
            mt = tg_mtproto.download_channel_media(
                chat_id=chat_id,
                message_id=mid,
                max_bytes=max_bytes,
            )
            if mt:
                data, mime, _fname = mt

    if not data:
        return None
    suffix = ".webm" if "webm" in (mime or "") else ".mp4"
    try:
        return video_av_caption.write_temp_video(data, suffix=suffix)
    except Exception:
        logger.exception("A/V temp video write failed")
        return None


def collect_av_evidence_for_message(
    tg_post: TgPostFn,
    message: dict[str, Any],
    *,
    chat_id: Any,
    openai_api_key: str,
) -> tuple[list[bytes], str]:
    """Sample frames + short Whisper transcript for a video message.

    Returns (frames, transcript). Empty on skip/failure — caller falls back to thumb.
    """
    if not video_av_caption.enabled():
        return [], ""
    if not video_av_caption.tools_available():
        logger.warning("A/V caption skipped: ffmpeg/ffprobe not on PATH")
        return [], ""
    if not _video_blob_from_message(message):
        return [], ""
    if not (openai_api_key or "").strip():
        return [], ""

    blob = _video_blob_from_message(message) or {}
    duration_hint = None
    try:
        if blob.get("duration") is not None:
            duration_hint = float(blob.get("duration") or 0) or None
    except (TypeError, ValueError):
        duration_hint = None

    path = _download_video_to_temp(tg_post, message, chat_id=chat_id)
    if not path:
        return [], ""
    try:
        evidence = video_av_caption.gather_evidence(
            path,
            openai_api_key=openai_api_key,
            duration_hint=duration_hint,
        )
        return list(evidence.get("frames") or []), str(evidence.get("transcript") or "")
    finally:
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass


def compose_post_html(body: str, *, channel_id: str | None = None) -> str:
    """Sanitize Telegram HTML body + append clickable footer.

    Empty body → footer only (media-only posts: no invented caption).
    """
    body_html = sanitize_telegram_html((body or "").rstrip())
    sig = signature(channel_id)
    if "📣" in body_html or "t.me/epoch_z" in body_html:
        return body_html
    if not body_html:
        return sig.lstrip("\n")
    return f"{body_html}{sig}"


def _passthrough_body(source: str, source_html: str) -> str:
    """Original text + strip foreign CTA; preserve Telegram entities HTML when present."""
    src = (source or "").strip()
    if source_html and source_html.strip():
        # Entities path: keep formatting; CTA strip is best-effort on plain only
        return source_html.strip()
    return html_escape(strip_foreign_cta(src))


def prepare_body(
    *,
    source: str,
    source_html: str = "",
    openai_api_key: str,
    model: str,
    has_media: bool,
    media_bytes: bytes | None = None,
    media_mime: str | None = None,
    file_name: str = "",
    av_frames: list[bytes] | None = None,
    av_transcript: str = "",
) -> str:
    """Smart format existing text; short content-aware comment when text is thin.

    TELEGRAM_CURATE_REWRITE_MODE:
      smart — default; light paraphrase (tone/irony kept); A/V → vision/essence if thin
      off / light — original text only (+ strip foreign CTA); light is NOT paraphrase

    Applies to video / photo / text / file: thin owner text (<80 chars) should become
    a short comment reflecting the content's meaning — not a long essay and not an
    empty quip that ignores the media.

    For video, prefer sampled frames + short audio transcript (Hermes stack) over a
    single Telegram thumb frame.
    """
    src = (source or "").strip()
    mode = rewrite_mode()
    original = _passthrough_body(src, source_html) if src else ""
    thin = not src or len(src) < 80
    fname = (file_name or "").strip()
    frames = list(av_frames or [])
    transcript = (av_transcript or "").strip()

    if mode in {"off", "light"} or not (openai_api_key or "").strip():
        return original

    # Thin text + A/V evidence (multi-frame + optional Whisper) → preferred for video
    if thin and (frames or transcript):
        try:
            caption = video_av_caption.caption_from_av(
                frames=frames,
                transcript=transcript,
                owner_text=src,
                openai_api_key=openai_api_key,
                model=model,
            )
            caption = sanitize_telegram_html(caption)
            if caption:
                return caption
        except Exception:
            logger.exception("A/V caption failed — falling back to single-frame vision")

    # Thin text + media frame → short vision comment (photo / thumb fallback)
    if has_media and media_bytes and thin:
        try:
            caption = caption_from_vision(
                image_bytes=media_bytes or b"",
                mime=media_mime or "image/jpeg",
                owner_text=src,
                openai_api_key=openai_api_key,
                model=model,
            )
            caption = sanitize_telegram_html(caption)
            if caption:
                return caption
        except Exception:
            logger.exception("vision caption failed — falling back to text essence")

    # Thin text without frame (or vision failed): essence from text / file name
    if thin and (src or fname):
        try:
            essence = essence_from_text(
                source=src,
                openai_api_key=openai_api_key,
                model=model,
                file_name=fname,
            )
            essence = sanitize_telegram_html(essence)
            if essence:
                return essence
        except Exception:
            logger.exception("text essence failed — falling back")
        if has_media and not src:
            return ""
        return original

    if not src:
        # Media-only, no frame/name to analyse — footer-only
        return ""

    rewritten = rewrite_text(src, openai_api_key=openai_api_key, model=model)
    out = sanitize_telegram_html((rewritten or "").strip())
    if not out or not rewrite_is_faithful(src, out):
        logger.info("epoch rewrite rejected as unfaithful — publishing original")
        return original
    return out


def apply_signature(body: str, *, channel_id: str | None = None) -> str:
    """Append channel footer with clickable 📣 Заметки эпохи."""
    return compose_post_html(body, channel_id=channel_id)



def _queue_album_piece(
    *,
    media_group_id: str,
    message: dict[str, Any],
    chat_id: Any,
    tg_post: "TgPostFn",
    openai_api_key: str,
    model: str,
) -> None:
    """Buffer album parts; flush one sendMediaGroup after a short quiet period."""
    post = extract_post(message)
    item = post.get("media_item") or extract_media_item(message)
    if not item:
        # no usable media in this piece — ignore for album
        return

    with _MEDIA_GROUP_LOCK:
        bucket = _MEDIA_GROUPS.setdefault(
            media_group_id,
            {
                "chat_id": chat_id,
                "pieces": [],
                "texts": [],
                "tg_post": tg_post,
                "openai_api_key": openai_api_key,
                "model": model,
            },
        )
        bucket["pieces"].append(
            {
                "message_id": int(message.get("message_id") or 0),
                "item": item,
                "text": post.get("text") or "",
                "text_html": post.get("text_html") or "",
            }
        )
        if post.get("text"):
            bucket["texts"].append(post["text"])
            if post.get("text_html"):
                bucket.setdefault("texts_html", []).append(post["text_html"])

        old = _MEDIA_GROUP_TIMERS.pop(media_group_id, None)
        if old is not None:
            try:
                old.cancel()
            except Exception:
                pass

        timer = threading.Timer(
            MEDIA_GROUP_WAIT_S,
            _flush_album,
            kwargs={"media_group_id": media_group_id},
        )
        timer.daemon = True
        _MEDIA_GROUP_TIMERS[media_group_id] = timer
        timer.start()

    # lightweight ack once
    try:
        tg_post(
            "sendChatAction",
            {"chat_id": chat_id, "action": "typing"},
            token=bot_token(),
            timeout=10.0,
        )
    except Exception:
        pass


def _flush_album(*, media_group_id: str) -> None:
    with _MEDIA_GROUP_LOCK:
        bucket = _MEDIA_GROUPS.pop(media_group_id, None)
        _MEDIA_GROUP_TIMERS.pop(media_group_id, None)
    if not bucket:
        return

    tg_post = bucket["tg_post"]
    chat_id = bucket["chat_id"]
    openai_api_key = bucket["openai_api_key"]
    model = bucket["model"]
    pieces = sorted(bucket.get("pieces") or [], key=lambda p: p.get("message_id") or 0)
    # dedupe by file_id keep order
    seen: set[str] = set()
    media_items: list[dict[str, Any]] = []
    for piece in pieces:
        item = dict(piece.get("item") or {})
        mid = str(item.get("media") or "")
        if not mid or mid in seen:
            continue
        seen.add(mid)
        media_items.append(item)
        if len(media_items) >= 10:  # Telegram limit
            break

    if not media_items:
        return

    source = ""
    source_html = ""
    for piece in pieces:
        if piece.get("text"):
            source = str(piece["text"])
            source_html = str(piece.get("text_html") or "")
            break
    if not source:
        for txt in bucket.get("texts") or []:
            if txt:
                source = str(txt)
                break
        htmls = bucket.get("texts_html") or []
        if htmls:
            source_html = str(htmls[0] or "")

    channel = target_channel()
    if not channel:
        tg_post(
            "sendMessage",
            {"chat_id": chat_id, "text": "Сначала укажите канал: /channel @epoch_z"},
            token=bot_token(),
            timeout=20.0,
        )
        return

    media_bytes: bytes | None = None
    media_mime: str | None = None
    if rewrite_mode() == "smart" and (not source or len(source) < 80):
        for item in media_items:
            if item.get("type") == "photo" and item.get("media"):
                downloaded = download_telegram_file(tg_post, str(item["media"]))
                if downloaded:
                    media_bytes, media_mime = downloaded
                    break

    try:
        body = prepare_body(
            source=source,
            source_html=source_html,
            openai_api_key=openai_api_key,
            model=model,
            has_media=True,
            media_bytes=media_bytes,
            media_mime=media_mime,
            file_name="",
        )
    except Exception as exc:
        logger.exception("album rewrite failed")
        tg_post(
            "sendMessage",
            {"chat_id": chat_id, "text": f"Не смог оформить: {exc}"},
            token=bot_token(),
            timeout=20.0,
        )
        return

    final = apply_signature(body, channel_id=channel)

    try:
        pub = _publish_album(
            tg_post,
            channel=channel,
            text=final,
            media_items=media_items,
        )
        mid = pub.get("message_id")
        n = pub.get("count") or len(media_items)
        album_mids = pub.get("message_ids") or ([mid] if mid else [])
        max_media = collect_max_media_from_album(
            tg_post,
            media_items,
            channel_message_ids=[int(x) for x in album_mids if x],
        )
        max_note = _max_owner_note(_mirror_max_after_telegram(final, media=max_media))
        tg_post(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": (
                    f"Готово → {channel}"
                    + (f" #{mid}" if mid else "")
                    + f" (альбом {n} файл.)"
                    + max_note
                ),
            },
            token=bot_token(),
            timeout=20.0,
        )
    except Exception as exc:
        logger.exception("album publish failed")
        tg_post(
            "sendMessage",
            {"chat_id": chat_id, "text": f"Ошибка публикации альбома: {exc}"},
            token=bot_token(),
            timeout=20.0,
        )


def _is_html_parse_error(raw: dict[str, Any]) -> bool:
    desc = str(raw.get("description") or "").lower()
    return "parse" in desc and ("entities" in desc or "html" in desc or "tag" in desc)


def _send_message_html_or_plain(
    tg_post: "TgPostFn",
    *,
    channel: str,
    text: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """sendMessage with HTML; on parse error retry as plain text."""
    payload = {
        "chat_id": channel,
        "text": (text or "")[:4096],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if extra:
        payload.update(extra)
    raw = tg_post("sendMessage", payload, token=bot_token(), timeout=20.0)
    if raw.get("ok"):
        return raw
    if _is_html_parse_error(raw):
        logger.warning("HTML parse failed on sendMessage — retry plain: %s", raw.get("description"))
        plain = strip_html_to_plain(text)
        # Keep footer link readable even in plain mode
        payload_plain = {
            "chat_id": channel,
            "text": (plain or text or "")[:4096],
            "disable_web_page_preview": True,
        }
        if extra:
            payload_plain.update({k: v for k, v in extra.items() if k != "parse_mode"})
        raw2 = tg_post("sendMessage", payload_plain, token=bot_token(), timeout=20.0)
        if raw2.get("ok"):
            return raw2
        raise RuntimeError(raw2.get("description") or str(raw2))
    raise RuntimeError(raw.get("description") or str(raw))


def _publish_album(
    tg_post: "TgPostFn",
    *,
    channel: str,
    text: str,
    media_items: list[dict[str, Any]],
) -> dict[str, Any]:
    """Publish photo/video carousel as one native album (sendMediaGroup)."""
    if not media_items:
        raise RuntimeError("empty_album")
    if len(media_items) == 1:
        only = media_items[0]
        post = {
            "photo_file_id": only["media"] if only.get("type") == "photo" else None,
            "video_file_id": only["media"] if only.get("type") == "video" else None,
            "animation_file_id": None,
            "document_file_id": None,
        }
        return _publish_native(tg_post, channel=channel, text=text, post=post)

    caption_limit = 1024
    full = (text or "").strip()
    media_payload: list[dict[str, Any]] = []
    for i, item in enumerate(media_items):
        entry = {"type": item["type"], "media": item["media"]}
        if i == 0 and full and len(full) <= caption_limit:
            entry["caption"] = full
            entry["parse_mode"] = "HTML"
        media_payload.append(entry)

    raw = tg_post(
        "sendMediaGroup",
        {"chat_id": channel, "media": media_payload},
        token=bot_token(),
        timeout=120.0,
    )
    if not raw.get("ok") and _is_html_parse_error(raw) and full:
        # Retry album with plain caption (no parse_mode) so gallery still posts as one group
        logger.warning("HTML parse failed on album — retry plain caption: %s", raw.get("description"))
        media_payload = []
        plain = strip_html_to_plain(full) or full
        for i, item in enumerate(media_items):
            entry = {"type": item["type"], "media": item["media"]}
            if i == 0 and plain and len(plain) <= caption_limit:
                entry["caption"] = plain
            media_payload.append(entry)
        raw = tg_post(
            "sendMediaGroup",
            {"chat_id": channel, "media": media_payload},
            token=bot_token(),
            timeout=120.0,
        )
    if not raw.get("ok"):
        raise RuntimeError(raw.get("description") or str(raw))
    results = raw.get("result") or []
    first = results[0] if results else {}
    mid = first.get("message_id") if isinstance(first, dict) else None

    # Caption did not fit on first item — send text as follow-up native message
    if full and len(full) > caption_limit:
        _send_message_html_or_plain(tg_post, channel=channel, text=full)

    mids = [
        int(r.get("message_id"))
        for r in results
        if isinstance(r, dict) and r.get("message_id")
    ]
    return {
        "message_id": mid,
        "message_ids": mids,
        "kind": f"album:{len(media_items)}",
        "count": len(media_items),
        "result": first,
    }


def handle_owner_message(
    message: dict[str, Any],
    *,
    tg_post: TgPostFn,
    openai_api_key: str,
    model: str,
) -> None:
    chat = message.get("chat") or {}
    from_user = message.get("from") or {}
    chat_id = chat.get("id")
    user_id = str(from_user.get("id") or "")
    if chat_id is None:
        return
    if str(chat.get("type") or "") != "private":
        return
    owners = owner_ids()
    if owners and user_id not in owners:
        tg_post(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": "Этот бот принимает посты только от владельца канала.",
            },
            token=bot_token(),
            timeout=20.0,
        )
        return

    text_cmd = str(message.get("text") or "").strip()
    low = text_cmd.lower()

    if low in {"/start", "/help", "помощь", "старт"}:
        ch = target_channel() or "(не задан — /channel @username)"
        tg_post(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": (
                    "Лента «Заметки эпохи»\n\n"
                    "Перешлите сюда пост (текст / фото / видео / карусель):\n"
                    "• текст — лёгкий парафраз с тоном/иронией (smart) или как есть (off/light);\n"
                    "• фото/видео с коротким текстом — короткий комментарий по сути;\n"
                    "• видео: звук (короткий транскрипт) + несколько кадров, не только превью;\n"
                    "• альбом — целиком; в конце ссылка на канал.\n"
                    "REWRITE_MODE=smart|off|light (prod: smart; light=1:1, не парафраз)\n"
                    "После Telegram — зеркало текста в Max (если MAX_CURATE_* заданы).\n\n"
                    f"Канал TG: {ch}\n"
                    f"Ссылка TG: {channel_link(ch) or '—'}\n"
                    f"Max: {'вкл' if max_curate.enabled() else 'выкл'}"
                    + (
                        f" chat_id={max_curate.chat_id()}"
                        if max_curate.enabled()
                        else " (нужны MAX_CURATE_BOT_TOKEN + MAX_CURATE_CHAT_ID)"
                    )
                    + "\n"
                    "Сменить канал: /channel @epoch_z\n"
                    "Статус: /status"
                ),
            },
            token=bot_token(),
            timeout=20.0,
        )
        return

    if low.startswith("/channel"):
        parts = text_cmd.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            tg_post(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": f"Сейчас: {target_channel() or '—'}\nПример: /channel @epoch_z",
                },
                token=bot_token(),
                timeout=20.0,
            )
            return
        ch = set_target_channel(parts[1].strip())
        try:
            info = tg_post("getChat", {"chat_id": ch}, token=bot_token(), timeout=20.0)
            title = ((info.get("result") or {}).get("title")) if info.get("ok") else None
            tg_post(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": f"Ок, канал: {ch}" + (f" («{title}»)" if title else ""),
                },
                token=bot_token(),
                timeout=20.0,
            )
        except Exception as exc:
            tg_post(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": (
                        f"Сохранил {ch}, но getChat не удался: {exc}. "
                        "Добавьте бота админом с правом Post messages."
                    ),
                },
                token=bot_token(),
                timeout=20.0,
            )
        return

    if low in {"/status", "статус"}:
        st = status()
        mx = st.get("max") or {}
        tg_post(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": (
                    f"enabled={st['enabled']}\n"
                    f"channel={st['channel_id']}\n"
                    f"link={st['channel_link']}\n"
                    f"auto_publish={st['auto_publish']}\n"
                    f"owners={st['owners']}\n"
                    f"av.enabled={(st.get('av_caption') or {}).get('enabled')}\n"
                    f"av.ffmpeg={(st.get('av_caption') or {}).get('ffmpeg')}\n"
                    f"av.frames={(st.get('av_caption') or {}).get('frames')}\n"
                    f"av.audio_s={(st.get('av_caption') or {}).get('audio_s')}\n"
                    f"max.enabled={mx.get('enabled')}\n"
                    f"max.chat_id={mx.get('chat_id')}\n"
                    f"max.link={mx.get('channel_link')}"
                ),
            },
            token=bot_token(),
            timeout=20.0,
        )
        return

    # Album / carousel: collect pieces, publish as one sendMediaGroup
    mgid = str(message.get("media_group_id") or "").strip()
    if mgid:
        _queue_album_piece(
            media_group_id=mgid,
            message=message,
            chat_id=chat_id,
            tg_post=tg_post,
            openai_api_key=openai_api_key,
            model=model,
        )
        return

    post = extract_post(message)
    source = post["text"]
    has_media = bool(
        post.get("photo_file_id")
        or post.get("video_file_id")
        or post.get("animation_file_id")
        or post.get("document_file_id")
        or post.get("audio_file_id")
        or post.get("voice_file_id")
    )
    if not source and not has_media:
        tg_post(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": "Пришлите текст или перешлите пост с текстом / фото / видео.",
            },
            token=bot_token(),
            timeout=20.0,
        )
        return

    channel = target_channel()
    if not channel:
        tg_post(
            "sendMessage",
            {"chat_id": chat_id, "text": "Сначала укажите канал: /channel @epoch_z"},
            token=bot_token(),
            timeout=20.0,
        )
        return

    tg_post(
        "sendChatAction",
        {"chat_id": chat_id, "action": "typing"},
        token=bot_token(),
        timeout=10.0,
    )

    media_bytes: bytes | None = None
    media_mime: str | None = None
    av_frames: list[bytes] = []
    av_transcript = ""
    thin_text = not source or len(source) < 80
    if has_media and rewrite_mode() == "smart" and thin_text:
        # Video: cheap A/V path (few frames + short Whisper) before thumb-only vision.
        if _video_blob_from_message(message):
            try:
                av_frames, av_transcript = collect_av_evidence_for_message(
                    tg_post,
                    message,
                    chat_id=chat_id,
                    openai_api_key=openai_api_key,
                )
            except Exception:
                logger.exception("A/V evidence gather failed")
        if not av_frames:
            vid = vision_file_id_from_message(message)
            if vid:
                downloaded = download_telegram_file(tg_post, vid)
                if downloaded:
                    media_bytes, media_mime = downloaded

    try:
        body = prepare_body(
            source=source,
            source_html=str(post.get("text_html") or ""),
            openai_api_key=openai_api_key,
            model=model,
            has_media=has_media,
            media_bytes=media_bytes,
            media_mime=media_mime,
            file_name=str(
                post.get("video_file_name") or post.get("document_file_name") or ""
            ),
            av_frames=av_frames,
            av_transcript=av_transcript,
        )
    except Exception as exc:
        logger.exception("rewrite failed")
        tg_post(
            "sendMessage",
            {"chat_id": chat_id, "text": f"Не смог оформить: {exc}"},
            token=bot_token(),
            timeout=20.0,
        )
        return

    final = apply_signature(body, channel_id=channel)

    try:
        pub = _publish_native(
            tg_post,
            channel=channel,
            text=final,
            post=post,
        )
        mid = pub.get("message_id")
        kind = pub.get("kind") or "text"
        max_media = collect_max_media_from_post(
            tg_post, post, channel_message_id=int(mid) if mid else None
        )
        max_note = _max_owner_note(_mirror_max_after_telegram(final, media=max_media))
        tg_post(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": (
                    f"Готово → {channel}"
                    + (f" #{mid}" if mid else "")
                    + f" ({kind})"
                    + max_note
                ),
            },
            token=bot_token(),
            timeout=20.0,
        )
    except Exception as exc:
        logger.exception("publish failed")
        tg_post(
            "sendMessage",
            {"chat_id": chat_id, "text": f"Ошибка публикации: {exc}"},
            token=bot_token(),
            timeout=20.0,
        )


def _publish_native(
    tg_post: TgPostFn,
    *,
    channel: str,
    text: str,
    post: dict[str, Any],
) -> dict[str, Any]:
    """Publish as a fresh channel post (not forwardMessage / not 'переслано')."""
    caption_limit = 1024
    full = (text or "").strip()
    photo = post.get("photo_file_id")
    video = post.get("video_file_id")
    animation = post.get("animation_file_id")
    document = post.get("document_file_id")

    def _send_media(method: str, file_field: str, file_id: str, kind: str) -> dict[str, Any]:
        if full and len(full) <= caption_limit:
            raw = tg_post(
                method,
                {
                    "chat_id": channel,
                    file_field: file_id,
                    "caption": full,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                token=bot_token(),
                timeout=60.0,
            )
            if not raw.get("ok") and _is_html_parse_error(raw):
                logger.warning(
                    "HTML parse failed on %s — retry plain caption: %s",
                    method,
                    raw.get("description"),
                )
                plain = strip_html_to_plain(full) or full
                raw = tg_post(
                    method,
                    {
                        "chat_id": channel,
                        file_field: file_id,
                        "caption": plain[:caption_limit],
                        "disable_web_page_preview": True,
                    },
                    token=bot_token(),
                    timeout=60.0,
                )
            if not raw.get("ok"):
                raise RuntimeError(raw.get("description") or str(raw))
            result = raw.get("result") or {}
            return {"message_id": result.get("message_id"), "kind": kind, "result": result}

        # No caption, or caption too long: media first, then text follow-up
        payload: dict[str, Any] = {"chat_id": channel, file_field: file_id}
        raw = tg_post(method, payload, token=bot_token(), timeout=60.0)
        if not raw.get("ok"):
            raise RuntimeError(raw.get("description") or str(raw))
        mid = (raw.get("result") or {}).get("message_id")
        if not full:
            return {"message_id": mid, "kind": kind, "result": raw.get("result")}
        raw2 = _send_message_html_or_plain(tg_post, channel=channel, text=full)
        return {
            "message_id": mid or (raw2.get("result") or {}).get("message_id"),
            "kind": f"{kind}+text",
            "result": raw2.get("result"),
        }

    if photo:
        return _send_media("sendPhoto", "photo", photo, "photo")
    if video:
        return _send_media("sendVideo", "video", video, "video")
    if animation:
        return _send_media("sendAnimation", "animation", animation, "animation")
    if document:
        return _send_media("sendDocument", "document", document, "document")

    raw = _send_message_html_or_plain(tg_post, channel=channel, text=full)
    result = raw.get("result") or {}
    return {"message_id": result.get("message_id"), "kind": "text", "result": result}


def handle_callback(callback: dict[str, Any], *, tg_post: TgPostFn) -> None:
    # Confirm flow disabled by default; ignore leftover buttons gracefully
    cq_id = callback.get("id")
    if cq_id:
        tg_post(
            "answerCallbackQuery",
            {
                "callback_query_id": cq_id,
                "text": "Автопубликация включена — просто перешлите пост.",
            },
            token=bot_token(),
            timeout=15.0,
        )


def handle_update(
    update: dict[str, Any],
    *,
    tg_post: TgPostFn,
    openai_api_key: str,
    model: str,
) -> bool:
    if not enabled():
        return False
    if "callback_query" in update:
        handle_callback(update["callback_query"] or {}, tg_post=tg_post)
        return True
    message = update.get("message")
    if not isinstance(message, dict):
        return False
    handle_owner_message(
        message,
        tg_post=tg_post,
        openai_api_key=openai_api_key,
        model=model,
    )
    return True
