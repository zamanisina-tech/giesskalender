"""Verify that the development server applies its allowlist to GET and HEAD."""
import urllib.error
import urllib.request

import pytest


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_dev_server_checks_allowed_files_for_get_and_head(server, method):
    with urllib.request.urlopen(urllib.request.Request(server + "/app/index.html", method=method)) as res:
        assert res.status == 200
        assert res.headers["X-Content-Type-Options"] == "nosniff"
        assert bool(res.read()) == (method == "GET")

    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(urllib.request.Request(server + "/README.md", method=method))
    assert err.value.code == 404
