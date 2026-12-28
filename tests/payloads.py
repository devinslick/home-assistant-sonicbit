"""Wire payloads captured from my.sonicbit.net on 2026-12-27.

Every dict below is a real response body (opaque download tokens replaced by stable placeholders).
They are the contract the sync engine is tested against — see torrent_files.py for the field map.
"""

# GET /api/storage/details
STORAGE_DETAILS = {"usedBytes": 50_000_000_000, "totalBytes": 100_000_000_000, "stats": {}, "breakdown": []}

# GET /api/seedbox/list  (entry keys exactly as returned; values from the probe account)
SEEDBOX_LIST = {
    "ok": True,
    "seedboxUp": True,
    "notices": [],
    "stats": {"downloading": 0, "seeding": 2, "paused": 0, "completed": 2},
    "torrents": [
        {
            "id": "5EE97A7F015BD79B6D226EBF113318452C783F12",
            "name": "hermes-probe-torrent",
            "gb": 0.05,
            "pct": 100,
            "status": "seeding",
            "statusCodes": ["s"],
            "dl": 0,
            "ul": 12.5,
            "seeds": 0,
            "peers": 3,
            "seedsTotal": 0,
            "peersTotal": 3,
            "ratio": 1.2,
            "priv": False,
            "multiFile": True,
            "sizeText": "48.9 KB",
            "added": "just now",
            "addedFull": "2026-12-27 16:00",
            "addedTs": 1799000000,
            "eta": "",
            "uploaded": 0.06,
        },
        {
            "id": "D7643D900428067DC1CFDC8F02467D9CFC3FF909",
            "name": "single-file-torrent.zip",
            "gb": 1.5,
            "pct": 100,
            "status": "seeding",
            "statusCodes": ["s"],
            "dl": 0,
            "ul": 0,
            "seeds": 0,
            "peers": 0,
            "seedsTotal": 0,
            "peersTotal": 0,
            "ratio": 0,
            "priv": False,
            "multiFile": False,
            "sizeText": "1.5 GB",
            "added": "1h ago",
            "addedFull": "2026-12-27 15:00",
            "addedTs": 1798990000,
            "eta": "",
            "uploaded": 0,
        },
    ],
}

# POST /api/seedbox/details  {"hash": "5EE9…"}  -> HTTP 200
# ``size`` is human-readable, ``bytes`` is exact; ``name`` is the basename and ``path`` the
# in-torrent path; ``prio`` is normal | high | skip (a skipped file is never downloaded on the seedbox).
DETAILS_MULTI = {
    "ok": True,
    "files": [
        {"name": "readme.txt", "size": "67 B", "bytes": 67, "pct": 100, "prio": "normal", "type": "text", "index": 0,
         "dlUrl": "https://dl59.sonicb.it/file/dl2/readme", "ext": "txt", "streamable": False,
         "path": "readme.txt", "drivePath": "hermes-probe-torrent/readme.txt"},
        {"name": "part1.bin", "size": "39.06 KB", "bytes": 40000, "pct": 100, "prio": "normal", "type": "doc", "index": 1,
         "dlUrl": "https://dl59.sonicb.it/file/dl2/part1", "ext": "bin", "streamable": False,
         "path": "data/part1.bin", "drivePath": "hermes-probe-torrent/data/part1.bin"},
        {"name": "part2.bin", "size": "9.77 KB", "bytes": 10000, "pct": 100, "prio": "skip", "type": "doc", "index": 2,
         "dlUrl": "https://dl59.sonicb.it/file/dl2/part2", "ext": "bin", "streamable": False,
         "path": "data/part2.bin", "drivePath": "hermes-probe-torrent/data/part2.bin"},
    ],
    "trackers": [{"proto": "UDP", "url": "udp://tracker.opentrackr.org:1337/announce"}],
}

# POST /api/seedbox/details  {"id": "5EE9…"}  -> HTTP 400  (what sonicbit SDK 0.4.0 / 0.5.0 send)
DETAILS_BAD_REQUEST = {"ok": False, "files": [], "trackers": []}

# POST /api/seedbox/details for a single-file torrent: the entry name IS the torrent name.
DETAILS_SINGLE = {
    "ok": True,
    "files": [
        {"name": "single-file-torrent.zip", "size": "1.5 GB", "bytes": 1_500_000, "pct": 100, "prio": "normal",
         "type": "archive", "index": 0, "dlUrl": "https://dl59.sonicb.it/file/dl2/single", "ext": "zip",
         "streamable": False, "path": "single-file-torrent.zip", "drivePath": "single-file-torrent.zip"},
    ],
    "trackers": [],
}

# Bodies served for each dlUrl by the fake download session.
DOWNLOAD_BODIES = {
    "https://dl59.sonicb.it/file/dl2/readme": b"Hermes probe torrent for SonicBit seedbox/details. Safe to delete.\n"[:67].ljust(67, b"."),
    "https://dl59.sonicb.it/file/dl2/part1": bytes(range(256)) * 157,  # 40192 -> trimmed to 40000 below
    "https://dl59.sonicb.it/file/dl2/part2": b"\x02" * 10000,
    "https://dl59.sonicb.it/file/dl2/single": b"PK\x03\x04" + b"\x00" * (1_500_000 - 4),
}
DOWNLOAD_BODIES["https://dl59.sonicb.it/file/dl2/part1"] = DOWNLOAD_BODIES["https://dl59.sonicb.it/file/dl2/part1"][:40000]
