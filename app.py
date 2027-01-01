from __future__ import annotations

import hashlib
import json
import mimetypes
import math
import re
import copy
import sqlite3
import subprocess
import socket
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image, ImageOps

# Optional until the face-recognition dependencies are installed.
try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None
    np = None


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
THUMB_DIR = DATA_DIR / "thumbnails"
CONFIG_FILE = DATA_DIR / "config.json"
DB_FILE = DATA_DIR / "pictureorg.db"
STATIC_DIR = BASE_DIR / "static"
IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".heic"
}
VIDEO_EXTENSIONS = {
    ".3gp", ".avi", ".m4v", ".mkv", ".mov", ".mp4", ".mts", ".m2ts",
    ".webm", ".wmv",
}
MEDIA_EXTENSIONS = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS

DATA_DIR.mkdir(parents=True, exist_ok=True)
THUMB_DIR.mkdir(parents=True, exist_ok=True)

SCAN_BATCH_SIZE = 25
SCAN_INTERVAL_SECONDS = {
    "off": None,
    "30m": 30 * 60,
    "1h": 60 * 60,
    "1d": 24 * 60 * 60,
    "30d": 30 * 24 * 60 * 60,
}
scan_lock = threading.Lock()
scan_queue_lock = threading.Lock()
scan_queue = []
scan_status_lock = threading.Lock()
scan_controls = {}
duplicate_scan_lock = threading.Lock()
duplicate_scan_status = {"status": "idle", "checked": 0, "total": 0, "groups": 0, "error": ""}
similar_scan_lock = threading.Lock()
similar_scan_status = {"status": "idle", "checked": 0, "total": 0, "groups": 0, "error": ""}

face_scan_lock = threading.Lock()
face_scan_status = {"status": "idle", "checked": 0, "total": 0, "faces": 0, "people": 0, "error": ""}
FACE_DETECTION_MODEL = BASE_DIR / "models" / "face_detection_yunet_2023mar.onnx"
FACE_RECOGNITION_MODEL = BASE_DIR / "models" / "face_recognition_sface_2021dec.onnx"
FACE_DETECTION_SCORE = 0.85
FACE_MATCH_THRESHOLD = 0.40
FACE_MAX_DETECT_SIDE = 1600


scan_status = {
    "job_id": None,
    "status": "idle",
    "phase": "",
    "current_folder": "",
    "total": None,
    "discovered": 0,
    "photos": 0,
    "videos": 0,
    "checked": 0,
    "added": 0,
    "updated": 0,
    "missing": 0,
    "skipped": [],
    "errors": [],
    "preview_errors": [],
    "locations": [],
    "scan_paths": None,
    "message": "",
    "updated_at": None,
}


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def db() -> sqlite3.Connection:
    connection = sqlite3.connect(DB_FILE, factory=ClosingConnection)
    connection.row_factory = sqlite3.Row
    return connection


def normalize_capture_date(value: str | None) -> str | None:
    """Normalize common EXIF/ISO capture-date strings; reject invalid dates."""
    if not value:
        return None
    raw = str(value).replace("\x00", "").strip()
    candidates = [
        raw.replace("T", " ").replace("Z", ""),
        raw.replace(":", "-", 2),
        raw.replace("/", "-"),
        raw,
    ]
    datetime_formats = (
        "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f",
        "%Y%m%d %H%M%S",
    )
    for candidate in candidates:
        candidate = candidate.strip()
        # Parse full date/time first so an ISO timestamp with timezone is not
        # accidentally reduced to date-only before its time can be considered.
        for fmt in datetime_formats:
            try:
                parsed = datetime.strptime(candidate[:19] if fmt.endswith("%S") else candidate, fmt)
                return parsed.strftime("%Y-%m-%d %H:%M:%S")
            except (ValueError, TypeError):
                continue
    date_formats = ("%Y-%m-%d", "%Y-%m", "%Y%m%d")
    for candidate in candidates:
        for fmt in date_formats:
            try:
                parsed = datetime.strptime(candidate[:len(datetime.now().strftime(fmt))], fmt)
                return parsed.strftime("%Y-%m-%d 00:00:00")
            except (ValueError, TypeError):
                continue
    return None


def thumbnail_relative_path(photo_id: int, taken_at: str | None) -> str:
    """Return a stable year/month cache path; unknown dates are kept separate."""
    normalized = normalize_capture_date(taken_at)
    folder = Path(normalized[:4], normalized[5:7]) if normalized else Path("unknown-date")
    return (folder / f"{int(photo_id)}.jpg").as_posix()


def thumbnail_file(relative_path: str | None, photo_id: int) -> Path:
    """Resolve a DB-relative thumbnail path safely inside the thumbnail cache."""
    candidate = (THUMB_DIR / relative_path).resolve() if relative_path else (THUMB_DIR / f"{photo_id}.jpg").resolve()
    if not candidate.is_relative_to(THUMB_DIR.resolve()):
        raise ValueError("Invalid thumbnail path in database")
    return candidate


def _move_cache_file(source: Path, target: Path) -> bool:
    """Move a cache file safely; return True only when a move occurred."""
    if source == target or not source.is_file():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        if target.exists():
            # Both files represent the same stable media/face ID. Keep destination.
            source.unlink(missing_ok=True)
        else:
            source.replace(target)
        return True
    except OSError:
        return False


def _recover_capture_date_from_original(path_value: str | None) -> str | None:
    if not path_value:
        return None
    try:
        with Image.open(path_value) as image:
            metadata = exif_metadata(image)
        return normalize_capture_date(metadata.get("taken_at"))
    except Exception:
        return None


def _index_thumbnail_files() -> dict[str, list[Path]]:
    """Walk the cache once and index JPEG paths by filename."""
    index: dict[str, list[Path]] = {}
    if not THUMB_DIR.exists():
        return index
    for path in THUMB_DIR.rglob("*.jpg"):
        if path.is_file():
            index.setdefault(path.name.lower(), []).append(path.resolve())
    return index


def migrate_thumbnail_storage(connection: sqlite3.Connection) -> dict:
    """Reconcile photo thumbnails using a single filesystem index.

    The previous implementation recursively searched the entire cache once
    per photo. That scales quadratically for large libraries. This version
    performs one directory walk and then uses filename lookups per record.
    Existing cache files are moved, never regenerated.
    """
    report = {"photos_checked": 0, "photo_thumbnails_moved": 0,
              "dates_recovered_from_exif": 0, "photos_still_undated": 0,
              "photo_thumbnails_missing": 0}
    rows = connection.execute("SELECT id, path, taken_at, thumbnail_path FROM photos ORDER BY id").fetchall()
    print(f"Thumbnail reconciliation: indexing cache for {len(rows)} photos...", flush=True)
    file_index = _index_thumbnail_files()
    for row in rows:
        report["photos_checked"] += 1
        photo_id = int(row["id"])
        taken_at = normalize_capture_date(row["taken_at"])
        if not taken_at:
            taken_at = _recover_capture_date_from_original(row["path"])
            if taken_at:
                connection.execute("UPDATE photos SET taken_at=? WHERE id=?", (taken_at, photo_id))
                report["dates_recovered_from_exif"] += 1
        if not taken_at:
            report["photos_still_undated"] += 1
        desired_relative = thumbnail_relative_path(photo_id, taken_at)
        target = thumbnail_file(desired_relative, photo_id)
        candidates: list[Path] = []
        if row["thumbnail_path"]:
            candidates.append(thumbnail_file(row["thumbnail_path"], photo_id))
        candidates.extend(path for path in file_index.get(f"{photo_id}.jpg", [])
                          if "faces" not in path.relative_to(THUMB_DIR).parts)
        unique = list(dict.fromkeys(candidates))
        moved = False
        for source in unique:
            if source != target and source.is_file():
                moved = _move_cache_file(source, target) or moved
        if moved:
            report["photo_thumbnails_moved"] += 1
        if not target.is_file():
            report["photo_thumbnails_missing"] += 1
        if row["thumbnail_path"] != desired_relative:
            connection.execute("UPDATE photos SET thumbnail_path=? WHERE id=?", (desired_relative, photo_id))
        if report["photos_checked"] % 1000 == 0:
            print(f"Thumbnail reconciliation: checked {report['photos_checked']}/{len(rows)} photos...", flush=True)
    return report


def face_thumbnail_relative_path(face_id: int, person_id: int | None) -> str:
    """Return person-organized cache path; face ID remains the file identity."""
    if person_id is None:
        return (Path("faces") / "unassigned" / f"face_{int(face_id)}.jpg").as_posix()
    return (Path("faces") / "persons" / f"person_{int(person_id)}" / f"face_{int(face_id)}.jpg").as_posix()


def face_thumbnail_file(relative_path: str) -> Path:
    candidate = (THUMB_DIR / relative_path).resolve()
    if not candidate.is_relative_to(THUMB_DIR.resolve()):
        raise ValueError("Invalid face thumbnail path")
    return candidate


def migrate_face_thumbnail_storage(connection: sqlite3.Connection) -> dict:
    """Reconcile face crops by face ID using the same single-pass cache index."""
    report = {"faces_checked": 0, "face_thumbnails_moved": 0,
              "face_thumbnails_missing": 0, "orphaned_face_thumbnails": 0}
    rows = connection.execute("SELECT id, person_id FROM faces ORDER BY id").fetchall()
    print(f"Thumbnail reconciliation: indexing face crops for {len(rows)} faces...", flush=True)
    file_index = _index_thumbnail_files()
    face_root = THUMB_DIR / "faces"
    known_names = {f"face_{int(row['id'])}.jpg".lower() for row in rows}
    for row in rows:
        report["faces_checked"] += 1
        face_id = int(row["id"])
        person_id = int(row["person_id"]) if row["person_id"] is not None else None
        filename = f"face_{face_id}.jpg".lower()
        target = face_thumbnail_file(face_thumbnail_relative_path(face_id, person_id))
        moved = False
        for source in file_index.get(filename, []):
            if source != target and source.is_file():
                moved = _move_cache_file(source, target) or moved
        if moved:
            report["face_thumbnails_moved"] += 1
        if not target.is_file():
            report["face_thumbnails_missing"] += 1
        if report["faces_checked"] % 1000 == 0:
            print(f"Thumbnail reconciliation: checked {report['faces_checked']}/{len(rows)} faces...", flush=True)

    # Preserve crops with no database face row in an inspection folder.
    orphan_root = face_root / "orphaned"
    for filename, paths in file_index.items():
        if not re.fullmatch(r"face_\d+\.jpg", filename) or filename in known_names:
            continue
        for source in paths:
            if "orphaned" in source.relative_to(THUMB_DIR).parts:
                continue
            if _move_cache_file(source, orphan_root / source.name):
                report["orphaned_face_thumbnails"] += 1
    return report


def write_thumbnail_reconciliation_report(photo_report: dict, face_report: dict) -> dict:
    report = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "photo_thumbnails": photo_report,
        "face_thumbnails": face_report,
        "notes": [
            "Only cache thumbnails were moved; original media files were not modified.",
            "Capture dates were recovered from original-file EXIF where available.",
            "File-system modified dates were not substituted for capture dates.",
            "Unmatched face crops were preserved under thumbnails/faces/orphaned for review.",
        ],
    }
    report_path = DATA_DIR / "thumbnail_reconciliation_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def move_face_thumbnail_to_person(face_id: int, person_id: int | None) -> None:
    filename = f"face_{int(face_id)}.jpg"
    root = THUMB_DIR / "faces"
    target = face_thumbnail_file(face_thumbnail_relative_path(face_id, person_id))
    if not root.exists():
        return
    sources = [path for path in root.rglob(filename) if path != target and path.is_file()]
    for source in sources:
        _move_cache_file(source, target)


def init_db() -> None:
    with db() as connection:
        connection.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS folders (
                id INTEGER PRIMARY KEY,
                path TEXT NOT NULL UNIQUE,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_scanned_at TEXT
            );
            CREATE TABLE IF NOT EXISTS photos (
                id INTEGER PRIMARY KEY,
                path TEXT NOT NULL UNIQUE,
                folder_id INTEGER NOT NULL,
                filename TEXT NOT NULL,
                size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                sha256 TEXT,
                width INTEGER,
                height INTEGER,
                taken_at TEXT,
                camera TEXT,
                latitude REAL,
                longitude REAL,
                media_type TEXT NOT NULL DEFAULT 'photo',
                missing INTEGER NOT NULL DEFAULT 0,
                missing_since TEXT,
                indexed_at TEXT,
                FOREIGN KEY(folder_id) REFERENCES folders(id)
            );
            CREATE INDEX IF NOT EXISTS idx_photos_missing ON photos(missing);
            CREATE INDEX IF NOT EXISTS idx_photos_taken_at ON photos(taken_at);
            CREATE TABLE IF NOT EXISTS scan_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                state_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS albums (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'phase',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS album_photos (
                album_id INTEGER NOT NULL,
                photo_id INTEGER NOT NULL,
                added_at TEXT NOT NULL,
                PRIMARY KEY(album_id, photo_id),
                FOREIGN KEY(album_id) REFERENCES albums(id),
                FOREIGN KEY(photo_id) REFERENCES photos(id)
            );
            CREATE INDEX IF NOT EXISTS idx_album_photos_photo_id
                ON album_photos(photo_id);
            """
        )
        album_columns = {row["name"] for row in connection.execute("PRAGMA table_info(albums)")}
        for column, definition in {
            "description": "TEXT NOT NULL DEFAULT ''",
            "cover_photo_id": "INTEGER",
            "parent_id": "INTEGER",
            "sort_order": "INTEGER NOT NULL DEFAULT 0",
        }.items():
            if column not in album_columns:
                connection.execute(f"ALTER TABLE albums ADD COLUMN {column} {definition}")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_albums_parent ON albums(parent_id)")
        columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(photos)")
        }
        if "media_type" not in columns:
            connection.execute(
                "ALTER TABLE photos ADD COLUMN media_type TEXT NOT NULL DEFAULT 'photo'"
            )
        # Added for exact-duplicate detection. Existing libraries created by
        # earlier PictureOrg versions need this additive migration.
        if "sha256" not in columns:
            connection.execute("ALTER TABLE photos ADD COLUMN sha256 TEXT")
        if "p_hash" not in columns:
            connection.execute("ALTER TABLE photos ADD COLUMN p_hash TEXT")
        if "missing_since" not in columns:
            connection.execute("ALTER TABLE photos ADD COLUMN missing_since TEXT")
        if "thumbnail_path" not in columns:
            connection.execute("ALTER TABLE photos ADD COLUMN thumbnail_path TEXT")
        # One-time, non-destructive cache migration. Existing JPEGs are moved, not regenerated.
        photo_thumbnail_report = migrate_thumbnail_storage(connection)
        # Existing missing records predate this retention policy. Start their
        # one-week grace period at migration time rather than guessing their age.
        migration_now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        connection.execute(
            "UPDATE photos SET missing_since=? WHERE missing=1 AND missing_since IS NULL",
            (migration_now,),
        )
        connection.execute(
            "UPDATE photos SET missing_since=NULL WHERE missing=0 AND missing_since IS NOT NULL"
        )
        connection.execute("CREATE INDEX IF NOT EXISTS idx_photos_missing_since ON photos(missing_since)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_photos_sha256 ON photos(sha256)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_photos_phash ON photos(p_hash)")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS similar_photo_groups (
                group_key TEXT NOT NULL,
                photo_id INTEGER NOT NULL,
                PRIMARY KEY(group_key, photo_id),
                FOREIGN KEY(photo_id) REFERENCES photos(id)
            )
        """)
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS people (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS faces (
                id INTEGER PRIMARY KEY,
                photo_id INTEGER NOT NULL,
                person_id INTEGER NOT NULL,
                x REAL NOT NULL, y REAL NOT NULL, width REAL NOT NULL, height REAL NOT NULL,
                embedding TEXT NOT NULL,
                FOREIGN KEY(photo_id) REFERENCES photos(id),
                FOREIGN KEY(person_id) REFERENCES people(id),
                UNIQUE(photo_id, x, y, width, height)
            );
            CREATE INDEX IF NOT EXISTS idx_faces_person ON faces(person_id);
            CREATE TABLE IF NOT EXISTS face_feedback (
                id INTEGER PRIMARY KEY,
                embedding TEXT NOT NULL,
                person_id INTEGER NOT NULL,
                avoid_person_id INTEGER,
                feedback_type TEXT NOT NULL DEFAULT 'assignment',
                created_at TEXT NOT NULL,
                FOREIGN KEY(person_id) REFERENCES people(id),
                FOREIGN KEY(avoid_person_id) REFERENCES people(id)
            );
            CREATE INDEX IF NOT EXISTS idx_face_feedback_person ON face_feedback(person_id);
            CREATE INDEX IF NOT EXISTS idx_face_feedback_avoid ON face_feedback(avoid_person_id);
        """)
        face_thumbnail_report = migrate_face_thumbnail_storage(connection)
        write_thumbnail_reconciliation_report(photo_thumbnail_report, face_thumbnail_report)
        print(
            "Thumbnail reconciliation: "
            f"{photo_thumbnail_report['photo_thumbnails_moved']} photo thumbnails moved; "
            f"{photo_thumbnail_report['dates_recovered_from_exif']} dates recovered from EXIF; "
            f"{photo_thumbnail_report['photos_still_undated']} photos remain undated; "
            f"{face_thumbnail_report['face_thumbnails_moved']} face thumbnails moved; "
            f"{face_thumbnail_report['orphaned_face_thumbnails']} orphaned face crops preserved. "
            f"Report: {DATA_DIR / 'thumbnail_reconciliation_report.json'}",
            flush=True,
        )


def get_album_catalog() -> dict:
    with db() as connection:
        manual = [
            dict(row)
            for row in connection.execute(
                """
                SELECT a.id, a.name, a.category, a.created_at, a.description,
                       a.cover_photo_id, a.parent_id, a.sort_order,
                       COUNT(p.id) AS count,
                       SUM(CASE WHEN p.media_type='photo' THEN 1 ELSE 0 END) AS photos,
                       SUM(CASE WHEN p.media_type='video' THEN 1 ELSE 0 END) AS videos
                FROM albums a
                LEFT JOIN album_photos ap ON ap.album_id=a.id
                LEFT JOIN photos p ON p.id=ap.photo_id AND p.missing=0
                GROUP BY a.id
                ORDER BY lower(a.name), a.id
                """
            ).fetchall()
        ]
        years = [
            dict(row)
            for row in connection.execute(
                """
                SELECT substr(taken_at, 1, 4) AS key, COUNT(*) AS count
                FROM photos
                WHERE missing=0 AND taken_at IS NOT NULL
                  AND substr(taken_at, 1, 4) GLOB '[0-9][0-9][0-9][0-9]'
                GROUP BY key
                ORDER BY key DESC
                """
            ).fetchall()
        ]
        months = [
            dict(row)
            for row in connection.execute(
                """
                SELECT substr(taken_at, 1, 4) || '-' || substr(taken_at, 6, 2) AS key,
                       COUNT(*) AS count
                FROM photos
                WHERE missing=0 AND taken_at IS NOT NULL
                  AND substr(taken_at, 1, 4) GLOB '[0-9][0-9][0-9][0-9]'
                  AND substr(taken_at, 5, 1) IN (':', '-')
                  AND CAST(substr(taken_at, 6, 2) AS INTEGER) BETWEEN 1 AND 12
                GROUP BY key
                ORDER BY key DESC
                """
            ).fetchall()
        ]
        folders = [
            dict(row)
            for row in connection.execute(
                """
                SELECT f.id AS key, f.path AS name, COUNT(p.id) AS count
                FROM folders f
                JOIN photos p ON p.folder_id=f.id
                WHERE p.missing=0
                GROUP BY f.id
                ORDER BY lower(f.path)
                """
            ).fetchall()
        ]
        locations = [
            dict(row)
            for row in connection.execute(
                """
                SELECT ROUND(latitude, 2) AS latitude,
                       ROUND(longitude, 2) AS longitude,
                       COUNT(*) AS count
                FROM photos
                WHERE missing=0 AND latitude IS NOT NULL AND longitude IS NOT NULL
                GROUP BY ROUND(latitude, 2), ROUND(longitude, 2)
                ORDER BY count DESC, latitude, longitude
                """
            ).fetchall()
        ]
        people_albums = [dict(row) for row in connection.execute(
            """SELECT pe.id AS key, COALESCE(NULLIF(pe.name,''), 'Person ' || pe.id) AS name,
                      COUNT(DISTINCT f.photo_id) AS count
               FROM people pe JOIN faces f ON f.person_id=pe.id
               JOIN photos p ON p.id=f.photo_id AND p.missing=0
               GROUP BY pe.id HAVING COUNT(DISTINCT f.photo_id)>0
               ORDER BY lower(name), pe.id""").fetchall()]
        today_key = datetime.now().strftime("%m-%d")
        on_this_day = connection.execute(
            """
            SELECT COUNT(*) AS count
            FROM photos
            WHERE missing=0 AND taken_at IS NOT NULL
              AND REPLACE(substr(taken_at, 6, 5), ':', '-')=?
            """,
            (today_key,),
        ).fetchone()["count"]
        recent_count = connection.execute(
            """
            SELECT COUNT(*) AS count
            FROM photos
            WHERE missing=0 AND indexed_at IS NOT NULL
              AND datetime(indexed_at) >= datetime('now', '-30 days')
            """
        ).fetchone()["count"]

        video_count = connection.execute("SELECT COUNT(*) FROM photos WHERE missing=0 AND media_type='video'").fetchone()[0]

    return {
        "smart": [
            {"kind": "on_this_day", "key": today_key, "name": "On this day", "count": on_this_day},
            {"kind": "recent", "key": "30", "name": "Recently added", "count": recent_count},
            {"kind": "videos", "key": "all", "name": "All videos", "count": video_count},
        ],
        "people": [{**person, "kind": "person"} for person in people_albums],
        "manual": [
            {
                **album,
                "kind": "manual",
                "key": str(album["id"]),
                "count": album["count"] or 0,
                "photos": album["photos"] or 0,
                "videos": album["videos"] or 0,
            }
            for album in manual
        ],
        "years": [
            {**album, "kind": "year", "name": album["key"]}
            for album in years
        ],
        "months": [
            {**album, "kind": "month", "name": album["key"]}
            for album in months
        ],
        "folders": [
            {**album, "kind": "folder", "key": str(album["key"])}
            for album in folders
        ],
        "locations": [
            {
                **album,
                "kind": "gps",
                "key": f'{album["latitude"]:.2f},{album["longitude"]:.2f}',
                "name": f'{album["latitude"]:.2f}, {album["longitude"]:.2f}',
            }
            for album in locations
        ],
    }


def get_album_photos(kind: str, key: str, limit: int, offset: int) -> list[dict]:
    projection = """
        SELECT p.id, p.path, p.filename, p.size, p.width, p.height, p.taken_at,
               p.camera, p.latitude, p.longitude, p.sha256, p.media_type
        FROM photos p
        WHERE p.missing=0 AND
    """
    params: list = []
    if kind == "manual":
        if not key.isdigit():
            raise ValueError("Invalid manual album id")
        where = "p.id IN (SELECT photo_id FROM album_photos WHERE album_id=?)"
        params.append(int(key))
    elif kind == "person":
        if not key.isdigit(): raise ValueError("Invalid person id")
        where = "p.id IN (SELECT photo_id FROM faces WHERE person_id=?)"
        params.append(int(key))
    elif kind == "videos":
        where = "p.media_type='video'"
    elif kind == "year":
        if len(key) != 4 or not key.isdigit():
            raise ValueError("Invalid year")
        where = "substr(p.taken_at, 1, 4)=?"
        params.append(key)
    elif kind == "month":
        year, separator, month = key.partition("-")
        if (
            len(year) != 4
            or not year.isdigit()
            or separator != "-"
            or not month.isdigit()
            or int(month) < 1
            or int(month) > 12
        ):
            raise ValueError("Invalid month")
        where = "substr(p.taken_at, 1, 4)=? AND substr(p.taken_at, 6, 2)=?"
        params.extend((year, month.zfill(2)))
    elif kind == "folder":
        if not key.isdigit():
            raise ValueError("Invalid folder id")
        where = "p.folder_id=?"
        params.append(int(key))
    elif kind == "gps":
        try:
            latitude_text, longitude_text = key.split(",", 1)
            latitude = float(latitude_text)
            longitude = float(longitude_text)
        except (ValueError, TypeError):
            raise ValueError("Invalid GPS location") from None
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise ValueError("Invalid GPS location")
        where = "ROUND(p.latitude, 2)=? AND ROUND(p.longitude, 2)=?"
        params.extend((latitude, longitude))
    elif kind == "on_this_day":
        if not re.fullmatch(r"\d{2}-\d{2}", key):
            raise ValueError("Invalid On this day date")
        where = "REPLACE(substr(p.taken_at, 6, 5), ':', '-')=?"
        params.append(key)
    elif kind == "recent":
        if key != "30":
            raise ValueError("Invalid recent period")
        where = "p.indexed_at IS NOT NULL AND datetime(p.indexed_at) >= datetime('now', '-30 days')"
    else:
        raise ValueError("Unsupported album type")

    with db() as connection:
        rows = connection.execute(
            projection + where + " ORDER BY COALESCE(p.taken_at, '') DESC, p.filename ASC LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()
    return [dict(row) for row in rows]


def persist_scan_status(state: dict) -> None:
    with db() as connection:
        connection.execute(
            "INSERT INTO scan_state(id, state_json) VALUES (1, ?) "
            "ON CONFLICT(id) DO UPDATE SET state_json=excluded.state_json",
            (json.dumps(state, ensure_ascii=False),),
        )


def update_scan_status(persist: bool = False, **updates) -> dict:
    with scan_status_lock:
        scan_status.update(updates)
        scan_status["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        state = copy.deepcopy(scan_status)
    if persist:
        persist_scan_status(state)
    return state


def get_scan_status() -> dict:
    with scan_status_lock:
        return copy.deepcopy(scan_status)


def load_scan_status() -> None:
    with db() as connection:
        row = connection.execute(
            "SELECT state_json FROM scan_state WHERE id=1"
        ).fetchone()
    if not row:
        return
    try:
        saved = json.loads(row["state_json"])
    except json.JSONDecodeError:
        return
    with scan_status_lock:
        scan_status.update(saved)
        interrupted = scan_status.get("status") in {
            "queued", "discovering", "scanning", "cancelling"
        }
        queue_stopped = interrupted or scan_status.get("status") == "paused"
        if "scan_paths" not in saved:
            scan_status["scan_paths"] = (
                [
                    item["path"]
                    for item in scan_status.get("locations", [])
                    if item.get("status") in {
                        "waiting", "discovering", "scanning", "cancelling"
                    }
                ]
                if interrupted
                else None
            )
        if queue_stopped:
            scan_status["status"] = "completed"
            scan_status["phase"] = ""
            scan_status["current_folder"] = ""
            scan_status["message"] = (
                "The app restarted. Resume paused locations when ready."
            )
        for location in scan_status.get("locations", []):
            if location.get("status") in {
                "waiting", "discovering", "scanning", "cancelling"
            }:
                location["status"] = "paused"
                location["message"] = (
                    "The app restarted. Resume this location to continue."
                )
        scan_status["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        state = copy.deepcopy(scan_status)
    persist_scan_status(state)


def load_paths() -> list[str]:
    if not CONFIG_FILE.exists():
        return []
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        return [str(path) for path in data.get("paths", [])]
    except (json.JSONDecodeError, OSError):
        return []


def load_scan_interval() -> str:
    if not CONFIG_FILE.exists():
        return "off"
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return "off"
    if not isinstance(data, dict):
        return "off"
    interval = data.get("scan_interval", "off")
    return (
        interval
        if isinstance(interval, str) and interval in SCAN_INTERVAL_SECONDS
        else "off"
    )


def save_scan_interval(interval: str) -> str:
    if not isinstance(interval, str) or interval not in SCAN_INTERVAL_SECONDS:
        raise ValueError("scan_interval must be off, 30m, 1h, 1d, or 30d")
    CONFIG_FILE.write_text(
        json.dumps(
            {"paths": load_paths(), "scan_interval": interval},
            indent=2,
        ),
        encoding="utf-8",
    )
    return interval


def save_paths(paths: Iterable[str]) -> list[str]:
    cleaned = []
    seen = set()
    for raw in paths:
        path = str(Path(raw).expanduser())
        resolved = str(Path(path).resolve())
        if resolved not in seen:
            seen.add(resolved)
            cleaned.append(resolved)
    CONFIG_FILE.write_text(
        json.dumps(
            {"paths": cleaned, "scan_interval": load_scan_interval()},
            indent=2,
        ),
        encoding="utf-8",
    )

    with db() as connection:
        connection.execute("UPDATE folders SET enabled=0")
        for path in cleaned:
            connection.execute(
                "INSERT INTO folders(path, enabled) VALUES (?, 1) "
                "ON CONFLICT(path) DO UPDATE SET enabled=1",
                (path,),
            )
    return cleaned


def rational_to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return float(value.numerator) / float(value.denominator)


def gps_to_decimal(values, reference):
    if not values:
        return None
    try:
        degrees = rational_to_float(values[0])
        minutes = rational_to_float(values[1])
        seconds = rational_to_float(values[2])
        decimal = degrees + minutes / 60 + seconds / 3600
        if str(reference).upper() in {"S", "W"}:
            decimal = -decimal
        return decimal
    except (IndexError, TypeError, ValueError, AttributeError):
        return None


def exif_metadata(image: Image.Image) -> dict:
    result = {}
    try:
        exif = image.getexif()
    except Exception:
        return result

    if not exif:
        return result

    date_value = exif.get(36867) or exif.get(36868) or exif.get(306)
    if date_value:
        result["taken_at"] = str(date_value).replace("\x00", "").strip()

    make = exif.get(271)
    model = exif.get(272)
    camera = " ".join(str(v).strip() for v in (make, model) if v)
    if camera:
        result["camera"] = camera

    try:
        gps_ifd = exif.get_ifd(0x8825)
        latitude = gps_to_decimal(gps_ifd.get(2), gps_ifd.get(1))
        longitude = gps_to_decimal(gps_ifd.get(4), gps_ifd.get(3))
        if latitude is not None:
            result["latitude"] = latitude
        if longitude is not None:
            result["longitude"] = longitude
    except Exception:
        pass
    return result


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_thumbnail(
    path: Path, photo_id: int, sha256: str | None, force: bool = False,
    taken_at: str | None = None, existing_relative_path: str | None = None,
) -> Path:
    relative = thumbnail_relative_path(photo_id, taken_at)
    thumb = thumbnail_file(relative, photo_id)
    thumb.parent.mkdir(parents=True, exist_ok=True)
    if thumb.exists() and thumb.stat().st_size > 0 and not force:
        return thumb
    # Reuse an older cache location when a photo's date metadata has changed.
    if existing_relative_path and existing_relative_path != relative:
        old_thumb = thumbnail_file(existing_relative_path, photo_id)
        if old_thumb.is_file() and old_thumb.stat().st_size > 0 and not force:
            try:
                old_thumb.replace(thumb)
                return thumb
            except OSError:
                pass
    temporary_thumb = thumb.with_name(f"{photo_id}.tmp.jpg")
    if path.suffix.lower() in VIDEO_EXTENSIONS:
        import imageio_ffmpeg

        last_error = "No video frame could be extracted"
        for seek_seconds in ("1", "0"):
            result = subprocess.run(
                [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-hide_banner",
                 "-loglevel", "error", "-ss", seek_seconds, "-i", str(path),
                 "-frames:v", "1",
                 "-vf", "scale=420:420:force_original_aspect_ratio=decrease",
                 "-q:v", "3", "-y", str(temporary_thumb)],
                capture_output=True, text=True, timeout=90, check=False,
            )
            if result.returncode == 0 and temporary_thumb.exists() and temporary_thumb.stat().st_size:
                temporary_thumb.replace(thumb)
                return thumb
            last_error = result.stderr.strip() or last_error
            temporary_thumb.unlink(missing_ok=True)
        placeholder = Image.new("RGB", (420, 260), (38, 42, 50))
        draw = ImageDraw.Draw(placeholder)
        draw.rectangle((174, 92, 246, 168), outline=(190, 198, 210), width=5)
        draw.polygon([(202, 108), (202, 152), (232, 130)], fill=(190, 198, 210))
        draw.text((112, 190), "Preview unavailable", fill=(220, 224, 232))
        placeholder.save(thumb, "JPEG", quality=82)
        return thumb
    try:
        with Image.open(path) as image:
            image = ImageOps.exif_transpose(image)
            image.thumbnail((420, 420), Image.Resampling.LANCZOS)
            if image.mode not in {"RGB", "L"}:
                image = image.convert("RGB")
            image.save(thumb, "JPEG", quality=82, optimize=True)
    except Exception:
        thumb.write_bytes(b"")
    return thumb


def update_location_status(path: str, persist: bool = False, **updates) -> dict:
    with scan_status_lock:
        locations = scan_status.setdefault("locations", [])
        target = next((item for item in locations if item["path"] == path), None)
        if target is None:
            target = {
                "path": path,
                "status": "waiting",
                "phase": "",
                "total": None,
                "discovered": 0,
                "photos": 0,
                "videos": 0,
                "checked": 0,
                "added": 0,
                "updated": 0,
                "missing": 0,
                "errors": [],
                "preview_errors": [],
                "message": "",
            }
            locations.append(target)
        target.update(updates)
        scan_paths = scan_status.get("scan_paths")
        tracked_locations = (
            [item for item in locations if item["path"] in scan_paths]
            if scan_paths is not None
            else locations
        )
        scan_status["checked"] = sum(item.get("checked", 0) for item in tracked_locations)
        scan_status["added"] = sum(item.get("added", 0) for item in tracked_locations)
        scan_status["updated"] = sum(item.get("updated", 0) for item in tracked_locations)
        scan_status["missing"] = sum(item.get("missing", 0) for item in tracked_locations)
        scan_status["photos"] = sum(item.get("photos", 0) for item in tracked_locations)
        scan_status["videos"] = sum(item.get("videos", 0) for item in tracked_locations)
        scan_status["discovered"] = sum(item.get("discovered", 0) for item in tracked_locations)
        statuses = {item.get("status") for item in tracked_locations}
        if statuses.intersection({"discovering", "scanning", "cancelling"}):
            scan_status["status"] = "scanning"
        elif "waiting" in statuses:
            scan_status["status"] = "queued"
        totals = [item.get("total") for item in tracked_locations]
        scan_status["total"] = (
            sum(totals) if totals and all(total is not None for total in totals) else None
        )
        if target["status"] in {"discovering", "scanning", "paused", "cancelling"}:
            scan_status["current_folder"] = path
            scan_status["message"] = target.get("message", "")
            scan_status["phase"] = target.get("phase", "")
        elif scan_status.get("current_folder") == path:
            scan_status["current_folder"] = ""
            scan_status["message"] = target.get("message", "")
            scan_status["phase"] = target.get("phase", "")
        scan_status["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        state = copy.deepcopy(scan_status)
    if persist:
        persist_scan_status(state)
    return state


def get_location_control(path: str) -> dict:
    with scan_status_lock:
        return scan_controls[path]


def stop_location_if_requested(path: str, control: dict, phase: str) -> bool:
    if control["cancel"].is_set():
        update_location_status(
            path,
            status="cancelled",
            phase="",
            message="Cancelled.",
            persist=True,
        )
        return True
    if not control["resume"].is_set():
        update_location_status(
            path,
            status="paused",
            phase=phase,
            message=f"Paused during {phase}. Resume this location when ready.",
            persist=True,
        )
        return True
    return False


def cleanup_expired_missing_photos(retention_days: int = 7) -> int:
    """Permanently remove media records missing for at least retention_days.

    Originals are never touched. Related app metadata is cleaned before the
    photo row, and thumbnail files are unlinked only after the DB transaction
    commits successfully.
    """
    cutoff = datetime.now(timezone.utc).timestamp() - retention_days * 86400
    cutoff_text = datetime.fromtimestamp(cutoff, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    removed_ids: list[int] = []
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        rows = connection.execute(
            "SELECT id, thumbnail_path FROM photos WHERE missing=1 AND missing_since IS NOT NULL AND missing_since<=?",
            (cutoff_text,),
        ).fetchall()
        removed_ids = [int(row["id"]) for row in rows]
        removed_thumbnail_paths = [(int(row["id"]), row["thumbnail_path"]) for row in rows]
        removed_face_ids: list[int] = []
        if removed_ids:
            placeholders = ",".join("?" for _ in removed_ids)
            # Clear album cover pointers before deleting membership and photo rows.
            connection.execute(
                f"UPDATE albums SET cover_photo_id=NULL WHERE cover_photo_id IN ({placeholders})",
                removed_ids,
            )
            connection.execute(f"DELETE FROM album_photos WHERE photo_id IN ({placeholders})", removed_ids)
            connection.execute(f"DELETE FROM similar_photo_groups WHERE photo_id IN ({placeholders})", removed_ids)
            removed_face_ids = [int(row[0]) for row in connection.execute(
                f"SELECT id FROM faces WHERE photo_id IN ({placeholders})", removed_ids
            ).fetchall()]
            connection.execute(f"DELETE FROM faces WHERE photo_id IN ({placeholders})", removed_ids)
            connection.execute(f"DELETE FROM photos WHERE id IN ({placeholders}) AND missing=1", removed_ids)
    # Never delete original media. Only app-generated cached thumbnail files.
    for photo_id, relative_path in removed_thumbnail_paths:
        try:
            thumb = thumbnail_file(relative_path, photo_id)
            thumb.unlink(missing_ok=True)
            thumb.with_name(f"{photo_id}.tmp.jpg").unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
    for face_id in removed_face_ids:
        try:
            # Remove only the generated ID-based face cache and legacy copies.
            face_root = THUMB_DIR / "faces"
            if face_root.exists():
                for candidate in face_root.rglob(f"face_{face_id}.jpg"):
                    candidate.unlink(missing_ok=True)
            (THUMB_DIR / f"face_{face_id}.jpg").unlink(missing_ok=True)
        except OSError:
            pass
    if removed_ids:
        print(f"Cleaned up {len(removed_ids)} media records missing for over {retention_days} days.", flush=True)
    return len(removed_ids)


def scan_location(raw: str, control: dict) -> None:
    folder = Path(raw).expanduser().resolve()
    path_key = str(folder)
    update_location_status(
        path_key,
        status="discovering",
        phase="discovering",
        total=None,
        discovered=0,
        photos=0,
        videos=0,
        checked=0,
        added=0,
        updated=0,
        missing=0,
        errors=[],
        preview_errors=[],
        message=f"Finding media in {folder}",
        persist=True,
    )
    if stop_location_if_requested(path_key, control, "discovery"):
        return
    if not folder.exists():
        reason = "Folder not found"
        update_location_status(
            path_key, status="unavailable", phase="", message=reason, persist=True
        )
        update_scan_status(
            skipped=get_scan_status().get("skipped", [])
            + [{"path": path_key, "reason": reason}],
            persist=True,
        )
        return
    if not folder.is_dir():
        reason = "Path is not a folder"
        update_location_status(
            path_key, status="unavailable", phase="", message=reason, persist=True
        )
        update_scan_status(
            skipped=get_scan_status().get("skipped", [])
            + [{"path": path_key, "reason": reason}],
            persist=True,
        )
        return

    media_files = []
    photo_count = video_count = 0
    errors = []
    for path in folder.rglob("*"):
        if control["cancel"].is_set():
            stop_location_if_requested(path_key, control, "discovery")
            return
        if not control["resume"].is_set():
            update_location_status(
                path_key,
                discovered=len(media_files),
                photos=photo_count,
                videos=video_count,
                errors=errors.copy(),
            )
            if stop_location_if_requested(path_key, control, "discovery"):
                return
        try:
            if not path.is_file() or path.suffix.lower() not in MEDIA_EXTENSIONS:
                continue
        except OSError as exc:
            errors.append({"path": str(path), "reason": str(exc)})
            continue
        media_files.append(path)
        if path.suffix.lower() in VIDEO_EXTENSIONS:
            video_count += 1
        else:
            photo_count += 1
        discovered = len(media_files)
        if discovered % SCAN_BATCH_SIZE == 0:
            update_location_status(
                path_key,
                discovered=discovered,
                photos=photo_count,
                videos=video_count,
                errors=errors.copy(),
            )

    total = len(media_files)
    update_location_status(
        path_key,
        total=total,
        discovered=total,
        photos=photo_count,
        videos=video_count,
        errors=errors.copy(),
        status="scanning",
        phase="scanning",
        message=f"Found {photo_count} photos and {video_count} videos.",
        persist=True,
    )
    if stop_location_if_requested(path_key, control, "scanning"):
        return

    added = updated = removed = checked = 0
    preview_errors = []
    seen_paths = set()
    batch_count = 0
    paused = False
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    connection = db()
    try:
        connection.execute("BEGIN")
        row = connection.execute(
            "INSERT INTO folders(path, enabled) VALUES (?, 1) "
            "ON CONFLICT(path) DO UPDATE SET enabled=1 RETURNING id",
            (path_key,),
        ).fetchone()
        folder_id = row["id"]

        for path in media_files:
            if control["cancel"].is_set():
                break
            if not control["resume"].is_set():
                connection.commit()
                paused = True
                break

            try:
                resolved = str(path.resolve())
                stat = path.stat()
            except OSError as exc:
                checked += 1
                errors.append({"path": str(path), "reason": str(exc)})
                update_location_status(
                    path_key, checked=checked, errors=errors.copy()
                )
                continue

            seen_paths.add(resolved)
            existing = connection.execute(
                "SELECT * FROM photos WHERE path=?", (resolved,)
            ).fetchone()
            checked += 1
            batch_count += 1

            if (
                existing
                and existing["size"] == stat.st_size
                and existing["mtime_ns"] == stat.st_mtime_ns
            ):
                if existing["missing"]:
                    connection.execute("UPDATE photos SET missing=0, missing_since=NULL WHERE id=?", (existing["id"],))
                    updated += 1
            else:
                width = height = None
                metadata = {}
                try:
                    with Image.open(path) as image:
                        width, height = image.size
                        metadata = exif_metadata(image)
                except Exception:
                    pass
                digest = (
                    None if path.suffix.lower() in VIDEO_EXTENSIONS else sha256_file(path)
                )
                now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                media_type = "video" if path.suffix.lower() in VIDEO_EXTENSIONS else "photo"
                values = (
                    resolved, folder_id, path.name, stat.st_size, stat.st_mtime_ns,
                    digest, width, height, metadata.get("taken_at"), metadata.get("camera"),
                    metadata.get("latitude"), metadata.get("longitude"), media_type, now,
                )
                if existing:
                    connection.execute(
                        """
                        UPDATE photos SET folder_id=?, filename=?, size=?, mtime_ns=?,
                        sha256=?, width=?, height=?, taken_at=?, camera=?,
                        latitude=?, longitude=?, media_type=?, missing=0, missing_since=NULL, indexed_at=?
                        WHERE id=?""",
                        values[1:] + (existing["id"],),
                    )
                    updated += 1
                    photo_id = existing["id"]
                    force_thumbnail = True
                else:
                    cursor = connection.execute(
                        """
                        INSERT INTO photos(path, folder_id, filename, size, mtime_ns, sha256,
                        width, height, taken_at, camera, latitude, longitude, media_type,
                        missing, indexed_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
                        values,
                    )
                    added += 1
                    photo_id = cursor.lastrowid
                    force_thumbnail = False
                try:
                    old_thumb_path = existing["thumbnail_path"] if existing and "thumbnail_path" in existing.keys() else None
                    thumb = create_thumbnail(
                        path, photo_id, digest, force=force_thumbnail,
                        taken_at=metadata.get("taken_at"), existing_relative_path=old_thumb_path,
                    )
                    new_relative_path = thumb.relative_to(THUMB_DIR).as_posix()
                    connection.execute(
                        "UPDATE photos SET thumbnail_path=? WHERE id=?",
                        (new_relative_path, photo_id),
                    )
                    if old_thumb_path and old_thumb_path != new_relative_path:
                        try:
                            thumbnail_file(old_thumb_path, photo_id).unlink(missing_ok=True)
                        except (OSError, ValueError):
                            pass
                except Exception as exc:
                    preview_errors.append({"path": resolved, "reason": str(exc)})

            update_location_status(
                path_key,
                checked=checked,
                added=added,
                updated=updated,
                preview_errors=preview_errors.copy(),
            )
            if batch_count >= SCAN_BATCH_SIZE:
                connection.commit()
                persist_scan_status(get_scan_status())
                connection.execute("BEGIN")
                batch_count = 0

        cancelled = control["cancel"].is_set()
        paused = paused or (not cancelled and not control["resume"].is_set())
        if not cancelled and not paused:
            for row in connection.execute(
                "SELECT id, path FROM photos WHERE folder_id=? AND missing=0", (folder_id,)
            ):
                if row["path"] not in seen_paths:
                    connection.execute(
                        "UPDATE photos SET missing=1, missing_since=? WHERE id=? AND missing=0",
                        (now, row["id"]),
                    )
                    removed += 1
            connection.execute(
                "UPDATE folders SET last_scanned_at=? WHERE id=?", (now, folder_id)
            )
        connection.commit()
        if not cancelled and not paused:
            cleanup_expired_missing_photos()
        update_location_status(
            path_key,
            status="cancelled" if cancelled else "paused" if paused else "completed",
            phase="paused" if paused else "",
            checked=checked,
            added=added,
            updated=updated,
            missing=removed,
            errors=errors.copy(),
            preview_errors=preview_errors.copy(),
            message=(
                f"Cancelled after {checked} files; saved progress can be resumed."
                if cancelled
                else (
                    f"Paused after {checked} files; resume this location to continue."
                    if paused
                    else f"Finished: {photo_count} photos, {video_count} videos."
                )
            ),
            persist=True,
        )
    finally:
        connection.close()


def scan_worker() -> None:
    try:
        while True:
            with scan_queue_lock:
                if scan_queue:
                    path = scan_queue.pop(0)
                else:
                    status = get_scan_status()
                    status_by_path = {
                        item["path"]: item for item in status.get("locations", [])
                    }
                    paths = status.get("scan_paths") or []
                    locations = [
                        status_by_path[path]
                        for path in paths
                        if path in status_by_path
                    ]
                    unfinished = [
                        item for item in locations
                        if item.get("status") in {
                            "waiting", "discovering", "scanning", "cancelling"
                        }
                    ]
                    paused_count = sum(
                        item.get("status") == "paused" for item in locations
                    )
                    if unfinished:
                        update_scan_status(
                            status="error",
                            phase="",
                            current_folder="",
                            message="The scan queue ended with locations still waiting.",
                            persist=True,
                        )
                    else:
                        update_scan_status(
                            status="completed",
                            phase="",
                            current_folder="",
                            message=(
                                f"Scan queue finished. {paused_count} location(s) remain paused."
                                if paused_count
                                else "All queued locations have finished."
                            ),
                            persist=True,
                        )
                    scan_lock.release()
                    return

            location = next(
                (item for item in get_scan_status().get("locations", []) if item["path"] == path),
                None,
            )
            if not location or location.get("status") in {
                "cancelled", "completed", "paused"
            }:
                continue
            control = get_location_control(path)
            update_scan_status(
                status="scanning",
                phase=location.get("status", "waiting"),
                current_folder=path,
                message=f"Scanning {path}",
                persist=True,
            )
            try:
                scan_location(path, control)
            except Exception as exc:
                location = next(
                    (item for item in get_scan_status().get("locations", []) if item["path"] == path),
                    {},
                )
                errors = location.get("errors", []) + [{"path": path, "reason": str(exc)}]
                update_location_status(
                    path,
                    status="error",
                    phase="",
                    message=str(exc),
                    errors=errors,
                    persist=True,
                )
    except Exception as exc:
        with scan_queue_lock:
            scan_queue.clear()
            update_scan_status(
                status="error",
                phase="",
                current_folder="",
                message=f"Scan failed: {exc}",
                persist=True,
            )
            if scan_lock.locked():
                scan_lock.release()


def start_scan(
    paths: Iterable[str] | None = None,
    *,
    enqueue_if_active: bool = False,
    skip_paused: bool = True,
) -> bool:
    selected = []
    seen = set()
    for raw in (load_paths() if paths is None else paths):
        normalized = str(Path(raw).expanduser().resolve())
        if normalized not in seen:
            seen.add(normalized)
            selected.append(normalized)

    with scan_queue_lock:
        worker_active = scan_lock.locked()
        if worker_active and not enqueue_if_active:
            return False

        current = get_scan_status()
        status_by_path = {
            item["path"]: item for item in current.get("locations", [])
        }
        eligible = []
        for path in selected:
            status = status_by_path.get(path, {}).get("status")
            if status in {"waiting", "discovering", "scanning", "cancelling"}:
                continue
            if skip_paused and status == "paused":
                continue
            eligible.append(path)
        if not eligible:
            return False

        if not worker_active:
            if not scan_lock.acquire(blocking=False):
                return False
            scan_queue.clear()

        with scan_status_lock:
            locations = copy.deepcopy(scan_status.get("locations", []))
            for path in eligible:
                location = next(
                    (item for item in locations if item["path"] == path),
                    None,
                )
                reset = {
                    "path": path,
                    "status": "waiting",
                    "phase": "",
                    "total": None,
                    "discovered": 0,
                    "photos": 0,
                    "videos": 0,
                    "checked": 0,
                    "added": 0,
                    "updated": 0,
                    "missing": 0,
                    "errors": [],
                    "preview_errors": [],
                    "message": "Queued.",
                }
                if location is None:
                    locations.append(reset)
                else:
                    location.update(reset)
                resume = threading.Event()
                resume.set()
                scan_controls[path] = {
                    "cancel": threading.Event(),
                    "resume": resume,
                }
            scan_status["locations"] = locations

        if worker_active:
            queue_paths = list(dict.fromkeys(
                (current.get("scan_paths") or []) + eligible
            ))
            scan_queue.extend(eligible)
            update_scan_status(
                scan_paths=queue_paths,
                message=f"Queued {len(eligible)} additional location(s).",
            )
            for path in eligible:
                update_location_status(
                    path,
                    status="waiting",
                    phase="",
                    total=None,
                    discovered=0,
                    photos=0,
                    videos=0,
                    checked=0,
                    added=0,
                    updated=0,
                    missing=0,
                    errors=[],
                    preview_errors=[],
                    message="Queued.",
                )
            return True

        scan_queue.extend(eligible)
        update_scan_status(
            job_id=str(uuid.uuid4()),
            status="queued",
            phase="queued",
            current_folder="",
            total=None,
            discovered=0,
            checked=0,
            added=0,
            updated=0,
            missing=0,
            photos=0,
            videos=0,
            skipped=[],
            errors=[],
            preview_errors=[],
            locations=locations,
            scan_paths=eligible,
            message=f"Queued {len(eligible)} locations.",
            persist=True,
        )
        try:
            threading.Thread(
                target=scan_worker,
                name="PictureOrgScan",
                daemon=True,
            ).start()
        except Exception as exc:
            scan_queue.clear()
            scan_lock.release()
            update_scan_status(
                status="error",
                message=f"Could not start scan: {exc}",
                persist=True,
            )
            raise
        return True


def scan_start_error() -> str:
    if scan_lock.locked():
        return "A scan is already in progress."
    paths = [
        str(Path(path).expanduser().resolve())
        for path in load_paths()
    ]
    if not paths:
        return "No locations are configured."
    status_by_path = {
        item["path"]: item.get("status")
        for item in get_scan_status().get("locations", [])
    }
    if all(status_by_path.get(path) == "paused" for path in paths):
        return "All configured locations are paused. Resume a location before scanning."
    if any(
        status_by_path.get(path) in {"waiting", "discovering", "scanning", "cancelling"}
        for path in paths
    ):
        return "A scan is already in progress."
    return "No locations are available to scan."


def control_location(path: str, action: str) -> bool:
    normalized = str(Path(path).expanduser().resolve())
    if action == "scan":
        return start_scan([normalized])
    if scan_lock.locked():
        with scan_status_lock:
            control = scan_controls.get(normalized)
            location = next(
                (item for item in scan_status.get("locations", []) if item["path"] == normalized),
                None,
            )
        if not control:
            return False
        if action == "pause":
            if not location or location.get("status") not in {
                "waiting", "discovering", "scanning"
            }:
                return False
            control["resume"].clear()
            update_location_status(
                normalized,
                status="paused",
                phase="paused",
                message="Pause requested. This location will save its current batch.",
            )
            return True
        if action == "cancel":
            if not location or location.get("status") not in {
                "waiting", "discovering", "scanning", "paused"
            }:
                return False
            if location.get("status") == "paused":
                control["cancel"].set()
                control["resume"].set()
                update_location_status(
                    normalized,
                    status="cancelled",
                    phase="",
                    message="Cancelled.",
                )
                return True
            control["cancel"].set()
            control["resume"].set()
            update_location_status(
                normalized,
                status="cancelling",
                phase="cancelling",
                message="Cancel requested. Saving this location's current batch.",
            )
            return True
        if action == "resume":
            return False
        return False

    if action == "resume":
        return start_scan([normalized], skip_paused=False)
    if action == "cancel":
        location = next(
            (
                item for item in get_scan_status().get("locations", [])
                if item["path"] == normalized
            ),
            None,
        )
        if location and location.get("status") == "paused":
            update_location_status(
                normalized,
                status="cancelled",
                phase="",
                message="Cancelled.",
                persist=True,
            )
            return True
    return False


def scan_scheduler(stop_event: threading.Event) -> None:
    current_interval = None
    next_scan_at = None
    while not stop_event.is_set():
        interval = load_scan_interval()
        interval_seconds = SCAN_INTERVAL_SECONDS[interval]
        if interval != current_interval:
            current_interval = interval
            next_scan_at = (
                time.monotonic() + interval_seconds
                if interval_seconds is not None
                else None
            )

        if next_scan_at is None or interval_seconds is None:
            stop_event.wait(1)
            continue

        delay = next_scan_at - time.monotonic()
        if delay <= 0:
            if load_paths():
                try:
                    if not start_scan():
                        print(f"Scheduled scan skipped: {scan_start_error()}")
                except Exception as exc:
                    print(f"Scheduled scan could not start: {exc}")
            next_scan_at = time.monotonic() + interval_seconds
            continue
        stop_event.wait(min(delay, 1))


def send_json(handler: BaseHTTPRequestHandler, status: int, payload: dict) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)


def send_file(handler: BaseHTTPRequestHandler, path: Path, download: bool = False) -> None:
    if not path.exists():
        handler.send_error(404)
        return
    size = path.stat().st_size
    start = 0
    end = size - 1
    status = 200
    range_header = handler.headers.get("Range")
    if range_header:
        unit, separator, requested_range = range_header.partition("=")
        try:
            if not separator or unit.strip().lower() != "bytes" or "," in requested_range:
                raise ValueError
            range_start, range_end = requested_range.split("-", 1)
            if range_start:
                start = int(range_start)
                end = int(range_end) if range_end else size - 1
            elif range_end:
                suffix_length = int(range_end)
                if suffix_length <= 0:
                    raise ValueError
                start = max(0, size - suffix_length)
                end = size - 1
            else:
                raise ValueError
            if start < 0 or start >= size or end < start:
                raise ValueError
            end = min(end, size - 1)
            status = 206
        except ValueError:
            handler.send_response(416)
            handler.send_header("Accept-Ranges", "bytes")
            handler.send_header("Content-Range", f"bytes */{size}")
            handler.end_headers()
            return

    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    content_length = end - start + 1 if size else 0
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(content_length))
    handler.send_header("Accept-Ranges", "bytes")
    if status == 206:
        handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    if download:
        handler.send_header("Content-Disposition", f'inline; filename="{path.name}"')
    handler.end_headers()
    if handler.command == "HEAD" or content_length == 0:
        return
    with path.open("rb") as source:
        source.seek(start)
        remaining = content_length
        while remaining:
            chunk = source.read(min(1024 * 1024, remaining))
            if not chunk:
                break
            handler.wfile.write(chunk)
            remaining -= len(chunk)


def run_duplicate_scan() -> None:
    with duplicate_scan_lock:
        if duplicate_scan_status["status"] == "running":
            return
        duplicate_scan_status.update({"status": "running", "checked": 0, "total": 0, "groups": 0, "error": ""})
    try:
        with db() as connection:
            rows = connection.execute(
                "SELECT id, path, size, mtime_ns FROM photos WHERE missing=0 ORDER BY id"
            ).fetchall()
        duplicate_scan_status["total"] = len(rows)
        for row in rows:
            path = Path(row["path"])
            try:
                stat = path.stat()
                if stat.st_size != row["size"] or stat.st_mtime_ns != row["mtime_ns"]:
                    duplicate_scan_status["checked"] += 1
                    continue
                with db() as connection:
                    existing = connection.execute(
                        "SELECT sha256 FROM photos WHERE id=?", (row["id"],)
                    ).fetchone()
                if not existing or not existing["sha256"]:
                    digest = sha256_file(path)
                    after = path.stat()
                    if after.st_size == row["size"] and after.st_mtime_ns == row["mtime_ns"]:
                        with db() as connection:
                            connection.execute("UPDATE photos SET sha256=? WHERE id=?", (digest, row["id"]))
            except (OSError, PermissionError):
                pass
            duplicate_scan_status["checked"] += 1
        with db() as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM (SELECT sha256 FROM photos WHERE missing=0 AND sha256 IS NOT NULL GROUP BY sha256 HAVING COUNT(*) > 1)"
            ).fetchone()[0]
        duplicate_scan_status.update({"status": "completed", "groups": count})
    except Exception as exc:
        duplicate_scan_status.update({"status": "error", "error": str(exc)})


def perceptual_hash(path: Path) -> str | None:
    """Compute a 64-bit DCT perceptual hash for a local image."""
    try:
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source).convert("L").resize((32, 32), Image.Resampling.LANCZOS)
        pixels = [[image.getpixel((x, y)) for x in range(32)] for y in range(32)]
        cos_x = [[math.cos((2 * x + 1) * u * math.pi / 64) for x in range(32)] for u in range(8)]
        cos_y = [[math.cos((2 * y + 1) * v * math.pi / 64) for y in range(32)] for v in range(8)]
        coeffs = [sum(pixels[y][x] * cos_x[u][x] * cos_y[v][y]
                      for y in range(32) for x in range(32))
                  for v in range(8) for u in range(8)]
        median_values = sorted(coeffs[1:])
        median = median_values[len(median_values) // 2]
        bits = sum((1 << index) for index, value in enumerate(coeffs) if value > median)
        return f"{bits:016x}"
    except Exception:
        return None


class _HashNode:
    __slots__ = ("value", "row", "children")
    def __init__(self, value, row):
        self.value, self.row, self.children = value, row, {}


def _find_hash_matches(root, value: str, threshold: int):
    found, stack, target = [], [root] if root else [], int(value, 16)
    while stack:
        node = stack.pop()
        distance = (target ^ int(node.value, 16)).bit_count()
        if distance <= threshold:
            found.append(node.row)
        for edge, child in node.children.items():
            if distance - threshold <= edge <= distance + threshold:
                stack.append(child)
    return found


def _insert_hash(root, value: str, row):
    node, number = root, int(value, 16)
    while True:
        distance = (number ^ int(node.value, 16)).bit_count()
        if distance == 0:
            return
        child = node.children.get(distance)
        if child is None:
            node.children[distance] = _HashNode(value, row)
            return
        node = child


def run_similar_scan() -> None:
    with similar_scan_lock:
        if similar_scan_status["status"] == "running":
            return
        similar_scan_status.update({"status": "running", "checked": 0, "total": 0, "groups": 0, "error": ""})
    try:
        with db() as connection:
            rows = connection.execute(
                """SELECT id, path, size, mtime_ns, p_hash FROM photos
                   WHERE missing=0 AND media_type='photo' ORDER BY id"""
            ).fetchall()
        similar_scan_status["total"] = len(rows)
        for row in rows:
            if row["p_hash"]:
                similar_scan_status["checked"] += 1
                continue
            path = Path(row["path"])
            try:
                stat = path.stat()
                if stat.st_size == row["size"] and stat.st_mtime_ns == row["mtime_ns"]:
                    digest = perceptual_hash(path)
                    after = path.stat()
                    if digest and after.st_size == row["size"] and after.st_mtime_ns == row["mtime_ns"]:
                        with db() as connection:
                            connection.execute("UPDATE photos SET p_hash=? WHERE id=?", (digest, row["id"]))
            except OSError:
                pass
            similar_scan_status["checked"] += 1

        with db() as connection:
            indexed = connection.execute(
                """SELECT id, path, filename, size, width, height, taken_at, camera,
                          latitude, longitude, p_hash, media_type
                   FROM photos WHERE missing=0 AND media_type='photo' AND p_hash IS NOT NULL
                   ORDER BY id"""
            ).fetchall()

        root, parent = None, {}
        def find(item_id):
            parent.setdefault(item_id, item_id)
            if parent[item_id] != item_id:
                parent[item_id] = find(parent[item_id])
            return parent[item_id]
        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for row in indexed:
            if root is None:
                root = _HashNode(row["p_hash"], row)
                continue
            for match in _find_hash_matches(root, row["p_hash"], 6):
                union(row["id"], match["id"])
            _insert_hash(root, row["p_hash"], row)

        members = {}
        for row in indexed:
            if row["id"] in parent:
                members.setdefault(find(row["id"]), []).append(dict(row))
        groups = [items for items in members.values() if len(items) > 1]
        for items in groups:
            items.sort(key=lambda item: (-(item.get("width") or 0) * (item.get("height") or 0), -item["size"]))
        groups.sort(key=lambda items: (-len(items), items[0]["path"]))

        with db() as connection:
            connection.execute("DELETE FROM similar_photo_groups")
            for items in groups:
                group_key = str(min(item["id"] for item in items))
                connection.executemany(
                    "INSERT INTO similar_photo_groups(group_key, photo_id) VALUES (?, ?)",
                    [(group_key, item["id"]) for item in items],
                )
        similar_scan_status.update({"status": "completed", "groups": len(groups)})
    except Exception as exc:
        similar_scan_status.update({"status": "error", "error": str(exc)})




def get_people_catalog():
    with db() as connection:
        rows = connection.execute("""
            SELECT pe.id, pe.name, COUNT(DISTINCT f.id) AS face_count,
                   COUNT(DISTINCT f.photo_id) AS photo_count,
                   (SELECT f2.id FROM faces f2 WHERE f2.person_id=pe.id
                    GROUP BY f2.photo_id ORDER BY COUNT(*) DESC, f2.id LIMIT 1) AS cover_face_id
            FROM people pe JOIN faces f ON f.person_id=pe.id
            GROUP BY pe.id ORDER BY photo_count DESC, pe.id
        """).fetchall()
    with db() as connection:
        correction_count = connection.execute("SELECT COUNT(*) FROM face_feedback").fetchone()[0]
    return {"people": [dict(row) for row in rows], "status": dict(face_scan_status),
            "corrections": correction_count}


def run_face_scan():
    global face_scan_status
    try:
        _run_face_scan_impl()
    except Exception as exc:
        face_scan_status.update(status="error", error=f"Face scan failed: {exc}")


def _run_face_scan_impl():
    global face_scan_status
    if cv2 is None or np is None:
        face_scan_status.update(status="error", error="OpenCV is not installed. Install requirements.txt.")
        return
    if not FACE_DETECTION_MODEL.is_file() or not FACE_RECOGNITION_MODEL.is_file():
        face_scan_status.update(status="error", error="Face models missing. Put both ONNX files in the models folder.")
        return
    try:
        detector = cv2.FaceDetectorYN.create(str(FACE_DETECTION_MODEL), "", (320, 320),
                                             FACE_DETECTION_SCORE, 0.3, 5000)
        recognizer = cv2.FaceRecognizerSF.create(str(FACE_RECOGNITION_MODEL), "")
        with db() as connection:
            photos = connection.execute("""
                SELECT id, path FROM photos
                WHERE missing=0 AND media_type='photo'
                ORDER BY id
            """).fetchall()
        face_scan_status.update(status="running", checked=0, total=len(photos), faces=0, error="")
        for photo in photos:
            path = Path(photo["path"])
            try:
                image = cv2.imread(str(path))
                if image is None:
                    raise ValueError("Could not read image")
                height, width = image.shape[:2]
                scale = min(1.0, FACE_MAX_DETECT_SIDE / max(width, height))
                detect_image = image if scale == 1.0 else cv2.resize(image, (int(width * scale), int(height * scale)))
                dh, dw = detect_image.shape[:2]
                detector.setInputSize((dw, dh))
                _, detections = detector.detect(detect_image)
                found = []
                if detections is not None:
                    for detected_face in detections:
                        face = detected_face.copy()
                        face[:4] /= scale
                        face[4:14] /= scale
                        x, y, w, h = [float(v) for v in face[:4]]
                        if w < 40 or h < 40:
                            continue
                        aligned = recognizer.alignCrop(image, face)
                        feature = recognizer.feature(aligned).flatten().astype(float)
                        norm = float(np.linalg.norm(feature))
                        if not norm:
                            continue
                        feature = feature / norm
                        found.append((x, y, w, h, json.dumps(feature.tolist())))
                with db() as connection:
                    # Rescans replace this photo's face records, preserving people names.
                    connection.execute("DELETE FROM faces WHERE photo_id=?", (photo["id"],))
                    for x, y, w, h, embedding_json in found:
                        vector = np.asarray(json.loads(embedding_json), dtype=np.float32)
                        best_id, best_score = None, -1.0
                        candidates = connection.execute("SELECT id FROM people").fetchall()
                        for candidate in candidates:
                            candidate_id = candidate["id"]
                            samples = connection.execute(
                                "SELECT embedding FROM faces WHERE person_id=? LIMIT 30",
                                (candidate_id,)
                            ).fetchall()
                            learned = connection.execute(
                                "SELECT embedding FROM face_feedback WHERE person_id=?",
                                (candidate_id,)
                            ).fetchall()
                            if not samples and not learned:
                                continue
                            vectors = [json.loads(row["embedding"]) for row in samples]
                            vectors.extend(json.loads(row["embedding"]) for row in learned)
                            matrix = np.asarray(vectors, dtype=np.float32)
                            centroid = matrix.mean(axis=0)
                            centroid /= max(float(np.linalg.norm(centroid)), 1e-12)
                            score = max(float(np.max(matrix @ vector)), float(np.dot(vector, centroid)))
                            # Explicit split feedback acts as a negative example for the old identity.
                            exclusions = connection.execute(
                                "SELECT embedding FROM face_feedback WHERE avoid_person_id=?",
                                (candidate_id,)
                            ).fetchall()
                            if exclusions:
                                excluded_matrix = np.asarray(
                                    [json.loads(row["embedding"]) for row in exclusions], dtype=np.float32
                                )
                                # Use a stricter veto than the normal match threshold: a
                                # negative example should block near-duplicates of the
                                # corrected face, not broadly suppress similar-looking people.
                                if float(np.max(excluded_matrix @ vector)) >= max(FACE_MATCH_THRESHOLD, 0.62):
                                    continue
                            if score > best_score:
                                best_id, best_score = candidate_id, score
                        if best_id is None or best_score < FACE_MATCH_THRESHOLD:
                            cursor = connection.execute(
                                "INSERT INTO people(name, created_at) VALUES ('', ?)",
                                (datetime.now(timezone.utc).isoformat(timespec="seconds"),)
                            )
                            best_id = cursor.lastrowid
                        connection.execute("""
                            INSERT INTO faces(photo_id, person_id, x, y, width, height, embedding)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                        """, (photo["id"], best_id, x, y, w, h, embedding_json))
                face_scan_status["faces"] += len(found)
            except Exception:
                # A damaged or unsupported image should not stop the whole library scan.
                pass
            face_scan_status["checked"] += 1
        face_scan_status["people"] = get_people_catalog()["people"].__len__()
        face_scan_status.update(status="complete", error="")
    except Exception as exc:
        face_scan_status.update(status="error", error=str(exc))


def get_person_faces(person_id: int):
    with db() as connection:
        rows = connection.execute("""
            SELECT f.id, f.photo_id, f.x, f.y, f.width, f.height,
                   p.path, p.filename, p.taken_at
            FROM faces f JOIN photos p ON p.id=f.photo_id
            WHERE f.person_id=? ORDER BY COALESCE(p.taken_at,'' ) DESC, f.id
        """, (person_id,)).fetchall()
        person = connection.execute("SELECT id,name FROM people WHERE id=?", (person_id,)).fetchone()
    if not person:
        return None
    return {"person": dict(person), "faces": [dict(row) for row in rows]}


def make_face_crop(face_id: int) -> Path | None:
    with db() as connection:
        row = connection.execute("""
            SELECT f.x,f.y,f.width,f.height,f.person_id,p.path,p.taken_at FROM faces f
            JOIN photos p ON p.id=f.photo_id WHERE f.id=? AND p.missing=0
        """, (face_id,)).fetchone()
    if not row:
        return None
    relative = face_thumbnail_relative_path(face_id, row["person_id"])
    target = face_thumbnail_file(relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file() and target.stat().st_mtime >= Path(row['path']).stat().st_mtime:
        return target
    try:
        with Image.open(row['path']) as source:
            image = ImageOps.exif_transpose(source).convert('RGB')
            x,y,w,h = [float(row[k]) for k in ('x','y','width','height')]
            pad_x, pad_y = w*0.28, h*0.28
            bounds = (max(0,int(x-pad_x)), max(0,int(y-pad_y)),
                      min(image.width,int(x+w+pad_x)), min(image.height,int(y+h+pad_y)))
            image.crop(bounds).thumbnail((320,320))
            crop = image.crop(bounds)
            crop.thumbnail((320,320))
            crop.save(target, 'JPEG', quality=86, optimize=True)
        return target
    except Exception:
        return None


class RequestHandler(BaseHTTPRequestHandler):
    server_version = "PictureOrg/1.0"

    def do_HEAD(self):
        if urlparse(self.path).path == "/":
            send_file(self, STATIC_DIR / "index.html")
            return
        self.send_error(404)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/":
            path = "/index.html"

        if path.startswith("/api/"):
            self.handle_api_get(path, parse_qs(parsed.query))
            return

        if path.startswith("/static/"):
            file_path = (BASE_DIR / path.lstrip("/")).resolve()
            if BASE_DIR not in file_path.parents:
                self.send_error(403)
                return
            if file_path.is_file():
                send_file(self, file_path)
            else:
                self.send_error(404)
            return

        file_path = (STATIC_DIR / path.lstrip("/")).resolve()
        if STATIC_DIR in file_path.parents or file_path == STATIC_DIR:
            if file_path.is_file():
                send_file(self, file_path)
            else:
                self.send_error(404)
        else:
            self.send_error(403)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/faces/scan":
            with face_scan_lock:
                if face_scan_status.get("status") == "running":
                    send_json(self, 409, {"error": "Face scan is already running"})
                    return
                threading.Thread(target=run_face_scan, daemon=True).start()
            send_json(self, 202, {"status": "running"})
            return
        if parsed.path.startswith("/api/people/") and parsed.path.endswith("/rename"):
            try:
                person_id = int(parsed.path.split("/")[-2])
                length = int(self.headers.get("Content-Length", "0"))
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                name = data.get("name", "").strip()
                if len(name) > 80:
                    raise ValueError()
            except Exception:
                send_json(self, 400, {"error": "Provide a valid name (up to 80 characters)"})
                return
            with db() as connection:
                cursor = connection.execute("UPDATE people SET name=? WHERE id=?", (name, person_id))
            if not cursor.rowcount:
                send_json(self, 404, {"error": "Person not found"})
            else:
                send_json(self, 200, {"id": person_id, "name": name})
            return
        if parsed.path.startswith("/api/people/") and parsed.path.endswith("/merge"):
            try:
                source_id=int(parsed.path.split("/")[3]); length=int(self.headers.get("Content-Length","0")); data=json.loads(self.rfile.read(length).decode()); target_id=int(data.get("target_id"))
                if source_id==target_id: raise ValueError()
                with db() as connection:
                    if not connection.execute("SELECT 1 FROM people WHERE id=?",(source_id,)).fetchone() or not connection.execute("SELECT 1 FROM people WHERE id=?",(target_id,)).fetchone(): raise LookupError()
                    # Preserve the merged group's face embeddings as durable positive
                    # examples; otherwise a later full rescan could separate them again
                    # as its per-photo face rows are replaced.
                    connection.execute("""INSERT INTO face_feedback
                        (embedding, person_id, avoid_person_id, feedback_type, created_at)
                        SELECT embedding, ?, NULL, 'merge', ? FROM faces WHERE person_id=?""",
                        (target_id, datetime.now(timezone.utc).isoformat(timespec="seconds"), source_id))
                    moved_face_ids = [int(r[0]) for r in connection.execute("SELECT id FROM faces WHERE person_id=?", (source_id,)).fetchall()]
                    connection.execute("UPDATE faces SET person_id=? WHERE person_id=?", (target_id, source_id))
                    connection.execute("UPDATE face_feedback SET person_id=? WHERE person_id=?", (target_id, source_id))
                    connection.execute("UPDATE face_feedback SET avoid_person_id=? WHERE avoid_person_id=?", (target_id, source_id))
                    connection.execute("DELETE FROM face_feedback WHERE person_id=avoid_person_id")
                    connection.execute("DELETE FROM people WHERE id=?", (source_id,))
                for moved_face_id in moved_face_ids:
                    move_face_thumbnail_to_person(moved_face_id, target_id)
                send_json(self,200,{"status":"merged","person_id":target_id})
            except LookupError: send_json(self,404,{"error":"Person not found"})
            except Exception: send_json(self,400,{"error":"Provide a valid target_id"})
            return
        if parsed.path.startswith("/api/people/") and parsed.path.endswith("/split-selected"):
            try:
                source_id = int(parsed.path.split("/")[3])
                length = int(self.headers.get("Content-Length", "0"))
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                face_ids = sorted({int(value) for value in data.get("face_ids", [])})
                if not face_ids: raise ValueError("Select at least one face")
                now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                with db() as connection:
                    placeholders = ",".join("?" for _ in face_ids)
                    rows = connection.execute(
                        f"SELECT id, embedding FROM faces WHERE person_id=? AND id IN ({placeholders})",
                        [source_id, *face_ids]).fetchall()
                    if len(rows) != len(face_ids): raise ValueError("Some selected faces no longer belong to this person")
                    cur = connection.execute("INSERT INTO people(name,created_at) VALUES ('',?)", (now,))
                    new_id = cur.lastrowid
                    connection.execute(
                        f"UPDATE faces SET person_id=? WHERE person_id=? AND id IN ({placeholders})",
                        [new_id, source_id, *face_ids])
                    connection.executemany("""INSERT INTO face_feedback
                        (embedding, person_id, avoid_person_id, feedback_type, created_at)
                        VALUES (?, ?, ?, 'split', ?)""",
                        [(row["embedding"], new_id, source_id, now) for row in rows])
                for moved_face_id in face_ids:
                    move_face_thumbnail_to_person(moved_face_id, new_id)
                send_json(self, 200, {"status":"split", "person_id":new_id, "faces_moved":len(rows)})
            except Exception as exc:
                send_json(self, 400, {"error":str(exc)})
            return
        if parsed.path.startswith("/api/people/") and parsed.path.endswith("/move-selected"):
            try:
                source_id = int(parsed.path.split("/")[3])
                length = int(self.headers.get("Content-Length", "0"))
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                target_id = int(data.get("target_id"))
                face_ids = sorted({int(value) for value in data.get("face_ids", [])})
                if source_id == target_id: raise ValueError("Choose a different person")
                if not face_ids: raise ValueError("Select at least one face")
                now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                with db() as connection:
                    placeholders = ",".join("?" for _ in face_ids)
                    rows = connection.execute(
                        f"SELECT id, embedding FROM faces WHERE person_id=? AND id IN ({placeholders})",
                        [source_id, *face_ids]).fetchall()
                    if len(rows) != len(face_ids): raise ValueError("Some selected faces no longer belong to this person")
                    if not connection.execute("SELECT 1 FROM people WHERE id=?", (target_id,)).fetchone():
                        raise LookupError("Target person not found")
                    connection.executemany("""INSERT INTO face_feedback
                        (embedding, person_id, avoid_person_id, feedback_type, created_at)
                        VALUES (?, ?, NULL, 'merge', ?)""",
                        [(row["embedding"], target_id, now) for row in rows])
                    connection.execute(
                        f"UPDATE faces SET person_id=? WHERE person_id=? AND id IN ({placeholders})",
                        [target_id, source_id, *face_ids])
                for moved_face_id in face_ids:
                    move_face_thumbnail_to_person(moved_face_id, target_id)
                send_json(self, 200, {"status":"merged", "target_id":target_id, "faces_moved":len(rows)})
            except LookupError as exc:
                send_json(self, 404, {"error":str(exc)})
            except Exception as exc:
                send_json(self, 400, {"error":str(exc)})
            return
        if parsed.path.startswith("/api/faces/") and parsed.path.endswith("/split"):
            try:
                face_id=int(parsed.path.split("/")[3])
                with db() as connection:
                    face=connection.execute("SELECT person_id,embedding FROM faces WHERE id=?",(face_id,)).fetchone()
                    if not face: raise LookupError()
                    old_person_id = face["person_id"]
                    cur=connection.execute("INSERT INTO people(name,created_at) VALUES ('',?)",(datetime.now(timezone.utc).isoformat(timespec="seconds"),))
                    new_id=cur.lastrowid
                    connection.execute("UPDATE faces SET person_id=? WHERE id=?",(new_id,face_id))
                    # Persist the corrected face as a positive example for its new identity
                    # and an explicit negative example for the identity it was split from.
                    connection.execute("""INSERT INTO face_feedback
                        (embedding, person_id, avoid_person_id, feedback_type, created_at)
                        VALUES (?, ?, ?, 'split', ?)""",
                        (face["embedding"], new_id, old_person_id,
                         datetime.now(timezone.utc).isoformat(timespec="seconds")))
                move_face_thumbnail_to_person(face_id, new_id)
                send_json(self,200,{"status":"split","person_id":new_id})
            except LookupError: send_json(self,404,{"error":"Face not found"})
            except Exception as exc: send_json(self,400,{"error":str(exc)})
            return
        if parsed.path == "/api/duplicates/scan":
            with duplicate_scan_lock:
                running = duplicate_scan_status["status"] == "running"
            if not running:
                threading.Thread(target=run_duplicate_scan, daemon=True).start()
            send_json(self, 202, {"status": "running"})
            return
        if parsed.path == "/api/similar/scan":
            with similar_scan_lock:
                running = similar_scan_status["status"] == "running"
            if not running:
                threading.Thread(target=run_similar_scan, daemon=True).start()
            send_json(self, 202, {"status": "running"})
            return
        if parsed.path == "/api/similar/scan":
            with similar_scan_lock:
                running = similar_scan_status["status"] == "running"
            if not running:
                threading.Thread(target=run_similar_scan, daemon=True).start()
            send_json(self, 202, {"status": "running"})
            return
        if parsed.path == "/api/albums":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                send_json(self, 400, {"error": "Provide valid album details"})
                return
            if not isinstance(data, dict):
                send_json(self, 400, {"error": "Album details must be an object"})
                return
            name = data.get("name")
            category = data.get("category", "phase")
            if not isinstance(name, str) or not name.strip() or len(name.strip()) > 120:
                send_json(self, 400, {"error": "Album name must be 1 to 120 characters"})
                return
            if not isinstance(category, str) or category not in {"phase", "custom"}:
                send_json(self, 400, {"error": "Album category must be phase or custom"})
                return
            parent_id = data.get("parent_id")
            if parent_id is not None and (type(parent_id) is not int or parent_id < 1):
                send_json(self, 400, {"error": "parent_id must be a positive integer"}); return
            created_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            with db() as connection:
                if parent_id is not None and not connection.execute("SELECT 1 FROM albums WHERE id=?", (parent_id,)).fetchone():
                    send_json(self, 404, {"error": "Parent album not found"}); return
                cursor = connection.execute(
                    "INSERT INTO albums(name, category, created_at, parent_id) VALUES (?, ?, ?, ?)",
                    (name.strip(), category, created_at, parent_id),
                )
                album_id = cursor.lastrowid
            send_json(
                self,
                201,
                {
                    "id": album_id,
                    "name": name.strip(),
                    "category": category,
                    "created_at": created_at,
                    "count": 0,
                },
            )
            return
        if parsed.path == "/api/albums/photos":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                send_json(self, 400, {"error": "Provide valid album photo details"})
                return
            if not isinstance(data, dict):
                send_json(self, 400, {"error": "Album photo details must be an object"})
                return
            album_id = data.get("album_id")
            photo_ids = data.get("photo_ids")
            if type(album_id) is not int or album_id < 1:
                send_json(self, 400, {"error": "album_id must be a positive integer"})
                return
            if (
                not isinstance(photo_ids, list)
                or not photo_ids
                or len(photo_ids) > 500
                or any(type(photo_id) is not int or photo_id < 1 for photo_id in photo_ids)
            ):
                send_json(self, 400, {"error": "photo_ids must contain 1 to 500 positive integers"})
                return
            photo_ids = list(dict.fromkeys(photo_ids))
            with db() as connection:
                album = connection.execute(
                    "SELECT id FROM albums WHERE id=?", (album_id,)
                ).fetchone()
                if not album:
                    send_json(self, 404, {"error": "Album not found"})
                    return
                placeholders = ",".join("?" for _ in photo_ids)
                available = {
                    row["id"]
                    for row in connection.execute(
                        f"SELECT id FROM photos WHERE missing=0 AND id IN ({placeholders})",
                        photo_ids,
                    )
                }
                if available != set(photo_ids):
                    send_json(self, 404, {"error": "Some selected media items are unavailable"})
                    return
                previous_changes = connection.total_changes
                added_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                connection.executemany(
                    """
                    INSERT OR IGNORE INTO album_photos(album_id, photo_id, added_at)
                    VALUES (?, ?, ?)
                    """,
                    [(album_id, photo_id, added_at) for photo_id in photo_ids],
                )
                added = connection.total_changes - previous_changes
                count = connection.execute(
                    "SELECT COUNT(*) FROM album_photos WHERE album_id=?",
                    (album_id,),
                ).fetchone()[0]
            send_json(self, 200, {"added": added, "count": count})
            return
        if parsed.path == "/api/scan":
            if not start_scan(enqueue_if_active=True):
                send_json(self, 409, {"error": scan_start_error()})
                return
            send_json(self, 202, get_scan_status())
            return
        if parsed.path == "/api/scan/location":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                folder = data.get("path")
                action = data.get("action")
                if not isinstance(folder, str) or action not in {
                    "scan", "pause", "resume", "cancel"
                }:
                    send_json(self, 400, {"error": "Provide a path and valid location action"})
                    return
                if not control_location(folder, action):
                    send_json(self, 409, {"error": "That location cannot perform this action now"})
                    return
                send_json(self, 202, get_scan_status())
            except Exception as exc:
                send_json(self, 400, {"error": str(exc)})
            return
        self.send_error(404)

    def do_DELETE(self):
        parts = urlparse(self.path).path.strip("/").split("/")
        if len(parts) == 3 and parts[:2] == ["api", "albums"]:
            try:
                album_id = int(parts[2])
            except ValueError:
                send_json(self, 400, {"error": "Invalid album id"})
                return
            with db() as connection:
                exists = connection.execute(
                    "SELECT 1 FROM albums WHERE id=?", (album_id,)
                ).fetchone()
                if not exists:
                    send_json(self, 404, {"error": "Album not found"})
                    return
                connection.execute("UPDATE albums SET parent_id=NULL WHERE parent_id=?", (album_id,))
                connection.execute("DELETE FROM album_photos WHERE album_id=?", (album_id,))
                connection.execute("DELETE FROM albums WHERE id=?", (album_id,))
            send_json(self, 200, {"deleted": True})
            return
        if len(parts) == 4 and parts[:2] == ["api", "albums"] and parts[3] == "photos":
            try:
                album_id=int(parts[2]); length=int(self.headers.get("Content-Length","0")); data=json.loads(self.rfile.read(length).decode("utf-8"))
                ids=data.get("photo_ids") if isinstance(data,dict) else None
                if not isinstance(ids,list) or not ids or len(ids)>500 or any(type(x) is not int or x<1 for x in ids): raise ValueError()
            except (ValueError, json.JSONDecodeError, UnicodeDecodeError): send_json(self,400,{"error":"Provide 1 to 500 valid photo_ids"}); return
            with db() as connection:
                if not connection.execute("SELECT 1 FROM albums WHERE id=?",(album_id,)).fetchone(): send_json(self,404,{"error":"Album not found"}); return
                cursor=connection.executemany("DELETE FROM album_photos WHERE album_id=? AND photo_id=?",[(album_id,x) for x in set(ids)])
                if connection.execute("SELECT cover_photo_id FROM albums WHERE id=?",(album_id,)).fetchone()[0] in set(ids): connection.execute("UPDATE albums SET cover_photo_id=NULL WHERE id=?",(album_id,))
            send_json(self,200,{"removed":cursor.rowcount}); return
        if (
            len(parts) == 5
            and parts[:2] == ["api", "albums"]
            and parts[3] == "photos"
        ):
            try:
                album_id = int(parts[2])
                photo_id = int(parts[4])
            except ValueError:
                send_json(self, 400, {"error": "Invalid album or media id"})
                return
            with db() as connection:
                exists = connection.execute(
                    "SELECT 1 FROM albums WHERE id=?", (album_id,)
                ).fetchone()
                if not exists:
                    send_json(self, 404, {"error": "Album not found"})
                    return
                cursor = connection.execute(
                    "DELETE FROM album_photos WHERE album_id=? AND photo_id=?",
                    (album_id, photo_id),
                )
                connection.execute("UPDATE albums SET cover_photo_id=NULL WHERE id=? AND cover_photo_id=?", (album_id, photo_id))
            send_json(self, 200, {"removed": cursor.rowcount > 0})
            return
        self.send_error(404)

    def do_PUT(self):
        parsed = urlparse(self.path)
        album_match = re.fullmatch(r"/api/albums/(\d+)", parsed.path)
        if album_match:
            album_id = int(album_match.group(1))
            try:
                length = int(self.headers.get("Content-Length", "0")); data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                send_json(self, 400, {"error": "Provide valid album updates"}); return
            if not isinstance(data, dict): send_json(self, 400, {"error": "Album updates must be an object"}); return
            allowed = {"name", "description", "cover_photo_id", "parent_id"}
            if set(data) - allowed: send_json(self, 400, {"error": "Unsupported album field"}); return
            with db() as connection:
                album = connection.execute("SELECT id, parent_id FROM albums WHERE id=?", (album_id,)).fetchone()
                if not album: send_json(self, 404, {"error": "Album not found"}); return
                updates=[]; values=[]
                if "name" in data:
                    value=data["name"]
                    if not isinstance(value,str) or not value.strip() or len(value.strip())>120: send_json(self,400,{"error":"Album name must be 1 to 120 characters"}); return
                    updates.append("name=?"); values.append(value.strip())
                if "description" in data:
                    value=data["description"]
                    if not isinstance(value,str) or len(value)>1000: send_json(self,400,{"error":"Description must be at most 1000 characters"}); return
                    updates.append("description=?"); values.append(value.strip())
                if "cover_photo_id" in data:
                    value=data["cover_photo_id"]
                    if value is not None:
                        if type(value) is not int or not connection.execute("SELECT 1 FROM album_photos WHERE album_id=? AND photo_id=?",(album_id,value)).fetchone(): send_json(self,400,{"error":"Cover must be a photo in this album"}); return
                    updates.append("cover_photo_id=?"); values.append(value)
                if "parent_id" in data:
                    value=data["parent_id"]
                    if value == album_id: send_json(self,400,{"error":"An album cannot contain itself"}); return
                    if value is not None and (type(value) is not int or not connection.execute("SELECT 1 FROM albums WHERE id=?",(value,)).fetchone()): send_json(self,400,{"error":"Parent album not found"}); return
                    cursor=value
                    while cursor is not None:
                        if cursor==album_id: send_json(self,400,{"error":"Nested album cycle is not allowed"}); return
                        row=connection.execute("SELECT parent_id FROM albums WHERE id=?",(cursor,)).fetchone(); cursor=row["parent_id"] if row else None
                    updates.append("parent_id=?"); values.append(value)
                if updates: connection.execute("UPDATE albums SET "+", ".join(updates)+" WHERE id=?",(*values,album_id))
                result=dict(connection.execute("SELECT * FROM albums WHERE id=?",(album_id,)).fetchone())
            send_json(self,200,result); return
        if parsed.path == "/api/config":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(data, dict):
                    send_json(self, 400, {"error": "Configuration must be an object"})
                    return
                paths = data.get("paths", load_paths())
                if not isinstance(paths, list):
                    send_json(self, 400, {"error": "paths must be a list"})
                    return
                interval = data.get("scan_interval", load_scan_interval())
                if not isinstance(interval, str) or interval not in SCAN_INTERVAL_SECONDS:
                    send_json(
                        self,
                        400,
                        {"error": "scan_interval must be off, 30m, 1h, 1d, or 30d"},
                    )
                    return
                saved_paths = save_paths(paths) if "paths" in data else load_paths()
                if "scan_interval" in data:
                    save_scan_interval(interval)
                send_json(
                    self,
                    200,
                    {"paths": saved_paths, "scan_interval": interval},
                )
            except Exception as exc:
                send_json(self, 400, {"error": str(exc)})
            return
        self.send_error(404)

    def handle_api_get(self, path: str, query: dict[str, list[str]]) -> None:
        if path == "/api/people":
            send_json(self, 200, get_people_catalog())
            return
        if path == "/api/faces/status":
            send_json(self, 200, dict(face_scan_status))
            return
        if path.startswith("/api/people/") and path.endswith("/faces"):
            try: person_id = int(path.split("/")[3])
            except (ValueError, IndexError):
                send_json(self, 400, {"error":"Invalid person id"}); return
            result = get_person_faces(person_id)
            if result is None: send_json(self, 404, {"error":"Person not found"})
            else: send_json(self, 200, result)
            return
        if path.startswith("/api/faces/") and path.endswith("/crop"):
            try: face_id = int(path.split("/")[3])
            except (ValueError, IndexError): self.send_error(404); return
            crop = make_face_crop(face_id)
            if crop: send_file(self, crop)
            else: self.send_error(404)
            return
        if path == "/api/faces/benchmark":
            if cv2 is None or np is None or not FACE_DETECTION_MODEL.is_file() or not FACE_RECOGNITION_MODEL.is_file():
                send_json(self, 400, {"error":"OpenCV or face models are missing"}); return
            try:
                detector=cv2.FaceDetectorYN.create(str(FACE_DETECTION_MODEL), "", (320,320), FACE_DETECTION_SCORE, .3, 5000)
                recognizer=cv2.FaceRecognizerSF.create(str(FACE_RECOGNITION_MODEL), "")
                with db() as connection: samples=connection.execute("SELECT path FROM photos WHERE missing=0 AND media_type='photo' ORDER BY id LIMIT 30").fetchall()
                det_ms=rec_ms=0.0; checked=detected=0
                for sample in samples:
                    image=cv2.imread(sample['path'])
                    if image is None: continue
                    h,w=image.shape[:2]; scale=min(1.0,FACE_MAX_DETECT_SIDE/max(w,h))
                    work=image if scale==1.0 else cv2.resize(image,(int(w*scale),int(h*scale)))
                    wh=work.shape[1],work.shape[0]; detector.setInputSize(wh)
                    t=time.perf_counter(); _,faces=detector.detect(work); det_ms+=(time.perf_counter()-t)*1000
                    checked+=1
                    if faces is not None:
                        for f in faces:
                            if f[2]<24 or f[3]<24: continue
                            f=f.copy(); f[:4]/=scale; f[4:14]/=scale
                            t=time.perf_counter(); aligned=recognizer.alignCrop(image,f); recognizer.feature(aligned); rec_ms+=(time.perf_counter()-t)*1000; detected+=1
                send_json(self,200,{"photos":checked,"faces":detected,"detection_ms_total":round(det_ms,1),"recognition_ms_total":round(rec_ms,1),"detection_ms_per_photo":round(det_ms/max(checked,1),1),"recognition_ms_per_face":round(rec_ms/max(detected,1),1),"note":"CPU benchmark of current YuNet + SFace models; up to 30 indexed photos."})
            except Exception as exc: send_json(self,500,{"error":str(exc)})
            return
        if path == "/api/locations":
            # Aggregate coordinates to roughly kilometre-scale cells. The API
            # returns only indexed metadata and thumbnail IDs, never file bytes.
            with db() as connection:
                cells = connection.execute(
                    """SELECT ROUND(latitude, 2) AS latitude,
                              ROUND(longitude, 2) AS longitude,
                              COUNT(*) AS count
                       FROM photos
                       WHERE missing=0 AND media_type='photo'
                         AND latitude IS NOT NULL AND longitude IS NOT NULL
                         AND latitude BETWEEN -90 AND 90
                         AND longitude BETWEEN -180 AND 180
                       GROUP BY ROUND(latitude, 2), ROUND(longitude, 2)
                       ORDER BY count DESC"""
                ).fetchall()
                locations = []
                for cell in cells:
                    samples = connection.execute(
                        """SELECT id, filename, taken_at, width, height
                           FROM photos WHERE missing=0 AND media_type='photo'
                             AND ROUND(latitude, 2)=? AND ROUND(longitude, 2)=?
                           ORDER BY taken_at DESC LIMIT 8""",
                        (cell["latitude"], cell["longitude"]),
                    ).fetchall()
                    locations.append({
                        "latitude": cell["latitude"],
                        "longitude": cell["longitude"],
                        "count": cell["count"],
                        "photos": [dict(item) for item in samples],
                    })
            send_json(self, 200, {"locations": locations, "total": sum(x["count"] for x in cells)})
            return
        if path == "/api/config":
            saved_paths = load_paths()
            location_status = {
                item["path"]: item for item in get_scan_status().get("locations", [])
            }
            folders = []
            with db() as connection:
                for raw in saved_paths:
                    folder = Path(raw).expanduser().resolve()
                    try:
                        available = folder.is_dir()
                    except OSError:
                        available = False
                    row = connection.execute(
                        "SELECT id FROM folders WHERE path=?", (str(folder),)
                    ).fetchone()
                    counts = {"photos": 0, "videos": 0}
                    if row:
                        counts = dict(
                            connection.execute(
                                """
                                SELECT
                                    SUM(CASE WHEN media_type='photo' THEN 1 ELSE 0 END) AS photos,
                                    SUM(CASE WHEN media_type='video' THEN 1 ELSE 0 END) AS videos
                                FROM photos WHERE folder_id=? AND missing=0
                                """,
                                (row["id"],),
                            ).fetchone()
                        )
                    saved_status = location_status.get(str(folder), {})
                    folders.append(
                        {
                            "path": str(folder),
                            "available": available,
                            "photos": (
                                counts["photos"] or 0
                                if saved_status.get("status") == "unavailable"
                                else saved_status.get("photos", counts["photos"] or 0)
                            ),
                            "videos": (
                                counts["videos"] or 0
                                if saved_status.get("status") == "unavailable"
                                else saved_status.get("videos", counts["videos"] or 0)
                            ),
                            "status": saved_status.get("status", "idle"),
                            "total": saved_status.get("total"),
                            "checked": saved_status.get("checked", 0),
                            "message": saved_status.get("message", ""),
                        }
                    )
            send_json(
                self,
                200,
                {
                    "paths": saved_paths,
                    "folders": folders,
                    "scan_interval": load_scan_interval(),
                },
            )
            return

        if path == "/api/scan/status":
            send_json(self, 200, get_scan_status())
            return

        if path == "/api/duplicates/status":
            send_json(self, 200, dict(duplicate_scan_status))
            return

        if path == "/api/similar/status":
            send_json(self, 200, dict(similar_scan_status))
            return

        if path == "/api/similar":
            results = []
            with db() as connection:
                keys = connection.execute(
                    "SELECT group_key, COUNT(*) AS count FROM similar_photo_groups GROUP BY group_key ORDER BY count DESC"
                ).fetchall()
                for group in keys:
                    items = connection.execute(
                        """SELECT p.id, p.path, p.filename, p.size, p.width, p.height, p.taken_at,
                                  p.camera, p.latitude, p.longitude, p.p_hash, p.media_type
                           FROM similar_photo_groups g JOIN photos p ON p.id=g.photo_id
                           WHERE g.group_key=? AND p.missing=0 ORDER BY p.width*p.height DESC, p.size DESC""",
                        (group["group_key"],),
                    ).fetchall()
                    if len(items) > 1:
                        results.append({"count": len(items), "items": [dict(item) for item in items]})
            send_json(self, 200, {"groups": results})
            return

        if path == "/api/similar/status":
            send_json(self, 200, dict(similar_scan_status))
            return

        if path == "/api/similar":
            send_json(self, 200, {"groups": similar_groups_cache})
            return

        if path == "/api/duplicates":
            with db() as connection:
                groups = connection.execute(
                    """SELECT sha256, COUNT(*) AS copies, SUM(size) AS total_size
                       FROM photos WHERE missing=0 AND sha256 IS NOT NULL
                       GROUP BY sha256 HAVING COUNT(*) > 1 ORDER BY copies DESC, total_size DESC"""
                ).fetchall()
                results = []
                for group in groups:
                    items = connection.execute(
                        """SELECT id, path, filename, size, width, height, taken_at, camera,
                                  latitude, longitude, sha256, media_type
                           FROM photos WHERE missing=0 AND sha256=?
                           ORDER BY size DESC, path""", (group["sha256"],)
                    ).fetchall()
                    results.append({"hash": group["sha256"], "copies": group["copies"],
                                    "total_size": group["total_size"] or 0,
                                    "recoverable_size": max(0, (group["total_size"] or 0) - items[0]["size"]),
                                    "items": [dict(item) for item in items]})
            send_json(self, 200, {"groups": results})
            return

        if path == "/api/albums":
            send_json(self, 200, get_album_catalog())
            return

        if path == "/api/albums/photos":
            kind = query.get("kind", [""])[0]
            key = query.get("key", [""])[0]
            try:
                limit = min(max(int(query.get("limit", ["500"])[0]), 1), 500)
                offset = max(int(query.get("offset", ["0"])[0]), 0)
            except ValueError:
                send_json(self, 400, {"error": "limit and offset must be integers"})
                return
            if kind == "manual" and key.isdigit():
                with db() as connection:
                    exists = connection.execute(
                        "SELECT 1 FROM albums WHERE id=?", (int(key),)
                    ).fetchone()
                if not exists:
                    send_json(self, 404, {"error": "Album not found"})
                    return
            try:
                photos = get_album_photos(kind, key, limit, offset)
            except ValueError as exc:
                send_json(self, 400, {"error": str(exc)})
                return
            send_json(self, 200, {"photos": photos})
            return

        if path == "/api/stats":
            with db() as connection:
                stats = connection.execute(
                    """
                    SELECT COUNT(*) AS items,
                           SUM(CASE WHEN media_type='photo' THEN 1 ELSE 0 END) AS photos,
                           SUM(CASE WHEN media_type='video' THEN 1 ELSE 0 END) AS videos
                    FROM photos WHERE missing=0
                    """
                ).fetchone()
                folders = connection.execute(
                    "SELECT COUNT(*) AS folders FROM folders WHERE enabled=1"
                ).fetchone()
            send_json(
                self,
                200,
                {
                    "items": stats["items"],
                    "photos": stats["photos"] or 0,
                    "videos": stats["videos"] or 0,
                    "folders": folders["folders"],
                },
            )
            return

        if path == "/api/photos":
            search = (query.get("q", [""])[0] or "").strip().lower()
            limit = min(max(int(query.get("limit", ["100"])[0]), 1), 500)
            offset = max(int(query.get("offset", ["0"])[0]), 0)
            params = [0]
            sql = """
                SELECT id, path, filename, size, width, height, taken_at,
                       camera, latitude, longitude, sha256, media_type
                FROM photos WHERE missing=?
            """
            media_type = query.get("type", [""])[0]
            if media_type and media_type not in {"photo", "video"}:
                send_json(self, 400, {"error": "type must be photo or video"})
                return
            if media_type:
                sql += " AND media_type=?"
                params = [0, media_type]
            if search:
                sql += " AND (lower(filename) LIKE ? OR lower(path) LIKE ?)"
                term = f"%{search}%"
                media_params = [0, media_type] if media_type else [0]
                params = media_params + [term, term]
            date_from = (query.get("date_from", [""])[0] or "").strip()
            date_to = (query.get("date_to", [""])[0] or "").strip()
            sort_order = query.get("sort", ["modified_desc"])[0]
            if sort_order not in {"modified_desc", "name_asc"}:
                send_json(self, 400, {"error": "sort must be modified_desc or name_asc"})
                return
            if date_from:
                sql += " AND taken_at >= ?"
                params.append(date_from)
            if date_to:
                sql += " AND taken_at < ?"
                from datetime import date, timedelta
                try:
                    exclusive_to = (date.fromisoformat(date_to) + timedelta(days=1)).isoformat()
                except ValueError:
                    send_json(self, 400, {"error": "date_to must be YYYY-MM-DD"})
                    return
                params.append(exclusive_to)
            if date_from:
                from datetime import date
                try:
                    date.fromisoformat(date_from)
                except ValueError:
                    send_json(self, 400, {"error": "date_from must be YYYY-MM-DD"})
                    return
            params.extend([limit + 1, offset])
            order_sql = "mtime_ns DESC, filename COLLATE NOCASE ASC" if sort_order == "modified_desc" else "filename COLLATE NOCASE ASC, mtime_ns DESC"
            sql += f" ORDER BY {order_sql} LIMIT ? OFFSET ?"

            with db() as connection:
                rows = connection.execute(sql, params).fetchall()
            has_more = len(rows) > limit
            rows = rows[:limit]
            send_json(self, 200, {"photos": [dict(row) for row in rows], "has_more": has_more})
            return

        if path.startswith("/api/photos/") and path.endswith("/thumbnail"):
            try:
                photo_id = int(path.split("/")[-2])
            except (IndexError, ValueError):
                self.send_error(404)
                return
            with db() as connection:
                row = connection.execute(
                    "SELECT path, sha256, taken_at, thumbnail_path FROM photos WHERE id=?", (photo_id,)
                ).fetchone()
            if not row:
                self.send_error(404)
                return
            thumb = create_thumbnail(
                Path(row["path"]), photo_id, row["sha256"],
                taken_at=row["taken_at"], existing_relative_path=row["thumbnail_path"],
            )
            with db() as connection:
                connection.execute("UPDATE photos SET thumbnail_path=? WHERE id=?",
                                   (thumb.relative_to(THUMB_DIR).as_posix(), photo_id))
            send_file(self, thumb)
            return

        if path.startswith("/api/photos/") and path.endswith("/original"):
            try:
                photo_id = int(path.split("/")[-2])
            except (IndexError, ValueError):
                self.send_error(404)
                return
            with db() as connection:
                row = connection.execute(
                    "SELECT path FROM photos WHERE id=? AND missing=0", (photo_id,)
                ).fetchone()
            if not row:
                self.send_error(404)
                return
            original = Path(row["path"])
            if not any(original.is_relative_to(Path(folder).resolve()) for folder in load_paths()):
                self.send_error(403)
                return
            send_file(self, original)
            return

        self.send_error(404)


def get_lan_ipv4_addresses() -> list[str]:
    """Return usable LAN IPv4 addresses for displaying to the user."""
    addresses: set[str] = set()
    # Ask the OS which local interface it would use for an outbound IPv4 route.
    # UDP connect does not send a packet; it only resolves the route locally.
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 80))  # TEST-NET address; no traffic is sent.
        address = probe.getsockname()[0]
        if address and not address.startswith("127."):
            addresses.add(address)
    except OSError:
        pass
    finally:
        probe.close()

    # Also include active IPv4 addresses reported for the machine hostname.
    try:
        for address in socket.gethostbyname_ex(socket.gethostname())[2]:
            if address and not address.startswith("127.") and not address.startswith("169.254."):
                addresses.add(address)
    except OSError:
        pass
    return sorted(addresses)


def run(host: str = "0.0.0.0", port: int = 41731):
    init_db()
    cleanup_expired_missing_photos()
    load_scan_status()
    save_paths(load_paths())
    server = ThreadingHTTPServer((host, port), RequestHandler)
    scheduler_stop = threading.Event()
    threading.Thread(
        target=scan_scheduler,
        args=(scheduler_stop,),
        name="PictureOrgScanScheduler",
        daemon=True,
    ).start()
    print("\nPictureOrg is running.", flush=True)
    print(f"  This PC: http://127.0.0.1:{port}", flush=True)
    lan_addresses = get_lan_ipv4_addresses()
    if lan_addresses:
        print("  Other devices on the same Wi-Fi/LAN:", flush=True)
        for address in lan_addresses:
            print(f"    http://{address}:{port}", flush=True)
    else:
        print("  LAN address could not be detected. Check ipconfig for this PC's IPv4 address.", flush=True)
    print("\nNetwork access is limited by Windows Firewall and your Wi-Fi network.", flush=True)
    print("Anyone allowed onto this network may be able to view and download your indexed media.", flush=True)
    print("Do not use this on public/shared Wi-Fi or enable router port forwarding.", flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        # Ctrl+C is the normal, graceful way to stop the local server.
        print("\nStopping PictureOrg...", flush=True)
    finally:
        scheduler_stop.set()
        server.server_close()
        print("PictureOrg stopped.", flush=True)


if __name__ == "__main__":
    run()
