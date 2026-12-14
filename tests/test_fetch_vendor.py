"""Regression tests for the vendor installer."""
import hashlib
import io
import json

import pytest

import fetch_vendor


@pytest.fixture
def vendor(tmp_path, monkeypatch):
    relative = "app/vendor/test.wasm"
    dev_only = "build-cache/models/test.json"
    lock = tmp_path / "vendor.lock.json"
    expected = hashlib.sha256(b"approved bytes").hexdigest()
    lock.write_text(json.dumps({relative: expected, dev_only: "existing digest"}))
    monkeypatch.setattr(fetch_vendor, "ROOT", tmp_path)
    monkeypatch.setattr(fetch_vendor, "LOCK", lock)
    monkeypatch.setattr(fetch_vendor, "ASSETS", [("https://example.invalid/test.wasm", relative)])
    monkeypatch.setattr(fetch_vendor.sys, "argv", ["fetch_vendor.py", "--runtime"])
    return tmp_path / relative


@pytest.mark.parametrize("payload,status", [(b"approved bytes", 0), (b"incorrect bytes", 2)])
def test_download_is_verified_before_destination_becomes_visible(vendor, monkeypatch, payload, status):
    monkeypatch.setattr(fetch_vendor.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(payload))
    original_hash = fetch_vendor.sha256

    def hash_unpublished_file(path):
        assert not vendor.exists()
        return original_hash(path)

    monkeypatch.setattr(fetch_vendor, "sha256", hash_unpublished_file)
    assert fetch_vendor.main() == status
    assert list(vendor.parent.iterdir()) == ([vendor] if status == 0 else [])
    if status == 0:
        assert vendor.read_bytes() == payload


def test_interrupted_download_cleans_up_temporary_file(vendor, monkeypatch):
    class InterruptedResponse(io.BytesIO):
        def read(self, size=-1):
            if self.tell():
                raise OSError("connection interrupted")
            return super().read(size)

    monkeypatch.setattr(fetch_vendor.urllib.request, "urlopen", lambda *args, **kwargs: InterruptedResponse(b"partial bytes"))
    with pytest.raises(OSError, match="connection interrupted"):
        fetch_vendor.main()
    assert list(vendor.parent.iterdir()) == []


def test_runtime_relock_preserves_build_asset_digests(vendor, monkeypatch):
    monkeypatch.setattr(fetch_vendor.sys, "argv", ["fetch_vendor.py", "--runtime", "--relock"])
    monkeypatch.setattr(fetch_vendor.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(b"new bytes"))
    assert fetch_vendor.main() == 0
    lock = json.loads(fetch_vendor.LOCK.read_text())
    assert lock["app/vendor/test.wasm"] == hashlib.sha256(b"new bytes").hexdigest()
    assert lock["build-cache/models/test.json"] == "existing digest"
