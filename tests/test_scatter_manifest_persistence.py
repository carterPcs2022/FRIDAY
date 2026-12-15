"""tests/test_scatter_manifest_persistence.py -- the scatter manifest has
to outlive the container.

Shards live off-box (Turso, Gist, ...) but the manifest, the encrypted map
of which node holds which shard, was only written to local disk. A
redeploy wiped it and reassemble() answered "No scatter manifest found"
even though every shard was still intact. Same bug class as the goals and
token fixes: mirror to Turso, restore when local disk is empty.
"""
import pytest

import core.scatter as scatter_mod
from core.scatter import ScatterEngine


class FakeTurso:
    """In-memory stand-in for the Turso kv client."""
    def __init__(self, configured=True):
        self.configured = configured
        self.store = {}

    def is_configured(self):
        return self.configured

    def ensure_kv_table(self, table):
        pass

    def kv_set(self, table, key, data):
        self.store[(table, key)] = data

    def kv_get(self, table, key):
        return self.store.get((table, key))


@pytest.fixture
def engine(monkeypatch, tmp_path):
    monkeypatch.setattr(scatter_mod, "BASE_DIR", tmp_path)
    fake = FakeTurso()
    monkeypatch.setattr(scatter_mod, "turso", fake)
    eng = ScatterEngine()
    eng._alert = lambda msg: None
    eng.fake = fake
    return eng


class TestManifestMirror:

    def test_mirror_writes_the_encrypted_blob_to_turso(self, engine):
        engine._mirror_manifest(b"\x00\x01encrypted-bytes")
        row = engine.fake.store[(scatter_mod.MANIFEST_TABLE, scatter_mod.MANIFEST_KEY)]
        assert row["b85"]

    def test_mirror_is_skipped_when_turso_unconfigured(self, engine):
        engine.fake.configured = False
        engine._mirror_manifest(b"abc")
        assert engine.fake.store == {}

    def test_a_turso_failure_never_breaks_scatter(self, engine, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("turso down")
        monkeypatch.setattr(engine.fake, "kv_set", boom)
        engine._mirror_manifest(b"abc")  # must not raise


class TestManifestRestore:

    def test_restored_from_turso_when_local_disk_is_empty(self, engine):
        """The actual redeploy scenario."""
        blob = b"salt-and-encrypted-manifest"
        engine._mirror_manifest(blob)
        assert not engine.MANIFEST.exists()

        assert engine._ensure_manifest_local() is True
        assert engine.MANIFEST.read_bytes() == blob

    def test_local_copy_is_never_overwritten(self, engine):
        engine._mirror_manifest(b"old-remote")
        engine.MANIFEST.write_bytes(b"fresh-local")
        assert engine._ensure_manifest_local() is True
        assert engine.MANIFEST.read_bytes() == b"fresh-local"

    def test_false_when_neither_local_nor_turso_has_one(self, engine):
        assert engine._ensure_manifest_local() is False

    def test_false_when_turso_unconfigured_and_no_local(self, engine):
        engine.fake.configured = False
        assert engine._ensure_manifest_local() is False

    def test_a_turso_read_failure_degrades_to_false(self, engine, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("turso down")
        monkeypatch.setattr(engine.fake, "kv_get", boom)
        assert engine._ensure_manifest_local() is False


class TestEndToEndSurvivesARedeploy:

    def test_scatter_then_wipe_local_disk_then_reassemble(self, engine, monkeypatch):
        """Scatter, delete memory/scatter/manifest.enc (what a redeploy
        does), and the payload still comes back."""
        from services import scatter_nodes

        class MemNode(scatter_nodes.ScatterNode):
            def __init__(self, name):
                self.name = name
                self.blobs = {}
            def available(self):
                return True
            def upload(self, index, data):
                ref = f"{self.name}_{index}"
                self.blobs[ref] = data
                return ref
            def download(self, ref):
                return self.blobs.get(ref)

        nodes = [MemNode(f"N{i}") for i in range(5)]
        monkeypatch.setattr(scatter_nodes, "get_nodes", lambda: nodes)

        tok = engine.request_scatter("correct horse")["confirm_token"]
        result = engine.scatter("correct horse", tok)
        assert result["ok"] is True

        engine.MANIFEST.unlink()  # the redeploy

        out = engine.reassemble("correct horse")
        assert out["ok"] is True
        assert out["shards_recovered"] >= engine.shards_thresh
