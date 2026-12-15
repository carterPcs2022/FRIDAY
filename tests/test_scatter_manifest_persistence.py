"""The scatter manifest must survive the local file being wiped.

Shards live off-box (Turso etc.) but the manifest says which shard is
where. It used to exist only as memory/scatter/manifest.enc, which a
redeploy or restart deletes -- leaving shards nothing could reassemble.
These tests pin the Turso mirror, using an in-memory stand-in for the
kv_* helpers so no network is touched.
"""
import pytest

import core.scatter as scatter_mod
from db import turso_http_client as turso


@pytest.fixture
def fake_turso(monkeypatch):
    store = {}
    monkeypatch.setattr(turso, "is_configured", lambda: True)
    monkeypatch.setattr(turso, "ensure_kv_table", lambda table: None)
    monkeypatch.setattr(turso, "kv_get", lambda table, key: store.get((table, key)))
    monkeypatch.setattr(turso, "kv_set",
                        lambda table, key, data: store.__setitem__((table, key), data))
    return store


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(scatter_mod, "BASE_DIR", tmp_path)
    return scatter_mod.ScatterEngine()


def test_manifest_is_mirrored_to_turso(engine, fake_turso):
    engine._store_manifest(b"encrypted-manifest-bytes")
    assert fake_turso, "manifest was not written to Turso"


def test_manifest_survives_local_file_loss(engine, fake_turso):
    engine._store_manifest(b"encrypted-manifest-bytes")
    engine.MANIFEST.unlink()  # what a redeploy does
    assert engine._load_manifest() == b"encrypted-manifest-bytes"
    assert engine.status()["manifest_exists"] is True


def test_falls_back_to_local_when_turso_fails(engine, monkeypatch, fake_turso):
    engine._store_manifest(b"local-copy")

    def boom(*a, **k):
        raise RuntimeError("turso down")

    monkeypatch.setattr(turso, "kv_get", boom)
    assert engine._load_manifest() == b"local-copy"


def test_write_survives_turso_failure(engine, monkeypatch, fake_turso):
    def boom(*a, **k):
        raise RuntimeError("turso down")

    monkeypatch.setattr(turso, "kv_set", boom)
    engine._store_manifest(b"still-saved-locally")  # must not raise
    assert engine.MANIFEST.read_bytes() == b"still-saved-locally"


def test_no_manifest_anywhere_returns_none(engine, monkeypatch):
    monkeypatch.setattr(turso, "is_configured", lambda: False)
    assert engine._load_manifest() is None
    assert engine.status()["manifest_exists"] is False
