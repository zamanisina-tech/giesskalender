"""Regression coverage for catalog loading and reference-download boundaries."""

import base64
import importlib
import io
import json
import os
import socket
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest
from PIL import Image

from conftest import wait_js
from test_e2e import assert_clean, open_app


@pytest.fixture
def reference_builder(monkeypatch):
    monkeypatch.setattr("sys.argv", ["fetch_references.py"])
    return importlib.import_module("fetch_references")


def test_reference_downloader_checks_direct_and_redirect_hosts(reference_builder):
    refs = reference_builder
    start = "https://api.inaturalist.org/v1/observations"
    photo = "https://static.inaturalist.org/photos/1/medium.jpg"
    assert refs.validate_url(start) == start
    assert refs.validate_url("https://static.inaturalist.org:443/photos/1/medium.jpg")
    with pytest.raises(ValueError, match="disallowed URL origin"):
        refs.validate_url("http://api.inaturalist.org/v1/observations")
    with pytest.raises(ValueError, match="disallowed URL origin"):
        refs.validate_url("https://static.inaturalist.org:8443/photos/1/medium.jpg")
    handler = refs.SafeRedirectHandler()
    request = Request(start)
    redirected = handler.redirect_request(request, None, 302, "Found", {}, photo)
    assert redirected.full_url == photo
    with pytest.raises(ValueError, match="disallowed URL origin"):
        handler.redirect_request(request, None, 302, "Found", {}, "https://example.test/photo.jpg")


def test_reference_downloader_closes_redirect_without_reading_it(reference_builder, monkeypatch):
    refs = reference_builder
    connections = [Mock(), Mock()]
    opener = Mock(side_effect=connections)
    monkeypatch.setattr(refs.http.client, "HTTPSConnection", opener)
    redirect, photo = [connection.getresponse.return_value for connection in connections]
    redirect.status = 302
    redirect.getheader.return_value = "/photos/1/medium.jpg"
    photo.status = 200
    photo.read.side_effect = [b"jpeg", b""]
    assert refs.fetch_bytes("https://static.inaturalist.org/photos/1/square.jpg", 4) == b"jpeg"
    redirect.read.assert_not_called()
    connections[0].request.assert_called_once_with("GET", "/photos/1/square.jpg", headers=refs.UA)
    connections[1].request.assert_called_once_with("GET", "/photos/1/medium.jpg", headers=refs.UA)
    for connection in connections:
        connection.close.assert_called_once_with()
    assert [call.args[:2] for call in opener.call_args_list] == [("static.inaturalist.org", 443)] * 2


def test_reference_downloader_does_not_retry_not_found(reference_builder, monkeypatch):
    refs = reference_builder
    connection = Mock()
    response = connection.getresponse.return_value
    response.status = 404
    response.reason = "Not Found"
    opener = Mock(return_value=connection)
    backoff = Mock()
    monkeypatch.setattr(refs.http.client, "HTTPSConnection", opener)
    monkeypatch.setattr(refs.time, "sleep", backoff)

    with pytest.raises(HTTPError) as exc_info:
        refs.fetch_bytes("https://static.inaturalist.org/photos/1/medium.jpg", 4, tries=2)
    assert exc_info.value.code == 404
    opener.assert_called_once()
    connection.close.assert_called_once_with()
    response.close.assert_called_once_with()
    backoff.assert_not_called()


@pytest.mark.parametrize("capture_socket", [True, False], ids=["captured", "response-fallback"])
def test_reference_deadline_shuts_down_detached_socket(reference_builder, monkeypatch, capture_socket):
    refs = reference_builder
    live_socket = Mock()
    response = Mock(status=200, fp=None)
    connection = Mock(sock=live_socket if capture_socket else None)
    if not capture_socket:
        response.fp = SimpleNamespace(raw=SimpleNamespace(_sock=live_socket))
    timer = Mock()
    timer_factory = Mock(return_value=timer)

    def getresponse():
        connection.sock = None
        return response

    def finish_at_deadline(_size):
        _, abort = timer_factory.call_args.args
        abort(*timer_factory.call_args.kwargs["args"])
        return b""

    connection.getresponse.side_effect = getresponse
    response.read.side_effect = finish_at_deadline
    opener = Mock(return_value=connection)
    monkeypatch.setattr(refs.http.client, "HTTPSConnection", opener)
    monkeypatch.setattr(refs.threading, "Timer", timer_factory)

    with pytest.raises(TimeoutError, match="total download deadline"):
        refs.fetch_bytes("https://static.inaturalist.org/photos/1/medium.jpg", 4, tries=2)
    opener.assert_called_once()
    timer.cancel.assert_called_once_with()
    live_socket.shutdown.assert_called_once_with(socket.SHUT_RDWR)
    live_socket.close.assert_called_once_with()
    response.close.assert_called()
    connection.close.assert_called()


def test_reference_deadline_stops_before_reading_headers(reference_builder, monkeypatch):
    refs = reference_builder
    connection = Mock(sock=None)
    timer = Mock()
    timer_factory = Mock(return_value=timer)

    def finish_request_at_deadline(*args, **kwargs):
        _, abort = timer_factory.call_args.args
        abort(*timer_factory.call_args.kwargs["args"])

    connection.request.side_effect = finish_request_at_deadline
    monkeypatch.setattr(refs.http.client, "HTTPSConnection", Mock(return_value=connection))
    monkeypatch.setattr(refs.threading, "Timer", timer_factory)

    with pytest.raises(TimeoutError, match="total download deadline"):
        refs.fetch_bytes("https://static.inaturalist.org/photos/1/medium.jpg", 4)
    connection.getresponse.assert_not_called()
    connection.close.assert_called()
    timer.cancel.assert_called_once_with()


@pytest.mark.parametrize("stage", ["connect", "handshake"])
def test_reference_deadline_shuts_down_socket_during_setup(reference_builder, monkeypatch, stage):
    refs = reference_builder
    raw_socket, tls_socket = Mock(), Mock()
    timer = Mock()
    timer_factory = Mock(return_value=timer)
    address = ("192.0.2.1", 443)
    context = Mock()
    context.wrap_socket.return_value = tls_socket
    monkeypatch.setattr(refs, "SSL_CTX", context)
    monkeypatch.setattr(refs.socket, "getaddrinfo", Mock(return_value=[
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", address),
    ]))
    monkeypatch.setattr(refs.socket, "socket", Mock(return_value=raw_socket))
    monkeypatch.setattr(refs.threading, "Timer", timer_factory)

    def finish_setup_at_deadline(*args):
        _, abort = timer_factory.call_args.args
        abort(*timer_factory.call_args.kwargs["args"])
        raise OSError("setup cancelled")

    if stage == "connect":
        raw_socket.connect.side_effect = finish_setup_at_deadline
        live_socket = raw_socket
    else:
        tls_socket.do_handshake.side_effect = finish_setup_at_deadline
        live_socket = tls_socket

    with pytest.raises(TimeoutError, match="total download deadline"):
        refs.fetch_bytes("https://static.inaturalist.org/photos/1/medium.jpg", 4)
    raw_socket.connect.assert_called_once_with(address)
    live_socket.shutdown.assert_any_call(socket.SHUT_RDWR)
    live_socket.close.assert_called()
    live_socket.sendall.assert_not_called()
    timer.cancel.assert_called_once_with()
    if stage == "connect":
        context.wrap_socket.assert_not_called()
    else:
        context.wrap_socket.assert_called_once_with(
            raw_socket, server_hostname="static.inaturalist.org", do_handshake_on_connect=False,
        )
        tls_socket.do_handshake.assert_called_once_with()


def test_reference_cache_requires_decodable_jpeg(reference_builder, tmp_path):
    image = tmp_path / "inat_1.jpg"
    with io.BytesIO() as data:
        Image.new("RGB", (64, 64), "green").save(data, format="JPEG")
        jpeg = data.getvalue()
    image.write_bytes(jpeg)
    assert reference_builder.is_valid_local_image(image)
    image.write_bytes(jpeg[:-10])
    assert not reference_builder.is_valid_local_image(image)


def test_reference_build_exits_nonzero_on_photo_errors(reference_builder, monkeypatch, tmp_path):
    refs = reference_builder
    data = tmp_path / "app" / "data"
    data.mkdir(parents=True)
    (data / "plants.json").write_text('[{"id": "aloe", "inat": "Aloe", "inat_id": 1}]')
    monkeypatch.setattr(refs, "ROOT", tmp_path)
    monkeypatch.setattr(refs, "REFS", (tmp_path / "refs").resolve())
    monkeypatch.setattr(refs, "N", 1)
    monkeypatch.setattr(refs.time, "sleep", Mock())

    def fetch(url, max_bytes, tries=4):
        if url.startswith("https://api.inaturalist.org/"):
            return json.dumps({"results": [{"photos": [{
                "id": 1, "url": "https://static.inaturalist.org/photos/1/square.jpg",
            }]}]}).encode()
        raise URLError("simulated upstream photo error")

    monkeypatch.setattr(refs, "fetch_bytes", fetch)
    with pytest.raises(SystemExit) as exc_info:
        refs.main()
    assert exc_info.value.code == 1


def test_catalog_requires_alias_list():
    builder = importlib.import_module("build_catalog")
    row = {
        "id": "aloe", "de": "Aloe", "latin": "Aloe vera", "light": "Hell",
        "tip": "Sparsam gießen", "inat": "Aloe vera", "summer": 7, "winter": 14,
        "en": ["Aloe"], "aliases": ["Echte Aloe"],
    }
    builder.validate_species(row)
    for aliases in ("", {"Echte Aloe": True}, None):
        with pytest.raises(ValueError, match="aliases must be a list"):
            builder.validate_species({**row, "aliases": aliases})


def test_prototype_decoder_rejects_malformed_bundles_and_falls_back(page, server):
    def malformed(route):
        # Valid shape and norm, but the ID is absent from the text catalog.
        route.fulfill(json={
            "dim": 512, "scale": 127, "labels": ["unknown_species"], "data": valid_data,
        })

    valid_data = base64.b64encode(bytes([127]) + bytes(511)).decode("ascii")
    page.route("**/app/data/prototypes.json", malformed)
    # This same-origin page does not register a worker, so the route controls the bundle.
    page.goto(server + "/app/data/plants.json")
    result = page.evaluate("""async () => {
        const c = await import('/app/js/classifier.js');
        const base = { dim: 512, scale: 127, labels: ['aloe'] };
        const validLabels = new Set(base.labels);
        const zero = '\\0'.repeat(512);
        const usable = { ...base, data: btoa(String.fromCharCode(127) + zero.slice(1)) };
        const rejected = [
            { ...usable, dim: 511 },
            { ...usable, scale: 126 },
            { ...usable, labels: [''] },
            { ...usable, labels: ['unknown_species'] },
            { ...usable, data: '' },
            { ...usable, data: btoa(zero) },
            { ...usable, data: btoa(String.fromCharCode(64) + zero.slice(1)) },
            { ...usable, data: btoa(String.fromCharCode(127, 127) + zero.slice(2)) },
            { ...usable, data: btoa(String.fromCharCode(128) + zero.slice(1)) },
        ].map(bundle => {
            try { c.decodePrototypes(bundle, validLabels); return false; }
            catch { return true; }
        });
        const loaded = await c.loadClassifier();
        const vector = c.decodePrototypes(usable, validLabels).vecs[0];
        const ranked = await c.classify(null, [], vector);
        return {
            rejected, first: vector[0], dimensions: vector.length,
            fallback: loaded.protos.labels.length === 0,
            rankingCoversTextLabels: ranked.length === loaded.text.labels.length,
            finiteScores: ranked.every(row => Number.isFinite(row.score)),
        };
    }""")
    assert result == {
        "rejected": [True] * 9, "first": 1, "dimensions": 512, "fallback": True,
        "rankingCoversTextLabels": True, "finiteScores": True,
    }


@pytest.mark.parametrize("rollback_fails", [False, True])
def test_prototype_publish_handles_second_rename_failure(monkeypatch, tmp_path, rollback_fails):
    pytest.importorskip("onnxruntime")
    builder = importlib.import_module("build_prototypes")
    plants = tmp_path / "plants.json"
    prototypes = tmp_path / "prototypes.json"
    old_plants = '[{"id": "aloe", "recognize": false}]'
    old_prototypes = '{"labels": []}'
    plants.write_text(old_plants, encoding="utf-8")
    prototypes.write_text(old_prototypes, encoding="utf-8")
    monkeypatch.setattr(builder, "PLANTS", plants)
    monkeypatch.setattr(builder, "PROTOS", prototypes)
    real_replace = os.replace

    def replace(src, dest):
        if dest == prototypes:
            assert json.loads(plants.read_text(encoding="utf-8"))[0]["recognize"]
            raise OSError("second rename failed")
        if rollback_fails and dest == plants and src.read_text(encoding="utf-8") == old_plants:
            raise OSError("rollback rename failed")
        real_replace(src, dest)

    monkeypatch.setattr(builder.os, "replace", replace)
    expected_error = RuntimeError if rollback_fails else OSError
    with pytest.raises(expected_error, match="second rename failed") as exc_info:
        builder.publish_pair('[{"id": "aloe", "recognize": true}]', '{"labels": ["aloe"]}')
    if rollback_fails:
        assert "rollback rename failed" in str(exc_info.value)
    else:
        assert plants.read_text(encoding="utf-8") == old_plants
    assert prototypes.read_text(encoding="utf-8") == old_prototypes
    assert {p.name for p in tmp_path.iterdir()} == {"plants.json", "prototypes.json"}


def test_service_worker_only_caches_canonical_shell_entries(page, server):
    open_app(page, server)
    wait_js(page, "() => navigator.serviceWorker.ready.then(() => true)")
    page.reload()
    wait_js(page, "() => !!navigator.serviceWorker.controller")
    result = page.evaluate("""async () => {
        const name = (await caches.keys()).find(key => key.includes(':shell-'));
        const cache = await caches.open(name);
        const known = 'data/plants.json';
        const variant = known + '?cache-test=1';
        const outsideShell = 'sw.js';
        const statuses = [];
        for (const path of [known, variant, outsideShell]) {
            const response = await fetch(path);
            await response.arrayBuffer();
            statuses.push(response.status);
        }
        return {
            statuses, known: !!await cache.match(known),
            variant: !!await cache.match(variant), outsideShell: !!await cache.match(outsideShell),
        };
    }""")
    assert result == {"statuses": [200, 200, 200], "known": True, "variant": False, "outsideShell": False}
    assert_clean(page, server)
