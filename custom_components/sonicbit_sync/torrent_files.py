"""Per-torrent file listing from ``POST /api/seedbox/details``.

Why this module exists
----------------------
The sonicbit SDK (0.4.0 and 0.5.0) sends ``{"id": <infohash>}`` to this endpoint. The 2026
my.sonicbit.net platform only accepts ``{"hash": <infohash>}`` – what its own web app sends –
and answers the other spelling with HTTP 400 ``{"ok": false, "files": [], "trackers": []}``.
The SDK checks neither the status code nor the ``ok`` flag, so a completed torrent comes back
as "no files". The SDK model also cannot express what the sync engine needs (exact byte
count, in-torrent path, deselected files), so the wire entries are mapped here.

Wire shape (captured 2026-12-27)
-------------------------------
::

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

import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

PRIORITY_SKIP = "skip"


class TorrentFilesError(Exception):
    """The details endpoint did not return a usable file list."""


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


def _entry_name(entry: dict[str, Any]) -> str:
    """Prefer the in-torrent path (keeps sub-folders); fall back to the bare name."""
    path = str(entry.get("path") or "").strip()
    name = str(entry.get("name") or "").strip()
    return path or name


def _entry_size(entry: dict[str, Any]) -> int:
    """Exact byte count from ``bytes``; ``size`` is a human string ("39.06 KB")."""
    raw = entry.get("bytes")
    if isinstance(raw, bool):
        raw = None
    if isinstance(raw, (int, float)):
        return int(raw)
    size = entry.get("size")
    if isinstance(size, (int, float)) and not isinstance(size, bool):
        return int(size)
    raise TorrentFilesError(f"File entry without a byte count: {entry.get('name')!r} size={size!r}")


def _entry_url(entry: dict[str, Any]) -> str:
    for key in ("dlUrl", "dlurl", "dl_url", "downloadUrl", "url"):
        value = entry.get(key)
        if isinstance(value, str) and value:
            return value
    drive_path = entry.get("drivePath") or entry.get("drive_path")
    if isinstance(drive_path, str) and drive_path:
        # Legacy pattern used by the web app's file manager. The details endpoint always
        # provides dlUrl today, so this is only a fallback for a future payload change.
        return "https://files.sonicbit.net/dl/" + drive_path.lstrip("/")
    raise TorrentFilesError(f"File entry without a download URL: {entry.get('name')!r}")


def parse_torrent_files(response: Any) -> list[TorrentFileSpec]:
    """Map a details response to specs. Raises :class:`TorrentFilesError` on any failure.

    A 4xx/5xx status or ``ok: false`` is an error, never an empty list: an empty list is
    indistinguishable from a torrent that has nothing to download, which is exactly how the
    SDK's ``{"id": ...}`` bug stayed invisible.
    """
    status = int(getattr(response, "status_code", 200) or 200)
    text = getattr(response, "text", "")
    try:
        data = response.json()
    except (ValueError, TypeError) as err:
        snippet = str(text)[:120]
        raise TorrentFilesError(
            f"Details response is not JSON (HTTP {status}): {snippet!r}"
        ) from err
    if not isinstance(data, dict):
        raise TorrentFilesError(f"Unexpected details payload type {type(data).__name__}")
    if msg := data.get("msg"):
        raise TorrentFilesError(f"Details request rejected (HTTP {status}): {msg}")
    if status >= 400:
        raise TorrentFilesError(f"Details request failed with HTTP {status}")
    if data.get("ok") is False:
        raise TorrentFilesError("Details request returned ok=false")
    if "files" not in data:
        raise TorrentFilesError(f"Details response has no 'files' key: {json.dumps(data)[:200]}")

    specs: list[TorrentFileSpec] = []
    for position, entry in enumerate(data.get("files") or []):
        if not isinstance(entry, dict):
            raise TorrentFilesError(f"Unexpected file entry type {type(entry).__name__}")
        name = _entry_name(entry)
        if not name:
            raise TorrentFilesError(f"File entry without a name at position {position}")
        specs.append(
            TorrentFileSpec(
                name=name,
                size=_entry_size(entry),
                download_url=_entry_url(entry),
                skipped=str(entry.get("prio") or "").lower() == PRIORITY_SKIP,
                index=entry["index"] if isinstance(entry.get("index"), int) else position,
            )
        )
    return specs


def fetch_torrent_files(client: Any, torrent_hash: str) -> list[TorrentFileSpec]:
    """Blocking call through the SDK client's authenticated session. Run in the executor.

    Uses the SDK's request helper (retry + 401 re-login) but the body the web app sends.
    """
    response = client._request(  # noqa: SLF001 - the SDK's public method sends the wrong key
        method="POST",
        url=client.url("/seedbox/details"),
        json={"hash": torrent_hash},
    )
    return parse_torrent_files(response)
