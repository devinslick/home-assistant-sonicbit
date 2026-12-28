"""Unit tests for the wire-to-spec mapping in torrent_files.py."""

from __future__ import annotations

import pytest

from custom_components.sonicbit_sync.torrent_files import (
    TorrentFileSpec,
    TorrentFilesError,
    fetch_torrent_files,
    parse_torrent_files,
    safe_relative_path,
)

from . import payloads
from .conftest import FakeResponse, FakeSonicBit


class TestParse:
    def test_captured_multi_file_payload_maps_to_specs(self):
        specs = parse_torrent_files(FakeResponse(200, payloads.DETAILS_MULTI))
        assert specs == [
            TorrentFileSpec(name="readme.txt", size=67, download_url="https://dl59.sonicb.it/file/dl2/readme", skipped=False, index=0),
            TorrentFileSpec(name="data/part1.bin", size=40000, download_url="https://dl59.sonicb.it/file/dl2/part1", skipped=False, index=1),
            TorrentFileSpec(name="data/part2.bin", size=10000, download_url="https://dl59.sonicb.it/file/dl2/part2", skipped=True, index=2),
        ]
        assert specs[1].local_path.as_posix() == "data/part1.bin"

    def test_http_400_is_an_error_not_an_empty_list(self):
        """The exact reply the server gives the SDK's {"id": ...} body."""
        with pytest.raises(TorrentFilesError, match="400"):
            parse_torrent_files(FakeResponse(400, payloads.DETAILS_BAD_REQUEST))

    def test_ok_false_with_200_is_an_error(self):
        with pytest.raises(TorrentFilesError, match="ok=false"):
            parse_torrent_files(FakeResponse(200, {"ok": False, "files": [], "trackers": []}))

    def test_server_message_is_surfaced(self):
        with pytest.raises(TorrentFilesError, match="Torrent not found"):
            parse_torrent_files(FakeResponse(400, {"ok": False, "msg": "Torrent not found", "files": [], "trackers": []}))

    def test_missing_files_key_is_an_error(self):
        with pytest.raises(TorrentFilesError, match="no 'files' key"):
            parse_torrent_files(FakeResponse(200, {"ok": True}))

    def test_non_json_is_an_error(self):
        class NotJson:
            status_code = 502
            text = "<html>bad gateway</html>"
            headers: dict = {}

            def json(self):
                raise ValueError("no json")

        with pytest.raises(TorrentFilesError, match="not JSON"):
            parse_torrent_files(NotJson())

    def test_genuinely_empty_file_list_is_allowed(self):
        assert parse_torrent_files(FakeResponse(200, {"ok": True, "files": [], "trackers": []})) == []

    def test_human_readable_size_is_never_used_as_bytes(self):
        payload = {"ok": True, "files": [dict(payloads.DETAILS_MULTI["files"][1], size="58.1 GB")]}
        assert parse_torrent_files(FakeResponse(200, payload))[0].size == 40000

    def test_entry_without_byte_count_is_an_error(self):
        entry = {k: v for k, v in payloads.DETAILS_MULTI["files"][0].items() if k != "bytes"}
        entry["size"] = "67 B"
        with pytest.raises(TorrentFilesError, match="without a byte count"):
            parse_torrent_files(FakeResponse(200, {"ok": True, "files": [entry]}))

    def test_numeric_legacy_size_is_accepted_when_bytes_is_missing(self):
        entry = dict(payloads.DETAILS_MULTI["files"][0], size=123)
        del entry["bytes"]
        assert parse_torrent_files(FakeResponse(200, {"ok": True, "files": [entry]}))[0].size == 123

    def test_url_falls_back_to_files_host_plus_drive_path(self):
        entry = {k: v for k, v in payloads.DETAILS_MULTI["files"][0].items() if k != "dlUrl"}
        spec = parse_torrent_files(FakeResponse(200, {"ok": True, "files": [entry]}))[0]
        assert spec.download_url == "https://files.sonicbit.net/dl/hermes-probe-torrent/readme.txt"

    def test_url_key_variants_are_accepted(self):
        for key in ("dlUrl", "dlurl", "dl_url", "downloadUrl"):
            entry = dict(payloads.DETAILS_MULTI["files"][0])
            del entry["dlUrl"]
            entry[key] = "https://example.invalid/x"
            assert parse_torrent_files(FakeResponse(200, {"ok": True, "files": [entry]}))[0].download_url == "https://example.invalid/x"

    def test_unsafe_paths_are_rejected(self):
        for bad in ("../escape.bin", "/etc/passwd", "data/../../x", "", "..", "\\..\\x"):
            with pytest.raises(TorrentFilesError, match="Unsafe"):
                safe_relative_path(bad)

    def test_engine_cannot_be_tricked_into_writing_outside_the_torrent_folder(self):
        entry = dict(payloads.DETAILS_MULTI["files"][0], path="../escape.bin", name="../escape.bin")
        spec = parse_torrent_files(FakeResponse(200, {"ok": True, "files": [entry]}))[0]
        # Parsing succeeds; the guard fires when the engine resolves the local path.
        with pytest.raises(TorrentFilesError, match="Unsafe"):
            _ = spec.local_path

    def test_backslashes_are_treated_as_separators(self):
        assert safe_relative_path("Subs\\English.srt").as_posix() == "Subs/English.srt"

    def test_magnet_placeholder_entry_parses_like_any_other_file(self):
        payload = {"ok": True, "files": [{"name": "ABC.meta", "size": "1 B", "bytes": 1, "pct": 0, "prio": "normal", "type": "doc", "index": 0, "dlUrl": "https://dl59.sonicb.it/x", "ext": "meta", "streamable": False, "path": "ABC.meta", "drivePath": "ABC.meta"}], "trackers": []}
        spec = parse_torrent_files(FakeResponse(200, payload))[0]
        assert (spec.name, spec.size, spec.skipped) == ("ABC.meta", 1, False)


class TestFetch:
    def test_request_body_uses_hash_key(self):
        fake = FakeSonicBit(details_by_hash={"ABC": payloads.DETAILS_MULTI})
        specs = fetch_torrent_files(fake, "abc")
        assert len(specs) == 3
        method, path, body = fake.requests[-1]
        assert (method, path, body) == ("POST", "/api/seedbox/details", {"hash": "abc"})

    def test_sdk_public_method_still_demonstrates_the_bug(self):
        """Documents why the integration does not call get_torrent_details(): empty list, no error."""
        fake = FakeSonicBit(details_by_hash={"ABC": payloads.DETAILS_MULTI})
        details = fake.get_torrent_details("ABC")
        assert details.files == []
        assert fake.details_requests()[-1] == {"id": "ABC"}
