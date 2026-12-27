"""End-to-end sync behaviour through the real coordinator against the fake wire protocol.

Every test here drives ``SonicBitCoordinator`` through HA's own setup path; the only thing
replaced is the SDK's HTTP transport (see conftest.FakeSonicBit).
"""

from __future__ import annotations

import logging

import pytest

from custom_components.sonicbit_sync.const import STATUS_ERROR, STATUS_IDLE
from custom_components.sonicbit_sync.coordinator import SonicBitCoordinator

from . import payloads
from .conftest import MULTI_HASH, SINGLE_HASH, make_fake

MULTI_DIR = "hermes-probe-torrent"


async def test_completed_multi_file_torrent_downloads_with_layout_skips_deselected_and_deletes(
    setup_entry, library
):
    """Dylan's exact case: a completed multi-file torrent must land on disk and be removed upstream."""
    fake = make_fake()
    coordinator, _entry = await setup_entry(fake)

    assert (library / MULTI_DIR / "readme.txt").read_bytes() == payloads.DOWNLOAD_BODIES["https://dl59.sonicb.it/file/dl2/readme"]
    # Nested in-torrent paths are preserved instead of being flattened into the torrent folder.
    part1 = library / MULTI_DIR / "data" / "part1.bin"
    assert part1.stat().st_size == 40000
    assert part1.read_bytes()[:256] == bytes(range(256))
    # prio == "skip": the seedbox never downloads it, so the integration must not try.
    assert not (library / MULTI_DIR / "data" / "part2.bin").exists()
    assert not list(library.rglob("*.tmp"))
    assert sorted(fake.deleted) == sorted([(MULTI_HASH, True), (SINGLE_HASH, True)])
    assert coordinator.status == STATUS_IDLE
    # The completed folder is protected from stale-folder cleanup across restarts.
    assert MULTI_DIR in coordinator._completed_names


async def test_details_requests_carry_the_hash_key(setup_entry, library):
    """Regression for the root cause: the SDK's {"id": ...} body gets HTTP 400 and empty lists."""
    fake = make_fake()
    await setup_entry(fake)

    requests = fake.details_requests()
    assert requests, "no details request was made"
    assert all("hash" in body for body in requests), requests
    assert fake.session.gets, "nothing was downloaded"


async def test_single_file_torrent_lands_under_a_folder_named_after_the_torrent(setup_entry, library):
    """Existing layout (<storage>/<torrent>/<file>) means a single-file torrent ends up nested once."""
    fake = make_fake(torrents_payload={"ok": True, "seedboxUp": True, "notices": [], "stats": {}, "torrents": [payloads.SEEDBOX_LIST["torrents"][1]]})
    coordinator, _entry = await setup_entry(fake)

    target = library / "single-file-torrent.zip" / "single-file-torrent.zip"
    assert target.is_file()
    assert target.stat().st_size == 1_500_000
    assert fake.deleted == [(SINGLE_HASH, True)]
    assert coordinator.status == STATUS_IDLE


async def test_already_present_file_is_not_downloaded_again(setup_entry, library):
    fake = make_fake(torrents_payload={"ok": True, "seedboxUp": True, "notices": [], "stats": {}, "torrents": [payloads.SEEDBOX_LIST["torrents"][0]]})
    existing = library / MULTI_DIR / "readme.txt"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"x" * 67)
    await setup_entry(fake)

    urls = [url for url, _kw in fake.session.gets]
    assert "https://dl59.sonicb.it/file/dl2/readme" not in urls
    assert "https://dl59.sonicb.it/file/dl2/part1" in urls
    assert existing.read_bytes() == b"x" * 67


async def test_size_mismatch_marks_error_keeps_cloud_copy_and_no_tmp(setup_entry, library, caplog):
    bodies = dict(payloads.DOWNLOAD_BODIES)
    bodies["https://dl59.sonicb.it/file/dl2/part1"] = b"\x00" * 39999  # one byte short
    fake = make_fake(torrents_payload={"ok": True, "seedboxUp": True, "notices": [], "stats": {}, "torrents": [payloads.SEEDBOX_LIST["torrents"][0]]}, bodies=bodies)
    coordinator, _entry = await setup_entry(fake)

    assert coordinator.status == STATUS_ERROR
    assert fake.deleted == []
    assert not (library / MULTI_DIR / "data" / "part1.bin").exists()
    assert not list(library.rglob("*.tmp"))
    assert any("Size mismatch" in r.message for r in caplog.records if r.levelno >= logging.WARNING)


async def test_http_error_on_download_marks_error_and_keeps_cloud_copy(setup_entry, library, caplog):
    bodies = {k: v for k, v in payloads.DOWNLOAD_BODIES.items() if not k.endswith("/part1")}
    fake = make_fake(torrents_payload={"ok": True, "seedboxUp": True, "notices": [], "stats": {}, "torrents": [payloads.SEEDBOX_LIST["torrents"][0]]}, bodies=bodies)
    coordinator, _entry = await setup_entry(fake)

    assert coordinator.status == STATUS_ERROR
    assert fake.deleted == []
    assert not list(library.rglob("*.tmp"))
    assert any("404" in r.message for r in caplog.records if r.levelno >= logging.ERROR)


async def test_details_failure_is_an_error_not_silently_no_files(setup_entry, library, caplog):
    """A 4xx/ok=false details response must surface as Error with the hash in the log."""
    fake = make_fake(details_by_hash={})  # server: 400 {"ok": false, "msg": "Torrent not found"}
    coordinator, _entry = await setup_entry(fake)

    assert coordinator.status == STATUS_ERROR
    assert fake.deleted == []
    assert not list(library.iterdir()) if library.exists() else True
    assert any(MULTI_HASH in r.message and "Torrent not found" in r.message for r in caplog.records if r.levelno >= logging.ERROR)
    assert not any("has no files" in r.message for r in caplog.records)


async def test_download_streams_through_the_sdk_session_with_redirects_allowed(setup_entry, library):
    """The dlUrl answers 302 -> file; the download client must follow it (SDK session does by default)."""
    fake = make_fake(torrents_payload={"ok": True, "seedboxUp": True, "notices": [], "stats": {}, "torrents": [payloads.SEEDBOX_LIST["torrents"][0]]})
    await setup_entry(fake)

    assert fake.session.gets
    for _url, kwargs in fake.session.gets:
        assert kwargs.get("stream") is True
        assert kwargs.get("allow_redirects") is not False
    assert all(resp.closed for resp in fake.session.responses)


async def test_force_sync_button_runs_the_same_path(setup_entry, library):
    fake = make_fake()
    coordinator, _entry = await setup_entry(fake)
    await coordinator.async_force_sync()
    await coordinator.hass.async_block_till_done()
    assert (library / MULTI_DIR / "readme.txt").exists()


def test_coordinator_has_no_httpx_download_dependency():
    """The sync engine downloads through the SDK's impersonated session, not plain httpx."""
    import inspect

    source = inspect.getsource(SonicBitCoordinator)
    assert "httpx.stream" not in source
    assert "httpx.Client" not in source


def _one_torrent_payload(index: int) -> dict:
    return {
        "ok": True,
        "seedboxUp": True,
        "notices": [],
        "stats": {},
        "torrents": [payloads.SEEDBOX_LIST["torrents"][index]],
    }


async def test_persistent_download_failure_is_logged_once_then_debug(setup_entry, library, caplog):
    """A torrent that keeps failing is retried every poll; the ERROR must not repeat every time."""
    caplog.set_level(logging.DEBUG)
    bodies = {k: v for k, v in payloads.DOWNLOAD_BODIES.items() if not k.endswith("/part1")}
    fake = make_fake(torrents_payload=_one_torrent_payload(0), bodies=bodies)
    coordinator, _entry = await setup_entry(fake)

    assert sum("Failed to download" in r.message for r in caplog.records if r.levelno >= logging.ERROR) == 1

    await coordinator.async_force_sync()
    await coordinator.hass.async_block_till_done()
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR and "Failed to download" in r.message]
    debugs = [r for r in caplog.records if r.levelno == logging.DEBUG and "Failed to download" in r.message]
    assert len(errors) == 1
    assert len(debugs) >= 1
    assert len([u for u, _ in fake.session.gets if u.endswith("/part1")]) == 2  # the retry still happened

    # Once the file is available the download succeeds, the torrent completes and the
    # key is cleared so any later failure would be loud again.
    fake.session.bodies["https://dl59.sonicb.it/file/dl2/part1"] = payloads.DOWNLOAD_BODIES["https://dl59.sonicb.it/file/dl2/part1"]
    await coordinator.async_force_sync()
    await coordinator.hass.async_block_till_done()
    assert (library / MULTI_DIR / "data" / "part1.bin").stat().st_size == 40000
    assert fake.deleted == [(MULTI_HASH, True)]
    assert not any(k.startswith(MULTI_HASH) for k in coordinator._logged)


async def test_no_files_warning_is_logged_once(setup_entry, library, caplog):
    caplog.set_level(logging.DEBUG)
    empty = {"ok": True, "files": [], "trackers": []}
    fake = make_fake(details_by_hash={MULTI_HASH: empty}, torrents_payload=_one_torrent_payload(0))
    coordinator, _entry = await setup_entry(fake)
    await coordinator.async_force_sync()
    await coordinator.hass.async_block_till_done()

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "has no files" in r.message]
    assert len(warnings) == 1
    assert any(r.levelno == logging.DEBUG and "has no files" in r.message for r in caplog.records)
    assert fake.session.gets == []
    assert fake.deleted == []


async def test_drive_listing_names_are_logged_for_live_diagnosis(setup_entry, library, caplog):
    """After a transfer the My Drive listing (names only) is at DEBUG so a live run shows where folders live."""
    caplog.set_level(logging.DEBUG)
    fake = make_fake(torrents_payload=_one_torrent_payload(1))
    await setup_entry(fake)
    assert any("My Drive root entries" in r.message for r in caplog.records if r.levelno == logging.DEBUG)


async def test_status_sensor_exposes_last_error_and_clears_it(setup_entry, library, hass):
    """Dylan's next test should be readable from the UI: the status sensor says why."""
    url = "https://dl59.sonicb.it/file/dl2/part1"
    bodies = {k: v for k, v in payloads.DOWNLOAD_BODIES.items() if k != url}
    fake = make_fake(torrents_payload=_one_torrent_payload(0), bodies=bodies)
    coordinator, _entry = await setup_entry(fake)

    state = hass.states.get("sensor.sonicbit_status")
    assert state.state == STATUS_ERROR
    assert "HTTP 404" in state.attributes["last_error"]
    assert "part1.bin" in state.attributes["last_error"]

    fake.session.bodies[url] = payloads.DOWNLOAD_BODIES[url]
    await coordinator.async_force_sync()
    await hass.async_block_till_done()

    state = hass.states.get("sensor.sonicbit_status")
    assert state.state == STATUS_IDLE
    assert state.attributes["last_error"] == ""


def test_old_sdk_is_rejected_with_instructions(hass, monkeypatch):
    """An instance that still has PyPI 0.4.0 must fail with a clear message, not an AttributeError."""
    from custom_components.sonicbit_sync import coordinator as module

    monkeypatch.setattr(module, "find_spec", lambda name: None)
    coord = SonicBitCoordinator.__new__(SonicBitCoordinator)
    coord._client = None
    coord._email = "user@example.com"
    coord._password = "not-a-real-password"
    with pytest.raises(RuntimeError, match="0.5.1\\+ds.1 fork build"):
        coord._get_client()


def test_pinned_sdk_passes_the_guard():
    from custom_components.sonicbit_sync import coordinator as module

    assert module.find_spec("sonicbit.resources.downloads") is not None
