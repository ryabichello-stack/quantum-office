# Changelog

Все значимые изменения этого репозитория фиксируются здесь.

Формат основан на [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/),
версии — по [Semantic Versioning](https://semver.org/lang/ru/).

Каждый merge в `main` обязан обновлять этот файл.
Секреты (`.env`, OAuth tokens, credentials) в changelog и в git **не** попадают.

## [Unreleased]

### Added
- Channel-curate video captions: cheap A/V path — `ffmpeg` samples JPEG frames across the clip (start/mid/end) + short mono audio → Whisper transcript → one Hermes-stack multimodal caption (`text-bot/video_av_caption.py`). Falls back to Telegram thumb vision, then text essence. Toggle `TELEGRAM_CURATE_AV_CAPTION` (default on).
- Max caption-only edit helper: `max_curate.edit_caption` / `edit_message` — PUT without `attachments` so video/file stay (Max deletes media on `attachments: []`).

### Fixed
- Max caption edit media drop: never send empty `attachments` on text-only PUT; refuse `attachments=[]` unless `replace_attachments=True`. Restored Tucker post media after UI caption edit stripped the file.
- A/V captions: prioritize transcript+timeline frames over owner quips; Whisper language auto; frames not confined to first ~3 minutes.
- Max large-video mirror: Telegram Bot API `getFile` ≳20MB → MTProto download (`TELEGRAM_API_ID`/`HASH` + proxy); long/heavy clips post to Max as `file` when native `video` never leaves `not.processed`. Backfill script `text-bot/scripts/max_backfill_channel_media.py`.
- Channel-curate thin captions: short content-aware comment (vision/essence) for empty/short owner text on video/photo/text/file — no more keeping empty quips over meaning.
- Max channel-curate mirror: HTML `format`, public footer `https://max.ru/channel_epoch_z` (rejects join invites), skip empty/footer-only posts, mirror photo/video/audio/documents via Max `/uploads` after Telegram publish (`file` sent separately per Max rules).
- Telegram epoch footer now includes Max public link in the same style: `📣 Telegram | Max`.

### Added
- Channel-curate Max mirror: after Telegram publish, curated text posts to a Max channel via `MAX_CURATE_*` env (`max_curate.py`, Russian Trusted CA). Token/`chat_id` only in secrets/prod env — never git. Restores standalone curate sources onto the branch for Max wiring (`channel_curate.py` / `curate_runner`).

### Added (2026-11-17, Gate 1 candidate)
- MCP-проверки scoped run token, binding, tenant, actor, роли, профиля и grants; переключаемый режим schema-only для legacy. Патч Hermes v0.23.2 переносит контекст одного запуска в MCP-вызов под отдельным флагом. Добавлены проверки двух компаний и процедура отката; production не менялся.
- Review PR #121: JWT в строгом режиме ограничен служебными tools, diagnostic mint закрыт, терминальные run tokens отзываются, legacy binding сверяет профиль и текущую роль, системные задания без пользователя получают только read-only grants. Проверено восстановление DB и profile volume в изолированной среде; production не менялся.
- Финальный isolated Hermes/DELNO API smoke: два tenant, Owner и background runs, 26/26 бизнес-вызовов через run token. Устранена выдача MCP-ключа и run state через `get_tenant_summary`/`update_tenant_settings`; production не менялся.

### Deployed (2026-11-17)
- PR #113 влит в `main` и выкачен на C4B: публичные боты, календарь, файлы; prod e2e (лид + IDOR файлов + запись встречи + webhook TG) пройден.

### Added (2026-11-17) — боевой контур DELNO
- Публичные Telegram и MAX боты DELNO: отдельный tenant `delno-public` — консультация и заявка после подтверждения контакта, без инструментов чужих кабинетов. Сайт и ссылки ведут на `@Dlno_bot` / MAX DELNO; телефон `8 800 555-94-18`, почта `office@dlno.ru`.
- Токены и webhook-секреты ботов шифруются в `ChannelAccount` (Fernet от `JWT_SECRET`); форма не дублирует токен в `tenant.settings`. Для MAX — корневой сертификат НУЦ Минцифры и отдельный TLS-контекст.
- Внутренний календарь компании: встречи в БД, один поток записи для голоса / Telegram / MAX / кабинета; внешний календарь опционален.
- Раздел «Файлы» в кабинете: папки, загрузка, скачивание, перемещение, удаление; API и Hermes-тулы строго по `tenant_id` (152‑ФЗ / изоляция). Генерация DOCX/PDF/PPTX/XLSX и вложения из входящей почты — отдельно.

### Security (2026-11-17)
- Конференции, почтовые отправки и отправка файлов привязаны к профилю компании. Общие серверные токены ВКС, SMTP-приглашения и локальные файлы не используются для клиентских запросов.
- Календарь обычной компании больше не запускает общий Телемост и старый mailer. Перенос/отмена внешней записи — только через доступ этой компании.
- Любой допустимый файл — в хранилище компании; Гермес передаёт ID вложения в письмо только по поручению; по умолчанию без вложения.

### Changed (2026-11-16)
- Онбординг Hermes теперь начинается с задачи владельца. Ни один канал, база знаний или телефон не обязательны для работы; статус и интерфейс показывают выбранные подключения вместо глобальной шкалы.
- Новые инструменты появляются через каталог и могут быть предложены владельцу один раз. Текущие профили получают обновлённые инструкции через безопасный rollout с резервными копиями.
- Проверка здоровья не выдаёт предупреждений о телефонии компании, которая её не выбирала и не подключала.


### Integration (2026-11-15)
- Объединены поэтапные исправления Hermes onboarding с tenant-scoped календарём, почтой, видеовстречами и файлами. Статус подключения определяется проверкой конкретного аккаунта, а не общим состоянием сервиса.
- Уточнена форма подключения календаря Mail.ru. API, брокеры и интерфейс собраны и проверены локально; серверная выкладка ещё не выполнена.

### Added
- Календарь и облака больше не делят один серверный токен: креды берутся из сейфа тенанта, запрос без тенанта или с чужим тенантом отклоняется, env-фолбэк только у явно помеченного служебного тенанта (`settings.service_tenant` или `DELNO_SERVICE_TENANT_SLUG`)
- Календарь, почта и видеовстречи считаются подключёнными только после успешной пробы с кредами из сейфа (чтение событий, SMTP-вход, проверка токена). Флаг `enabled` больше не означает «подключено». Флоу: выбор провайдера, форма с примером `ivan@example.ru`, статус connected/failed


### Security
- MCP: `X-Delno-Run-Id` больше не является самостоятельным доступом к инструментам. Привязка запуска требует ключ этой же компании; чужой профиль и несовпадающий run token отклоняются.


### Fixed
- **Ava without script/tools**: restored `/v1/telephony/calls/tool` + `voice_tools` (was 404 — Ava could not list tools or read KB). Inbound start now returns `secretary` (script/greeting/tools). Calendar check/create tools wired for in-call use
- **Dual Mango SIP registration** shredded Ava audio (two Stasis per call). `apply_mango_sip_server` now disables legacy shared `mango-registration` whenever any `delno-tenant-*.conf` exists (on apply + service start). Multi-tenant canon: one Mango account → one `delno-<slug>-reg` only
- **Inbound Ava route**: API again returns `voice_agent_slug` + resolves by `trunk_id` (Codex multi-tenant path). Without it Asterisk AGI set `DELNO_ROUTE_OK=0` → Busy («линия не настроена») even when SIP was Registered. Bridge passes trunk/DID candidates; `phones.provision` writes `voice_agent_slug` (`default` for QL, `delno_<uuid>` otherwise) + QL `trunk_aliases: [mango-trunk]`
- Hermes telephony: after `phones.provision`, do **not** reopen SIP form when THIS tenant is already Registered — go to test call / Ava script instead of the DID↔SIP loop
- Hermes **Draft First**: тонкий tool `full_message` со словом «черновик»/CTA больше не перехватывает ответ — в чат подставляется полный `office_loop.kb_draft` с секциями `##`
- Hermes инструкции (SOUL / onboarding / Nous mission / ONBOARDING_FULL_SCRIPT): жёстко — после сбора черновик **обязан** быть в том же ответе целиком; статус-stub без `##` = провал хода
- Hermes Draft First hard gate: `prefer_pending_kb_draft_reply` на **каждом** `_finish_diy`; DIY «покажи черновик» отдаёт полный draft без Nous; stub с <3 секций `##` всегда заменяется телом

### Changed
- **Mango SIP multi-tenant (battle)**: любой tenant / любой аккаунт Mango. Host apply helper пишет отдельную PJSIP registration+endpoint в `pjsip.d/` (`delno-<slug>-*`); probe/apply идут с `tenant_slug`. Убран dogfood-гейт `ASTERISK_SIP_APPLY_TENANT_SLUG`. Онбординг: DID → SIP → Registered (без подстановки чужих/QL номеров). Форма: логин `аккаунт/сотрудник`.

### Added
- Hermes onboarding canon: `docs/hermes-nous/ONBOARDING_FULL_SCRIPT.md` — goal/tariff/skip/Draft First сценарий (Codex review)

- Hermes **Draft First & Knowledge Enrichment**: после `office.build_kb_draft` сразу полный черновик в чате + три действия (сохранить / обогатить поиском / доработать); «обогати» ≠ confirm (DIY rebuild + agent block); Nous thin-status → подстановка draft; SOUL / onboarding / Nous mission
- Hermes **Помощь**: кнопка в шапке чата фиксирует переписку + office_loop/setup (без паролей) в `hermes.help_request`; ack в чате; список для owner `/v1/operator/help` и platform admin `/v1/admin/help-requests`
- Hermes KB from attachments: image (КП / презентация / прайс via vision) or file (PDF/DOCX/TXT) → extract → `office.build_kb_draft` free_text; DIY keeps media (Nous text-only); SOUL / onboarding skill document the scenario
- Hermes deep KB onboarding: `office.build_kb_draft` — multi-page site crawl, Telegram/Instagram/VK/MAX harvest, open-web enrichment by company profile, structured draft + clarifying questions; DIY URL path and setup intents use draft co-build (not shallow auto-publish) when KB is missing; SOUL / onboarding skill / Nous mission updated
- Hermes web.research: on `url_unreachable` suggest a reachable near-match host (e.g. `quntumpayouts.ru` → `quantumpayouts.ru`) instead of a bare DNS error
- Hermes instructions (SOUL / onboarding skill / Nous mission / DIY system): commercial KB playbook — `office.build_kb_draft`, show services/ICP/pricing/terms/FAQ draft in reply; forbid research→import→confirm stub as a substitute
- Hermes: company URL / «собери·обогати базу» goes to the **agent loop** (Nous/tool agent), not DIY web-research robot shortcuts
- Hermes «обогати базу»: agent acts as commercial director — browser max research on topic → strong company profile in reply (SOUL / skill / mission)
- Hermes **any-N companies** multiplex pool: combat default is **one** gateway (`delno-hermes-pool` / worker `pool`); companies under `workers/pool/profiles/<profile_id>`; API `/p/<profile_id>/v1/...`; capacity `HERMES_WORKER_MAX_PROFILES` (default 256); dogfood A/B retired (offline); optional second worker only with `HERMES_ENABLE_EXTRA_WORKERS=1`
- Hermes multiplex layout + bootstrap `--also` (superseded dogfood dual A/B capacity=1)
- Hermes multi-tenant placement map: `hermes_workers` + `hermes_profiles` + `hermes_run_bindings` (tenant → profile → worker). Pool exhausted → `provisioning`/`unavailable`, never silent fallback to worker A / `HERMES_NOUS_RUNTIME_URL`. Admin assign + placement snapshot; MCP auth via `X-Delno-Run-Id` binding; owner `/provision` no longer accepts client `runtime_base_url`; `tool_ids` clamped to pack
- Hermes worker-visible profile homes under `HERMES_PROFILES_ROOT` (shared volume API↔runtimes); entrypoint binds `HERMES_PROFILE_ID`; bootstrap script pins demo/QL; stale `agent_runs` reconciler (+ admin endpoint + background ticker); compose no longer lets tenant-b inherit tenant-a `DELNO_MCP_KEY`
- Scheduled tasks with ``hermes_nous_runtime`` use upstream ``create_run`` (no silent DIY); MCP ``DELNO_MCP_STRICT`` + profile-id mismatch guard; offline ``isolation_placement_smoke.py``; Hermes lab mem/pids limits
- Hermes scheduled поручения: `hermes.tasks_create/list/pause/resume` + DIY («проверяй заявки каждый час»); API background ticker runs due tasks via the tool agent; `/v1/hermes-nous/tasks/tick` for manual kick
- Hermes browser research: pasted URL / «зайди на сайт» runs `web.research` (browse + same-host crawl + optional search) and answers from the live dossier — visible in thinking as page visits; Playwright Chromium in API image
- Hermes composer: live dictation (browser word/phrase interim + rolling Whisper ticks while speaking)
- Hermes chat: Claude-style live «Думаю…» before the reply (not a post-hoc checklist)
- Hermes Telegram/MAX dual-path chooser: ask bot token vs QR (Telegram Web-style), pros/cons, step-by-step bot creation, then vault form; QR starts `pending_qr` session with honest status until live QR worker

### Fixed
- Hermes virtual onboarding E2E test: KB draft→confirm→phone DID→SIP form on «делай»→vault save (site/social/text routing covered)

- Hermes KB onboarding inputs: site URL, social URL (TG/IG/VK/MAX), free-text company blurb, or mix — all route to `office.build_kb_draft` as agent work; message residual prose merges into free_text; SOUL/skill document the three scenarios (no extra social setup; login-wall = honest gap)
- Hermes telephony prompts: after DID → open SIP form in the same turn; on Mango Rejected → `credentials.open_form` again (never «проверьте пароль» without the form); SOUL / onboarding / Nous bridge / setup hints updated
- Hermes «делай / продолжай / давай»: treat as act-now on current `setup_next` — open the vault form (SIP) or run the next tool instead of re-narrating the path; SOUL / onboarding skill / DIY match updated
- Hermes `phones.provision` confirm: no more dead card + raw `phone_provisioned` bubble — RU next-step reply, SIP form, suggestion chips, verbal «да» confirms the open card, and a follow-up setup turn continues telephony instead of hanging
- Hermes bottom suggestion chips: after every cabinet/Nous reply Hermes forms `suggested_actions` from tool chips, pending KB draft (confirm/enrich), or `setup_status` next steps — so the UI chips under the reply stay like before even when the LLM path omitted them
- Hermes onboarding playbook: per-step/per-tool scenario (show → ask → confirm → apply); block `hermes.setup_mark`/upload/phone/form in the same turn as `office.build_kb_draft` so the commercial profile is shown before any confirm card
- Hermes mic dictation UX: one tap starts live words in the composer (browser interim + faster Whisper ticks), pulsing mic + level waves while listening, tap again / X stops without sending; header mic uses the same dictate path (not voice-dialog)
- Hermes onboarding: «положи в кб» commits via `office.confirm_kb_draft` (no second upload confirm card); `upload_knowledge_snippet` marks `kb_ready` so «давай дальше» advances to connectors instead of re-proposing the same KB add
- Hermes agent final answer: removed hard `max_tokens=900` that crushed commercial KB drafts into a status blurb; KB turns now get up to 24k completion tokens; if the model still summarizes, surface `office.build_kb_draft` text; `get_knowledge` returns office_loop draft when published KB is empty («покажи что нашёл»)
- Hermes empty-state orb: size via `--mount-size` clamp (layout box = visual box) and full-width flex center under the headline — no hardcoded 120px scale box; rebuild `delno-web` so app.dlno.ru picks it up
- Website import: do not stop at a single short `<p>` — fall back to full visible page text (li/div) so marketing sites like Quantum Payouts yield real KB, not only meta description

- Hermes cabinet: when ``hermes_nous_runtime`` is on but profile/worker missing, return honest ``engine=hermes_unavailable`` — no silent DIY reply posing as Hermes
- Hermes tenant isolation: sticky runtime slots (tenant-a / tenant-b) so each cabinet has its own HERMES space + MCP key — shared ``DELNO_MCP_KEY`` no longer makes one tenant see another's ``setup_status``. Bridge grounds Nous with per-tenant FACTS; new registrations assign an isolated slot. Placement table is now source of truth over env default URL
- Cold-start office status: platform upstream ``configured: true`` (mail/calendar/files/conference Docker) no longer looks like the tenant already set them up; Hermes only treats ``tenant_usable`` / ``checks.*.ok`` as ready. Global Mango Registered is ignored until this cabinet has SIP in vault. New self-service/admin tenants start with empty hermes/connectors + welcome phase
- Hermes multi-step agent: compound «по шагам / план / сайт+KB+…» no longer stolen by DIY shortcuts (incl. bare «настрой» → Telegram); routes to in-API LLM tool loop with plan→tools→report
- DIY Hermes turns now persist to conversation history (tab switch / reload no longer wipes the chat)
- Hermes media DIY: «сгенерируй простую картинку» (adverb between verb and noun) now matches `_wants_media_generation` and hits `generate_image` instead of a Nous dead-end during connectors phase
- Hermes setup progress («что дальше» / «настроим офис») on vault steps (`need_sip`, telegram, max, files) opens `pending_credential_form` instead of a Nous text waffle; post-save «SIP сохранён… что дальше» still skips the form
- Connector readiness vs tools_first: enabled + reachable upstream is usable for mail/calendar/conference (no longer blocked on missing SMTP/CalDAV/`tenant_account_verified`)
- Voice Whisper fallback: `STT_EMPTY` / silence no longer kills the dialogue session — soft-retry listen instead of error stop
- Ava toolkit: `script_ready` + detail «сценарий готов/не задан» (was missing after phone-only checks)
- Telegram/MAX/files connect intents («подключи телеграм») open vault forms without requiring «открой форму» wording
- hermes_ops: Telegram marked optional (like MAX) so office can reach ready/conduct without a BotFather token; form CTA remains for when the owner connects later
- Conduct DIY: «предложи слоты календаря» hits `suggest_calendar_slots` directly (Nous often claimed the tool was unavailable)
- Conduct DIY: «создай видеовстречу / Telemost» hits `create_conference` (Nous asked for Telemost login instead of the stub tool)
- Conduct DIY: «отправь письмо на user@…» hits `send_mail_draft` (Nous claimed the tool unavailable)
- Chat attachments: PDF/DOCX/XLSX text via brain extract (same path as onboarding upload), not raw utf-8 garbage
- Conduct DIY: `hermes.health` / `crm.funnel` on clear status/funnel asks; Nous instructions insist on calling granted tools by name
- Office health: do not flag `phone.sip_login_partial` when live SIP probe is Registered (slash heuristic only when registration fails)
- Conduct DIY: `phones.list` / `billing.summary` (+ SIP registration asks → `hermes.health`) — Nous was calling bare names / terminal instead of MCP
- Hermes runtime: seed `mcp_servers.delno_office` → `http://delno-api:8020/v1/mcp` with `${DELNO_MCP_KEY}`; bridge instructions require exact `mcp__delno_office__*` (dots→underscores); Dockerfile installs `--extra mcp`
- Conduct DIY: `get_knowledge` for clear KB asks (Nous was routing to hosted greptile_mcp instead of delno_office)
- Conduct DIY: `hermes.capabilities` for connector/tool inventory asks (Nous used bare name + hallucinated readiness)
- Conduct DIY: `files.cloud_status` for «какие облака подключены» / cloud disk inventory
- Conduct: «подключи Яндекс.Диск» opens `files_yadisk` vault form even after setup_complete (was stolen by cloud-status DIY)
- Conduct: «какие облака подключены» stays on `files.cloud_status` DIY (form connectish no longer matches participle «подключены»)
- Conduct DIY: `calls.list` for «покажи звонки / история звонков» (Nous often skipped MCP)
- Conduct DIY: `telephony.script_get` / `script_propose` / `script_save` for Ava secretary script asks

### Changed

- Cloud4Box channel-curate: use host `HTTPS_PROXY` (same as delno) for `api.telegram.org`; keep a single getUpdates owner (`TELEGRAM_CURATE_ENABLED=false` on qo-text-bot when systemd `channel-curate` runs)
- Onboarding tool pack includes `generate_image` so media works before office `ready` (DIY fast-path still preferred)
- Onboarding pack + office-loop CTA: `office.connector_set` for hermes_ops mail/calendar/conference steps

### Added
- Hermes onboarding canon: `docs/hermes-nous/ONBOARDING_FULL_SCRIPT.md` — goal/tariff/skip/Draft First сценарий (Codex review)

- Hermes tool `office.connector_set` — enable/disable tenant connectors with probe + readiness

### Added
- Hermes onboarding canon: `docs/hermes-nous/ONBOARDING_FULL_SCRIPT.md` — goal/tariff/skip/Draft First сценарий (Codex review)

- Hermes cabinet ChatGPT-class UI: empty state «Чем помочь?», refined composer, markdown/images in bubbles, toolkit panel (Ava telephony + connectors + generate_image)
- Hermes media: `generate_image` tool (OpenAI Images); video attachments (mp4/webm/mov) with Whisper audio transcript; `/v1/hermes-nous/toolkit`
- Voice dialogue: Whisper server fallback when browser SpeechRecognition fails; bridge polls `/v1/runs` for interactive replies
- Hermes night hardening: image-gen intents route to DIY `generate_image` (proxy models `gpt-image-1-mini` / `chatgpt-image-latest` + direct fast-path); Ava toolkit detail as readable RU status; user bubbles show video previews
- Hermes PRODUCT_LOOP focus: office-loop reads `kb` check correctly; incomplete setup uses onboarding tool pack; empty/CTA/copy push «настроим офис → KB → тулзы»; KB draft confirm in panel; Nous instructions/SOUL = employee onboarding loop
- Hermes logic align: KB confirm → `hermes_ops.mark_setup_progress` (`settings.hermes`, not `hermes_nous`); onboarding pack includes `hermes.setup_mark`; auto-welcome no longer fakes «вот ссылка на сайт»
- Office-loop CTA/headline follow `hermes_ops.next_steps`; Nous run gets `setup_next` context so after KB it steers to phone/SIP, not «импортируй KB»
- Hermes vault UX: DIY `credentials.open_form` fast-path returns `pending_credential_form` (Nous text cannot surface the card); phone CTA opens mango_sip; panel shows hermes_ops `setup_next`
- Hermes phone micro-steps from `hermes_ops` detail: `need_sip` → form, `need_did` → phones.provision CTA, `need_reg` → registration check (no form loop)
- Onboarding tool pack includes `phones.*` + telephony script tools so Nous can close hermes_ops phone after KB; bridge passes `setup_next.substep` into run instructions
- C4B: fixed `delno-api` `extra_hosts` so `host.docker.internal` resolves again (SIP probe / Registered status for hermes_ops phone)
- SOUL.md: hermes_ops phone micro-steps (`need_sip` / `need_did` / `need_reg`); Dockerfile now COPY `hermes_runtime` so provision seeds templates in the API image
- Office-loop CTA for hermes_ops `telephony_script` after phone (Ava script_get/save, no SIP/KB regression)
- Whisper STT: drop known silence hallucinations (subtitle credits / thanks-for-watching) as `STT_EMPTY` so mic fallback does not invent chat text
- Vault form `telegram_bot` + DIY `credentials.open_form` for hermes_ops Telegram step; save calls `connect_telegram_branded`
- Vault form `max_bot` similarly → `connect_max_branded`
- Office-loop CTA for `files` prefers `credentials.open_form` `files_yadisk` (RF default)
- Bridge/SOUL: hermes_ops telegram / max / files steps steer to the matching vault form
- Hermes Nous: `lead.created` → `events_dispatch.on_lead_created` (durable AgentTask + queued AgentRun when `hermes_nous_runtime` on)
- Hermes Nous: detailed sqlite integration suite (`test_hermes_nous_integration.py`) — A/B run tokens, MCP fail-closed tool call, KB confirm, bridge runs+fallback, flag gate, hermes profile without long-lived key
- Hermes runtime Dockerfile: Python 3.14 + `uv sync --frozen --extra messaging`; lab smoke A/B on `:18642`/`:18643` (`scripts/lab_smoke.sh`); verified live `/v1/runs` → `completed` on C4B lab
- Hermes Nous P0–P5 implementation: office-loop/KB draft, tool packs, agent_tasks migration, Hermes UI path+tasks panels, channels/scale stubs
- Hermes Nous `MASTER_PLAN.md`: unified product+isolation+UI sequence (P0–P5)
- Hermes Nous product north star: `docs/hermes-nous/PRODUCT_LOOP.md` (онбординг → KB → тулзы → дирижирование)
- DELNO Hermes Nous Stage 0: pinned `hermes-agent` v0.23.1 runtime scaffold, per-tenant `HERMES_HOME` provision, scoped MCP run tokens, feature flag `hermes_nous_runtime`, bridge `/v1/hermes-nous/*` (DIY cabinet loop remains fallback)

- Outreach: отраслевые пакеты писем (ломбарды, МФО, trade-in, гиг, вторсырьё) с 3-шаговыми цепочками
- Юридический футер + «Отписаться» / List-Unsubscribe в шаблонах; презентация PDF на 1-м письме
- API `GET/POST /api/packs` (+ apply) и вкладка «Кампания» в UI (Console embed + standalone)
- Из Outreach: кнопка «Задание на звонок» → вкладка пульта через postMessage
- Цепочки по playbook ломбардов: 5 касаний (дни 0/3/6/10/15), позиционирование «платёжная инфраструктура + подбор банка»; тот же каркас для МФО / trade-in / гиг / вторсырьё
- Playbook: `outreach/content/playbooks/lombards.md`
- Письма: продающие хуки + **жирные** акценты; «не посредник — tech-партнёр, прямые договоры с банками, сильные ставки по рынку»
- Приветствие: ФИО руководителя / «Уважаемый руководитель»; при rebuild очереди подставляется director из DaData/Bitrix
- UI: прокрутка длинных textarea в iframe Outreach
- Кампания: редактируемая подпись (`OUTREACH_SIGNATURE` / `{signature}`), телефон из формы в превью и письме
- Микрологотип Quantum Labs в шапке HTML-письма + загрузка/сброс (`/api/brand/logo`, `assets/brand/logo-mark.png`)
- Outreach: HTML-превью кампании показывает body письма (не пустой белый блок); колесо мыши в полях iframe надёжнее
- Кампания: живое превью подписи + кнопка «Применить контакты» (телефон/компания/сайт сразу в подпись и settings)
- HTML-подпись: микрозначки сайт / почта / телефон (`assets/brand/icons/*.png`)
- Кампания: загрузка/замена PDF-презентации по отрасли (`/api/packs/{id}/presentation`, хранение в `data/presentations/`)
- Кампания: разовое тестовое письмо на указанный адрес (сохраняет поля → `/send-one`, с PDF по флажку)
- Письма: universal callback CTA — inline form + bulletproof кнопка (Gmail) + mailto fallback; one-screen landing

### Changed

- Console UI: единый тонкий шрифт Manrope, компактные кнопки, понятнее подписи на пульте
- Вкладка «Задание на звонок»: режимы «своя тема» / «база знаний», русские подписи tools, автосборка сценария
- Outreach UI: полностью в стиле «Задание на звонок» — surface/поля/mode-cards, акцент Console, Кампания первой вкладкой; Рассылка / Очередь / Настройки тем же паттерном
- Outreach «Отчёт»: доли / воронка / по дням / пояснения / последние письма — в панелях с тонкой разлиновкой
- Отраслевые пакеты: финал писем через `{signature}` вместо жёсткой подписи; HTML — `{logo_header}` + корректный `{phone_line}`

## [0.2.0] — 2026-08-20

### Added
- Hermes onboarding canon: `docs/hermes-nous/ONBOARDING_FULL_SCRIPT.md` — goal/tariff/skip/Draft First сценарий (Codex review)

- `console/` — Quantum Console как единый **пульт** секретаря (`:8013`)
  - вкладка «Пульт»: автолиния входящих, робот, outreach/campaign glance, последние звонки
  - API `GET/POST /api/line` (AstDB `quantum/inbound_line`)
  - dialplan `from-mango`: при `off` — Busy без Stasis/OpenAI
  - health calendar / conference / files / knowledge
- В git выгружены office-сервисы с прода (код без venv/секретов/БД):
  - `knowledge/` → `/opt/ava-knowledge`
  - `calendar/` → `/opt/ava-calendar`
  - `conference/` → `/opt/ava-conference`
  - `files/` → `/opt/ava-files`
  - `sheets-campaign/` → `/opt/ava-sheets-campaign`
- `CHANGELOG.md`, `CONTRIBUTING.md`, правила версионирования в `AGENTS.md`

### Changed

- `README.md` / `docs/PROD_MAP.md` / `AGENTS.md` — карта сервисов и пульта

## [0.1.0] — 2026-08-20

### Added
- Hermes onboarding canon: `docs/hermes-nous/ONBOARDING_FULL_SCRIPT.md` — goal/tariff/skip/Draft First сценарий (Codex review)

- Первичный импорт `outreach/`, `mailer/`, `text-bot/`, `docs/`

# 2026-11-16

- 2026-11-18: deployed Gate 2 Owner memory to production behind tenant flags. Verified backup restoration, real Hermes E2E A–H, personal isolation, memory erasure, and Gate 1 MCP smoke. Enabled and verified the Quantum Labs owner profile; other tenants remain disabled pending their own checks.

- 2026-11-18: extended Gate 2 Owner Hermes memory to the real cabinet chat path; added curated tenant/user-scoped facts, correction and erasure controls, transcript ownership and a memory panel. Staged validation and production rollout remain pending.

- 2026-11-17: started Gate 2 with bounded, actor-scoped recall of completed Owner Hermes dialogues; added a PostgreSQL migration and APIs to inspect and clear the recalled history. Disabled by default until staged validation.

- 2026-11-17: fixed Gate 1 scoped MCP identity propagation through Hermes Session Authority admissions; added regression coverage for concurrent admitted turns and profile isolation. Production validation details are in `docs/AGENT_CHANGE_REGISTER.md`.

- 2026-11-17: started DELNO-owned calendar and shared appointment flow for voice, Telegram/MAX and cabinet; audit of office tools restored from the Beget backup in `docs/DELNO_OFFICE_TOOL_INVENTORY_2026-11-17.md`.

- Restored DELNO Hermes OpenAI egress: re-added the missing `inbound-grok-minsk → up-vpn1` routing rule for the existing 10808 proxy. Verified OpenAI 200 and live Hermes/MCP setup-status calls for two separate audit tenants; details and rollback in `docs/AGENT_CHANGE_REGISTER.md`.

