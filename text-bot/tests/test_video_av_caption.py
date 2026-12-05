import channel_curate
import video_av_caption


def test_av_defaults(monkeypatch):
    monkeypatch.delenv("TELEGRAM_CURATE_AV_CAPTION", raising=False)
    monkeypatch.delenv("TELEGRAM_CURATE_AV_AUDIO_S", raising=False)
    monkeypatch.delenv("TELEGRAM_CURATE_AV_FRAMES", raising=False)
    monkeypatch.delenv("TELEGRAM_CURATE_AV_MAX_VIDEO_MB", raising=False)
    assert video_av_caption.enabled() is True
    assert video_av_caption.max_audio_seconds() == 60.0
    assert video_av_caption.frame_count() == 3
    assert video_av_caption.max_video_bytes() == 120_000_000


def test_av_can_disable(monkeypatch):
    monkeypatch.setenv("TELEGRAM_CURATE_AV_CAPTION", "false")
    assert video_av_caption.enabled() is False


def test_frame_timestamps_spread_across_full_clip():
    stamps = video_av_caption._frame_timestamps(2003.0, 3)
    assert len(stamps) == 3
    assert stamps[0] < stamps[1] < stamps[2]
    # Long clip: sample start / mid / late — not confined to the first ~3 min.
    assert stamps[0] < 200.0
    assert stamps[1] > 800.0
    assert stamps[-1] > 1500.0


def test_owner_thin_quip_detection():
    assert video_av_caption._owner_is_thin_quip("Такер - красавчик)")
    assert video_av_caption._owner_is_thin_quip("🔥")
    assert not video_av_caption._owner_is_thin_quip(
        "Такер о войне с Европой — разбор аргументов."
    )


def test_silence_hallucination_filter():
    assert video_av_caption._looks_like_silence_hallucination(
        "Редактор субтитров А.Синецкая"
    )
    assert not video_av_caption._looks_like_silence_hallucination(
        "Такер говорит про выборы в США"
    )


def test_prepare_body_prefers_av_over_thumb(monkeypatch):
    monkeypatch.setenv("TELEGRAM_CURATE_REWRITE_MODE", "smart")

    calls: list[str] = []

    def fake_av(**kwargs):
        calls.append("av")
        assert kwargs["transcript"].startswith("Такер")
        assert kwargs["frames"]
        return "Такер разбирает политику США — коротко и зло."

    def fake_vision(**kwargs):
        calls.append("vision")
        return "не должно"

    monkeypatch.setattr(video_av_caption, "caption_from_av", fake_av)
    monkeypatch.setattr(channel_curate, "caption_from_vision", fake_vision)

    out = channel_curate.prepare_body(
        source="Такер - красавчик)",
        source_html="",
        openai_api_key="sk-test",
        model="gpt-6.1-terra",
        has_media=True,
        media_bytes=b"thumb",
        media_mime="image/jpeg",
        av_frames=[b"\xff\xd8fakejpg"],
        av_transcript="Такер Карлсон комментирует выборы.",
    )
    assert "Такер" in out
    assert calls == ["av"]


def test_video_blob_from_message():
    assert channel_curate._video_blob_from_message({"photo": [{"file_id": "p"}]}) is None
    vid = channel_curate._video_blob_from_message(
        {"video": {"file_id": "v1", "duration": 10, "file_size": 1000}}
    )
    assert vid and vid["file_id"] == "v1"
    doc = channel_curate._video_blob_from_message(
        {"document": {"file_id": "d1", "mime_type": "video/mp4", "file_name": "x.mp4"}}
    )
    assert doc and doc["file_id"] == "d1"


def test_status_includes_av(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_CHANNEL_BOT_TOKEN", "1:x")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(channel_curate, "DATA_DIR", tmp_path)
    monkeypatch.setattr(channel_curate, "STATE_PATH", tmp_path / "channel_curate.json")
    monkeypatch.delenv("TELEGRAM_CURATE_AV_CAPTION", raising=False)
    st = channel_curate.status()
    assert "av_caption" in st
    assert st["av_caption"]["enabled"] is True
