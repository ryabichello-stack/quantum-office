import max_curate


def test_max_disabled_without_creds(monkeypatch):
    monkeypatch.delenv("MAX_CURATE_ENABLED", raising=False)
    monkeypatch.delenv("MAX_CURATE_BOT_TOKEN", raising=False)
    monkeypatch.delenv("MAX_CURATE_CHAT_ID", raising=False)
    assert max_curate.enabled() is False
    assert max_curate.mirror_curated_post("hello").get("skipped") is True


def test_max_explicit_off(monkeypatch):
    monkeypatch.setenv("MAX_CURATE_ENABLED", "false")
    monkeypatch.setenv("MAX_CURATE_BOT_TOKEN", "tok")
    monkeypatch.setenv("MAX_CURATE_CHAT_ID", "-123")
    assert max_curate.enabled() is False


def test_max_auto_on_with_token_and_chat(monkeypatch):
    monkeypatch.delenv("MAX_CURATE_ENABLED", raising=False)
    monkeypatch.setenv("MAX_CURATE_BOT_TOKEN", "tok")
    monkeypatch.setenv("MAX_CURATE_CHAT_ID", "-123")
    assert max_curate.enabled() is True


def test_channel_link_rejects_join_invite(monkeypatch):
    monkeypatch.setenv("MAX_CURATE_CHANNEL_LINK", "https://max.ru/join/example")
    assert max_curate.channel_link() == "https://max.ru/channel_epoch_z"


def test_channel_link_keeps_public(monkeypatch):
    monkeypatch.setenv("MAX_CURATE_CHANNEL_LINK", "https://max.ru/channel_epoch_z")
    assert max_curate.channel_link() == "https://max.ru/channel_epoch_z"


def test_compose_max_html_keeps_markup_and_public_footer(monkeypatch):
    monkeypatch.setenv("MAX_CURATE_CHANNEL_LINK", "https://max.ru/channel_epoch_z")
    monkeypatch.setenv("MAX_CURATE_CHANNEL_TITLE", "Заметки эпохи")
    monkeypatch.delenv("MAX_CURATE_SIGNATURE", raising=False)
    html = (
        '<b>Новость</b>\n\n'
        '📣 <a href="https://t.me/epoch_z">Заметки эпохи</a> | '
        '<a href="https://max.ru/channel_epoch_z">Max</a>'
    )
    out = max_curate.compose_max_html(html)
    assert "<b>Новость</b>" in out
    assert "t.me/epoch_z" not in out
    assert "max.ru/join/" not in out
    assert "https://max.ru/channel_epoch_z" in out
    assert out.count("https://max.ru/channel_epoch_z") == 1
    assert "📣" in out
    plain = max_curate.compose_max_text(html)
    assert "Новость" in plain
    assert "t.me/epoch_z" not in plain


def test_compose_max_empty_body_stays_empty(monkeypatch):
    monkeypatch.setenv("MAX_CURATE_CHANNEL_LINK", "https://max.ru/channel_epoch_z")
    monkeypatch.setenv("MAX_CURATE_CHANNEL_TITLE", "Заметки эпохи")
    assert max_curate.compose_max_html("") == ""
    assert max_curate.compose_max_text("") == ""


def test_mirror_skips_empty_without_media(monkeypatch):
    monkeypatch.setenv("MAX_CURATE_BOT_TOKEN", "tok")
    monkeypatch.setenv("MAX_CURATE_CHAT_ID", "-123")
    monkeypatch.delenv("MAX_CURATE_ENABLED", raising=False)
    result = max_curate.mirror_curated_post("")
    assert result.get("skipped") is True
    assert result.get("reason") == "empty_text_and_media"


def test_status_shape(monkeypatch):
    monkeypatch.setenv("MAX_CURATE_BOT_TOKEN", "tok")
    monkeypatch.setenv("MAX_CURATE_CHAT_ID", "-42")
    monkeypatch.setenv("MAX_CURATE_CHANNEL_LINK", "https://max.ru/channel_epoch_z")
    st = max_curate.status()
    assert st["enabled"] is True
    assert st["chat_id"] == "-42"
    assert st["has_token"] is True
    assert st["channel_link"] == "https://max.ru/channel_epoch_z"
    assert "token" not in st  # never expose secret


def test_prefer_file_for_heavy_video():
    light = {"data": b"x" * 1_000_000, "duration": 30}
    heavy = {"data": b"x" * 50_000_000, "duration": 30}
    long = {"data": b"x" * 5_000_000, "duration": 900}
    assert max_curate._prefer_file_for_video(light) is False
    assert max_curate._prefer_file_for_video(heavy) is True
    assert max_curate._prefer_file_for_video(long) is True


def test_build_edit_payload_caption_only_omits_attachments():
    payload = max_curate.build_edit_payload(text_html="<b>hi</b>")
    assert payload["text"] == "<b>hi</b>"
    assert payload["format"] == "html"
    assert "attachments" not in payload  # omit/null = keep Max media


def test_build_edit_payload_rejects_empty_attachments_list():
    try:
        max_curate.build_edit_payload(text_html="x", attachments=[])
        assert False, "expected ValueError"
    except ValueError as exc:
        assert "attachments=[]" in str(exc) or "refusing" in str(exc)


def test_build_edit_payload_replace_attachments_allows_explicit_list():
    atts = [{"type": "file", "payload": {"token": "t"}}]
    payload = max_curate.build_edit_payload(
        text_html="cap",
        attachments=atts,
        replace_attachments=True,
    )
    assert payload["attachments"] == atts


def test_edit_caption_never_sends_attachments(monkeypatch):
    monkeypatch.setenv("MAX_CURATE_BOT_TOKEN", "tok")
    monkeypatch.setenv("MAX_CURATE_CHAT_ID", "-1")
    monkeypatch.setenv("MAX_CURATE_CHANNEL_LINK", "https://max.ru/channel_epoch_z")
    monkeypatch.delenv("MAX_CURATE_ENABLED", raising=False)

    captured: dict = {}

    def fake_api(method, *, http="GET", params=None, body=None, timeout=30.0):
        captured["http"] = http
        captured["params"] = params
        captured["body"] = body
        return {"ok": True, "result": {"success": True}}

    monkeypatch.setattr(max_curate, "_api_json", fake_api)
    out = max_curate.edit_caption("mid.abc", "<b>Новый</b>")
    assert out.get("ok") is True
    assert captured["http"] == "PUT"
    assert captured["params"]["message_id"] == "mid.abc"
    assert "attachments" not in captured["body"]
    assert captured["body"]["text"]
    assert captured["body"].get("format") == "html"
    assert out.get("kept_attachments") is True


def test_extract_message_mid():
    assert (
        max_curate.extract_message_mid(
            {"message": {"body": {"mid": "mid.ffff123"}}}
        )
        == "mid.ffff123"
    )
    assert max_curate.extract_message_mid({"mid": "mid.x"}) == "mid.x"
