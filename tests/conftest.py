"""Shared fixtures: a fake SonicBit SDK client that speaks the real wire protocol.

The fake routes ``_request`` calls to payloads captured from my.sonicbit.net (tests/payloads.py)
and reproduces the server behaviour behind the "has no files" bug: a details request whose
body lacks ``hash`` gets HTTP 400 with empty lists.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from copy import deepcopy
from urllib.parse import urlsplit

import pytest
import pytest_homeassistant_custom_component.common  # noqa: F401 - registers plugins
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from sonicbit import SonicBit

from custom_components.sonicbit_sync.const import (
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_STORAGE_PATH,
    DOMAIN,
)
from custom_components.sonicbit_sync.coordinator import SonicBitCoordinator

from . import payloads

MULTI_HASH = payloads.SEEDBOX_LIST["torrents"][0]["id"]
SINGLE_HASH = payloads.SEEDBOX_LIST["torrents"][1]["id"]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let HA load custom_components/<domain> from the repository root."""
    yield


@pytest.fixture(autouse=True)
def block_httpx_network(monkeypatch):
    """No test may open a real HTTP connection through httpx."""
    import httpx

    def _refuse(self, request):
        raise AssertionError(f"unexpected httpx network call to {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _refuse)
    yield


class FakeResponse:
    """Minimal curl_cffi-style JSON response."""

    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload)
        self.headers = {"content-type": "application/json"}
        self.reason_phrase = {200: "OK", 400: "Bad Request", 404: "Not Found"}.get(status_code, "")

    def json(self) -> dict:
        return self._payload


class FakeDownloadResponse:
    """Minimal streaming response: what ``session.get(url, stream=True)`` returns."""

    def __init__(self, body: bytes, status_code: int = 200) -> None:
        self.status_code = status_code
        self._body = body
        self.headers = {"content-type": "application/octet-stream", "content-length": str(len(body))}
        self.closed = False

    def iter_content(self, chunk_size: int | None = None):
        step = chunk_size or 8192
        for i in range(0, len(self._body), step):
            yield self._body[i : i + step]

    def close(self) -> None:
        self.closed = True


class FakeDownloadSession:
    """Stands in for the SDK's curl_cffi session; records every GET."""

    def __init__(self, bodies: dict[str, bytes]) -> None:
        self.bodies = bodies
        self.gets: list[tuple[str, dict]] = []
        self.responses: list[FakeDownloadResponse] = []

    def get(self, url: str, **kwargs) -> FakeDownloadResponse:
        self.gets.append((url, kwargs))
        body = self.bodies.get(url)
        if body is None:
            resp = FakeDownloadResponse(b"<!DOCTYPE html><html><body>404</body></html>", status_code=404)
        else:
            resp = FakeDownloadResponse(body)
        self.responses.append(resp)
        return resp


class FakeSonicBit(SonicBit):
    """Real SDK class with the network replaced by canned wire payloads.

    ``SonicBit.__init__`` would log in through ``Auth.login_session``; the fake overrides
    that and routes every API call through ``_request`` to canned payloads, so no socket
    is ever opened. The resources the SDK builds (torrents, files, downloads, storage)
    are the real ones and reach the fake through the same call paths production uses.
    """

    def __init__(
        self,
        *,
        torrents_payload: dict | None = None,
        details_by_hash: dict[str, dict] | None = None,
        bodies: dict[str, bytes] | None = None,
    ) -> None:
        # Routing state must exist before super().__init__() logs in through _request.
        self.requests: list[tuple[str, str, dict]] = []
        self.deleted: list[tuple[str, bool]] = []
        # Deep copies: the fake mutates the list on delete and tests share the payload module.
        self._torrents_payload = (
            deepcopy(torrents_payload) if torrents_payload is not None else deepcopy(payloads.SEEDBOX_LIST)
        )
        self._details_by_hash = {k.upper(): deepcopy(v) for k, v in (details_by_hash or {}).items()}
        self._bodies = dict(bodies) if bodies is not None else payloads.DOWNLOAD_BODIES

        super().__init__("user@example.com", "not-a-real-password")
        # Downloads go through client.session; hand the real Downloads resource a fake one.
        self.session = FakeDownloadSession(self._bodies)

    def login_session(self):  # noqa: ANN201 - mirrors the SDK signature
        """No network: the fake is logged in from birth (Auth.__init__ calls this)."""
        self._session_gen += 1
        return None

    def _request(self, method, url, **kwargs):  # noqa: ANN001 - mirrors the SDK signature
        path = urlsplit(url).path
        body = kwargs.get("json") or {}
        self.requests.append((method, path, body))
        if path == "/api/auth/login":
            return FakeResponse(200, {"ok": True, "require2fa": False})
        if path == "/api/storage/details":
            return FakeResponse(200, payloads.STORAGE_DETAILS)
        if path == "/api/seedbox/list":
            return FakeResponse(200, self._torrents_payload)
        if path == "/api/seedbox/details":
            infohash = body.get("hash")
            if not infohash:
                # Exact server behaviour for the body PyPI sonicbit 0.4.0/0.5.0 send.
                return FakeResponse(400, payloads.DETAILS_BAD_REQUEST)
            payload = self._details_by_hash.get(infohash.upper())
            if payload is None:
                return FakeResponse(400, {"ok": False, "msg": "Torrent not found", "files": [], "trackers": []})
            return FakeResponse(200, payload)
        if path == "/api/seedbox/control":
            if body.get("action") == "delete":
                for h in body["hashes"]:
                    self.deleted.append((h, bool(body.get("withFile"))))
                self._torrents_payload["torrents"] = [
                    t for t in self._torrents_payload["torrents"] if t["id"] not in body["hashes"]
                ]
            return FakeResponse(200, {"ok": True})
        if path == "/api/drive/list":
            return FakeResponse(200, {"success": True, "errorId": None, "result": []})
        if path in ("/api/seedbox/add", "/api/seedbox/upload"):
            return FakeResponse(200, {"ok": True})
        return FakeResponse(404, {"ok": False, "msg": f"unrouted {path}"})

    def details_requests(self) -> list[dict]:
        return [body for _method, path, body in self.requests if path == "/api/seedbox/details"]


def make_fake(
    details_by_hash: dict[str, dict] | None = None,
    *,
    torrents_payload: dict | None = None,
    bodies: dict[str, bytes] | None = None,
) -> FakeSonicBit:
    """Default fake: both sample torrents are complete with real-shaped details."""
    if details_by_hash is None:
        details_by_hash = {MULTI_HASH: payloads.DETAILS_MULTI, SINGLE_HASH: payloads.DETAILS_SINGLE}
    return FakeSonicBit(torrents_payload=torrents_payload, details_by_hash=details_by_hash, bodies=bodies)


@pytest.fixture
def setup_entry(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> Callable[[FakeSonicBit], Awaitable[tuple[SonicBitCoordinator, MockConfigEntry]]]:
    """Return ``await setup_entry(fake)`` -> (coordinator, entry) with the fake patched in."""

    async def _setup(fake: FakeSonicBit, storage_path=None) -> tuple[SonicBitCoordinator, MockConfigEntry]:
        monkeypatch.setattr(SonicBitCoordinator, "_get_client", lambda self: fake)
        entry = MockConfigEntry(
            domain=DOMAIN,
            title="SonicBit Media Sync",
            data={
                CONF_EMAIL: "user@example.com",
                CONF_PASSWORD: "not-a-real-password",
                CONF_STORAGE_PATH: str(storage_path if storage_path is not None else tmp_path / "library"),
            },
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return hass.data[DOMAIN][entry.entry_id], entry

    return _setup


@pytest.fixture
def library(tmp_path):
    return tmp_path / "library"
