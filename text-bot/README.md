# Quantum Labs — Telegram text secretary + channel curate

## Secretary bot
`TELEGRAM_BOT_TOKEN` — личный/офисный ИИ-секретарь (poll loop `personal`).

## Channel curate (переписывание постов)

Отдельный бот-админ канала: владелец **пересылает** пост боту → бот переписывает текст (OpenAI) и публикует в канал как **новое** сообщение (не forward), сохраняя фото / видео / документы / альбомы, и добавляет подпись со ссылкой на канал.

| | |
|--|--|
| Env token | `TELEGRAM_CHANNEL_BOT_TOKEN` (только в env / secrets) |
| Channel | `TELEGRAM_CURATE_CHANNEL_ID` (default `@epoch_z`) |
| Footer | `📣` Telegram-ссылка `\|` Max (`https://max.ru/channel_epoch_z`) |
| Owners | `SECRETARY_OWNER_IDS` или `TELEGRAM_CURATE_OWNER_IDS` |
| Max mirror | `MAX_CURATE_BOT_TOKEN` + `MAX_CURATE_CHAT_ID` + `MAX_CURATE_CHANNEL_LINK=https://max.ru/channel_epoch_z` |

Прод: systemd `channel-curate` → `/opt/channel-curate` на C4B (не вшивать в `qo-text-bot` getUpdates).

### Max (зеркало канала)

После успешной публикации в Telegram тот же curated текст уходит в Max (`format=html`) вместе с фото/видео/файлами (загрузка через `/uploads`). Футер — публичный URL канала (`https://max.ru/channel_epoch_z`), **не** `max.ru/join/…`. Пустой текст без медиа не постится. Токен и `chat_id` — только в `/opt/channel-curate/.env` / Cursor secrets.

**Файлы ≳20MB:** Bot API `getFile` отказывается (`file is too big`). Нужны `TELEGRAM_API_ID` + `TELEGRAM_API_HASH` — тогда curate качает через MTProto (Telethon + HTTP proxy). Длинные/тяжёлые ролики в Max уходят как `file` (нативный `video` у Max часто зависает в `not.processed`). Ручной догон: `scripts/max_backfill_channel_media.py --message-id N`.

**Тонкие подписи:** если текст владельца пустой/короткий (&lt;80), smart-режим пишет короткий комментарий по сути контента — для видео, картинки, текста и файла.

**Видео (A/V, дёшево и быстро):** не смотрим ролик целиком и не шлём полный файл в vision. `ffmpeg` снимает кадры по таймлайну (начало/середина/конец) + короткий mono-срез звука → Whisper (`whisper-1`, язык auto или `TELEGRAM_CURATE_WHISPER_LANG`) → один вызов модели стека Hermes (`OPENAI_MODEL` / `gpt-6.1-terra`) по кадрам+транскрипту. Бессодержательные реплики владельца («красавчик») не подменяют смысл. Фоллбек: превью-кадр Telegram, затем essence по тексту. Нужны `ffmpeg`/`ffprobe` на хосте и тот же `OPENAI_API_KEY`. Выкл: `TELEGRAM_CURATE_AV_CAPTION=false`.

**Правка подписи в Max:** `PUT /messages` с `attachments: []` **удаляет** все вложения. Caption-only правки — только через `max_curate.edit_caption(mid, text)` (поле `attachments` не отправляется = медиа сохраняется). Не слать пустой массив вложений.

### Как пользоваться после ключа

1. Добавить Telegram-бота админом канала с правом постить.
2. Прописать `TELEGRAM_CHANNEL_BOT_TOKEN` в `/opt/channel-curate/.env`.
3. Для Max: бот-админ канала с правом `write`, `MAX_CURATE_BOT_TOKEN` + `MAX_CURATE_CHAT_ID`.
4. `systemctl restart channel-curate`
5. Переслать боту пост — уйдёт в Telegram (+ Max, если включён).
