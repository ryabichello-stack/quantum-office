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


def test_compose_max_text_strips_tg_footer(monkeypatch):
    monkeypatch.setenv("MAX_CURATE_CHANNEL_LINK", "https://max.ru/join/example")
    monkeypatch.setenv("MAX_CURATE_CHANNEL_TITLE", "Заметки эпохи")
    monkeypatch.delenv("MAX_CURATE_SIGNATURE", raising=False)
    html = '<b>Новость</b>\n\n📣 <a href="https://t.me/epoch_z">Заметки эпохи</a>'
    out = max_curate.compose_max_text(html)
    assert "Новость" in out
    assert "t.me/epoch_z" not in out
    assert "max.ru/join/example" in out
    assert "📣" in out


def test_compose_max_empty_body_footer_only(monkeypatch):
    monkeypatch.setenv("MAX_CURATE_CHANNEL_LINK", "https://max.ru/join/example")
    monkeypatch.setenv("MAX_CURATE_CHANNEL_TITLE", "Заметки эпохи")
    out = max_curate.compose_max_text("")
    assert out.startswith("📣")
    assert "max.ru/join/example" in out


def test_status_shape(monkeypatch):
    monkeypatch.setenv("MAX_CURATE_BOT_TOKEN", "tok")
    monkeypatch.setenv("MAX_CURATE_CHAT_ID", "-42")
    monkeypatch.setenv("MAX_CURATE_CHANNEL_LINK", "https://max.ru/join/x")
    st = max_curate.status()
    assert st["enabled"] is True
    assert st["chat_id"] == "-42"
    assert st["has_token"] is True
    assert "token" not in st  # never expose secret
