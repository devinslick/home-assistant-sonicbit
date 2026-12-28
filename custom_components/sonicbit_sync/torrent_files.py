"""Per-torrent file listing on top of the ``sonicbit`` SDK.

The SDK's ``torrents.details(hash)`` sends the request body the API accepts (``{"hash": …}``)
and maps the wire entries to ``TorrentFile``. That is the contract the sync engine builds on.
sonicbit 0.4.0 (and upstream 0.5.0) sent ``{"id": …}``, got HTTP 400 with empty lists back and
crashed on the real entry shape, which is why this integration pins a fork build >= 0.5.1+ds.1
(the 2026-12-27 root cause; see the repository history).

Wire shape, for reference (captured 2026-12-27)::

    {"ok": true,
     "files": [{"name": "part1.bin",            # basename
                "path": "data/part1.bin",       # path inside the torrent
                "drivePath": "<torrent>/data/part1.bin",
                "size": "39.06 KB",             # human readable – NOT the byte count
                "bytes": 40000,                 # exact byte count
                "pct": 100,
                "prio": "normal",               # normal | high | skip
                "type": "doc", "index": 1, "ext": "bin",
                "dlUrl": "https://dlNN.sonicb.it/file/dl2/<opaque>",   # 302 -> file when present
                "streamable": false}],
     "trackers": [...]}

A magnet whose metadata has not resolved lists a single 1-byte ``<infohash>.meta`` entry at
``pct`` 0; the sync engine only processes torrents at 100 % so that placeholder never
reaches the download path.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from sonicbit.errors import SonicBitError


class TorrentFilesError(Exception):
    """The torrent's files could not be listed, or an entry is unusable."""


@dataclass(frozen=True)
class TorrentFileSpec:
    """One file of a torrent, as the sync engine needs it."""

    name: str  # path relative to the torrent folder (POSIX separators)
    size: int  # exact byte count
    download_url: str
    skipped: bool  # deselected on the seedbox ("skip"); never downloaded there
    index: int

    @property
    def local_path(self) -> Path:
        """Where this file lives under ``<storage>/<torrent>/``."""
        return safe_relative_path(self.name)


def safe_relative_path(name: str) -> Path:
    """Turn an in-torrent path into a relative :class:`~pathlib.Path` that cannot escape.

    Torrents are untrusted input; an entry such as ``../../etc/passwd`` or ``/etc/passwd``
    must never be joined onto the storage folder.
    """
    candidate = PurePosixPath(name.replace("\\", "/"))
    if candidate.is_absolute() or not candidate.parts:
        raise TorrentFilesError(f"Unsafe file path in torrent: {name!r}")
    if any(part in ("..", "") for part in candidate.parts):
        raise TorrentFilesError(f"Unsafe file path in torrent: {name!r}")
    return Path(*candidate.parts)


def from_sdk(details: Any) -> list[TorrentFileSpec]:
    """Map the SDK's ``TorrentDetails`` to specs, refusing anything unusable."""
    specs: list[TorrentFileSpec] = []
    for position, entry in enumerate(details.files or []):
        name = (entry.path or entry.name or "").strip()
        if not name:
            raise TorrentFilesError(f"File entry without a name at position {position}")
        if not entry.download_url:
            raise TorrentFilesError(f"File entry without a download URL: {name!r}")
        specs.append(
            TorrentFileSpec(
                name=name,
                size=int(entry.size),
                download_url=entry.download_url,
                skipped=bool(entry.is_skipped),
                index=entry.index if isinstance(entry.index, int) else position,
            )
        )
    return specs


def fetch_torrent_files(client: Any, torrent_hash: str) -> list[TorrentFileSpec]:
    """Blocking: list a torrent's files through the SDK client. Run in the executor.

    The SDK raises ``SonicBitError`` for a rejected request (HTTP 4xx or ``ok: false``);
    that is surfaced as :class:`TorrentFilesError` so the coordinator reports an error
    instead of treating the torrent as empty.
    """
    try:
        details = client.torrents.details(torrent_hash)
    except SonicBitError as err:
        raise TorrentFilesError(str(err)) from err
    return from_sdk(details)
