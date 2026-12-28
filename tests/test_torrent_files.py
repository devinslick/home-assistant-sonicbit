"""Unit tests for torrent_files.py: SDK details -> specs, with the local-path guard."""

from __future__ import annotations

import pytest
from sonicbit.errors import SonicBitError
from sonicbit.models import TorrentFile

from custom_components.sonicbit_sync.torrent_files import (
    TorrentFileSpec,
    TorrentFilesError,
    fetch_torrent_files,
    from_sdk,
    safe_relative_path,
)

from . import payloads
from .conftest import FakeSonicBit


def _details_via_sdk(fake: FakeSonicBit, infohash: str):
    """Run the captured payload through the real SDK model (what production parses)."""
    return fake.torrents.details(infohash)


class TestFromSdk:
    def test_captured_multi_file_payload_maps_to_specs(self):
        fake = FakeSonicBit(details_by_hash={"ABC": payloads.DETAILS_MULTI})
        specs = from_sdk(_details_via_sdk(fake, "ABC"))
        assert specs == [
            TorrentFileSpec(name="readme.txt", size=67, download_url="https://dl59.sonicb.it/file/dl2/readme", skipped=False, index=0),
            TorrentFileSpec(name="data/part1.bin", size=40000, download_url="https://dl59.sonicb.it/file/dl2/part1", skipped=False, index=1),
            TorrentFileSpec(name="data/part2.bin", size=10000, download_url="https://dl59.sonicb.it/file/dl2/part2", skipped=True, index=2),
        ]
        assert specs[1].local_path.as_posix() == "data/part1.bin"

    def test_exact_bytes_win_over_human_size(self):
        # The SDK reads "bytes"; "size" is "58.1 GB" here and must be ignored.
        payload = {"ok": True, "files": [dict(payloads.DETAILS_MULTI["files"][1], size="58.1 GB")], "trackers": []}
        fake = FakeSonicBit(details_by_hash={"ABC": payload})
        assert from_sdk(_details_via_sdk(fake, "ABC"))[0].size == 40000

    def test_entry_without_download_url_is_refused(self):
        entry = {k: v for k, v in payloads.DETAILS_MULTI["files"][0].items() if k not in ("dlUrl", "drivePath")}
        fake = FakeSonicBit(details_by_hash={"ABC": {"ok": True, "files": [entry], "trackers": []}})
        with pytest.raises(TorrentFilesError, match="without a download URL"):
            from_sdk(_details_via_sdk(fake, "ABC"))

    def test_magnet_placeholder_entry_maps_like_any_other_file(self):
        payload = {"ok": True, "files": [{"name": "ABC.meta", "size": "1 B", "bytes": 1, "pct": 0, "prio": "normal", "type": "doc", "index": 0, "dlUrl": "https://dl59.sonicb.it/x", "ext": "meta", "streamable": False, "path": "ABC.meta", "drivePath": "ABC.meta"}], "trackers": []}
        fake = FakeSonicBit(details_by_hash={"ABC": payload})
        spec = from_sdk(_details_via_sdk(fake, "ABC"))[0]
        assert (spec.name, spec.size, spec.skipped) == ("ABC.meta", 1, False)


class TestSafeRelativePath:
    @pytest.mark.parametrize("bad", ["../escape.bin", "/etc/passwd", "data/../../x", "", "..", "\\..\\x"])
    def test_unsafe_paths_are_rejected(self, bad: str):
        with pytest.raises(TorrentFilesError, match="Unsafe"):
            safe_relative_path(bad)

    def test_backslashes_are_treated_as_separators(self):
        assert safe_relative_path("Subs\\English.srt").as_posix() == "Subs/English.srt"

    def test_engine_cannot_be_tricked_into_writing_outside_the_torrent_folder(self):
        entry = dict(payloads.DETAILS_MULTI["files"][0], path="../escape.bin", name="../escape.bin")
        fake = FakeSonicBit(details_by_hash={"ABC": {"ok": True, "files": [entry], "trackers": []}})
        spec = from_sdk(_details_via_sdk(fake, "ABC"))[0]
        # Mapping succeeds; the guard fires when the engine resolves the local path.
        with pytest.raises(TorrentFilesError, match="Unsafe"):
            _ = spec.local_path


class TestFetch:
    def test_request_body_uses_hash_key(self):
        fake = FakeSonicBit(details_by_hash={"ABC": payloads.DETAILS_MULTI})
        assert len(fetch_torrent_files(fake, "abc")) == 3
        _method, path, body = fake.requests[-1]
        assert (path, body) == ("/api/seedbox/details", {"hash": "abc"})

    def test_rejected_details_request_is_surfaced_not_empty(self):
        """The pinned SDK raises on HTTP 400 / ok=false; the integration must never see an empty list."""
        fake = FakeSonicBit(details_by_hash={})
        with pytest.raises(TorrentFilesError, match="Torrent not found"):
            fetch_torrent_files(fake, "ABC")
        with pytest.raises(SonicBitError, match="Torrent not found"):
            fake.torrents.details("ABC")

    def test_pinned_sdk_shape(self):
        """Guards the manifest pin: the SDK must carry TorrentFile.path/is_skipped and downloads.stream."""
        assert "path" in TorrentFile.model_fields
        assert "priority_label" in TorrentFile.model_fields
        assert hasattr(TorrentFile, "is_skipped")
        fake = FakeSonicBit(details_by_hash={"ABC": payloads.DETAILS_MULTI})
        assert callable(fake.downloads.stream)
