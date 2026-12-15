"""tests/test_voice_fail_closed.py -- speaker verification must fail closed.

The old gate only rejected a *confirmed* mismatch; "not enrolled", "bridge
unreachable" and "bridge error" all fell through to transcription and
command execution, so anyone's voice worked whenever the bridge hiccuped.
Now, whenever verification is required (SPEAKER_VERIFICATION=required, or
unset with a bridge configured), only a positively verified match passes.
"""
import io
from unittest import mock

import pytest

import routes.voice_vision as vv


class FakeResp:
    def __init__(self, payload):
        self._p = payload

    def json(self):
        return self._p


@pytest.fixture
def voice(client, monkeypatch):
    monkeypatch.setattr(vv, "TRANSCRIBE_OK", True)
    calls = {"transcribed": 0}

    def fake_transcribe(audio_bytes, filename=None):
        calls["transcribed"] += 1
        return {"text": "open spotify"}

    monkeypatch.setattr(vv, "transcribe_audio", fake_transcribe)
    monkeypatch.delenv("SPEAKER_VERIFICATION", raising=False)
    monkeypatch.delenv("MAC_BRIDGE_URL", raising=False)

    def post():
        return client.post(
            "/friday/voice/transcribe",
            data={"audio": (io.BytesIO(b"fake-audio"), "clip.webm")},
            content_type="multipart/form-data",
        )

    return post, calls


def _bridge(monkeypatch, payload=None, raises=False):
    monkeypatch.setenv("MAC_BRIDGE_URL", "http://bridge.test")
    if raises:
        monkeypatch.setattr("httpx.post", mock.Mock(side_effect=RuntimeError("down")))
    else:
        monkeypatch.setattr("httpx.post", mock.Mock(return_value=FakeResp(payload)))


class TestFailsClosedWhenBridgeConfigured:

    def test_unreachable_bridge_rejects(self, voice, monkeypatch):
        post, calls = voice
        _bridge(monkeypatch, raises=True)
        body = post().get_json()
        assert body["rejected"] and body["reason"] == "verification_unavailable"
        assert calls["transcribed"] == 0

    def test_not_enrolled_rejects(self, voice, monkeypatch):
        post, calls = voice
        _bridge(monkeypatch, {"verified": False, "match": None})
        body = post().get_json()
        assert body["rejected"] and body["reason"] == "not_verified"
        assert calls["transcribed"] == 0

    def test_confirmed_mismatch_rejects(self, voice, monkeypatch):
        post, calls = voice
        _bridge(monkeypatch, {"verified": True, "match": False, "score": 0.2})
        assert post().get_json()["reason"] == "voice_mismatch"
        assert calls["transcribed"] == 0

    def test_confirmed_match_passes(self, voice, monkeypatch):
        post, calls = voice
        _bridge(monkeypatch, {"verified": True, "match": True})
        assert post().get_json()["text"] == "open spotify"
        assert calls["transcribed"] == 1


class TestModes:

    def test_no_bridge_and_unset_means_verification_not_in_use(self, voice):
        post, calls = voice
        assert post().get_json()["text"] == "open spotify"

    def test_explicit_required_with_no_bridge_rejects(self, voice, monkeypatch):
        post, calls = voice
        monkeypatch.setenv("SPEAKER_VERIFICATION", "required")
        assert post().get_json()["reason"] == "verification_unavailable"
        assert calls["transcribed"] == 0

    def test_explicit_off_lets_an_unreachable_bridge_through(self, voice, monkeypatch):
        post, calls = voice
        monkeypatch.setenv("SPEAKER_VERIFICATION", "off")
        _bridge(monkeypatch, raises=True)
        assert post().get_json()["text"] == "open spotify"

    def test_off_still_blocks_a_confirmed_mismatch(self, voice, monkeypatch):
        post, calls = voice
        monkeypatch.setenv("SPEAKER_VERIFICATION", "off")
        _bridge(monkeypatch, {"verified": True, "match": False})
        assert post().get_json()["reason"] == "voice_mismatch"


class TestLockdownStillNeedsAPositiveMatch:

    def test_lockdown_phrase_dropped_when_not_positively_verified(self, voice, monkeypatch):
        post, calls = voice
        monkeypatch.setenv("SPEAKER_VERIFICATION", "off")
        monkeypatch.setattr(vv, "transcribe_audio", lambda b, filename=None: {"text": "lockdown now"})
        _bridge(monkeypatch, {"verified": False, "match": None})
        assert post().get_json()["reason"] == "lockdown_requires_verified_speaker"
