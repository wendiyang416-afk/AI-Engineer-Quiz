"""Reproducible demo data for the search / export scenario.

``python -m keepstack quiz-seed`` (after the normal ``seed``) adds a
"Harbor Campaign" collection covering the acceptance cases: tag
combinations, equal created_at values, a non-image asset, Chinese text and
fields with commas, quotes and newlines. Re-running refreshes the same rows.
"""
from __future__ import annotations

import hashlib
import io
import uuid as uuidlib

from PIL import Image

from . import ingest
from .db import get_conn, init_db, transaction

COLLECTION = "Harbor Campaign"
TIE = "2026-03-09T08:00:00+00:00"

# (filename, title, description, tags, created_at, status)
ASSETS = [
    ("harbor_sunrise.jpg", "Harbor sunrise, east pier", 'Pier at dawn, "golden" light',
     ("approved", "campaign"), "2026-03-20T08:00:00+00:00", "active"),
    ("harbor_night.jpg", "Harbor 码头夜景", "夜航灯光，码头吊机",
     ("approved", "campaign"), "2026-03-19T08:00:00+00:00", "active"),
    *[(f"harbor_buoy_{i:02d}.jpg", f"Harbor buoy {i:02d}", "", ("approved", "campaign"),
       f"2026-03-{18 - i:02d}T08:00:00+00:00", "active") for i in range(1, 9)],
    ("harbor_lighthouse.jpg", "Harbor 灯塔航标", "", ("approved", "campaign"), TIE, "active"),
    ("harbor_crane.jpg", 'Harbor crane, "east" pier', '第一行, with "quotes"\n第二行',
     ("approved", "campaign"), TIE, "active"),
    ("harbor_gauge.jpg", "Harbor tide gauge", "", ("approved", "campaign"), TIE, "active"),
    ("harbor_tide_table.txt", "Harbor 潮汐表", "", ("approved", "campaign"),
     "2026-03-08T08:00:00+00:00", "active"),
    # decoys: each one breaks a single condition
    ("harbor_crane_inspection.jpg", "Harbor crane inspection", "",
     ("approved", "campaign", "internal"), "2026-03-07T08:00:00+00:00", "active"),
    ("harbor_ferry_timetable.jpg", "Harbor ferry timetable", "", ("approved",),
     "2026-03-06T08:00:00+00:00", "active"),
    ("harbor_dredging.jpg", "Harbor dredging survey", "", ("campaign",),
     "2026-03-05T08:00:00+00:00", "active"),
    ("mountain_trail_map.jpg", "Mountain trail map", "", ("approved", "campaign"),
     "2026-03-04T08:00:00+00:00", "active"),
    ("harbor_deleted_draft.jpg", "Harbor deleted draft", "", ("approved", "campaign"),
     "2026-03-03T08:00:00+00:00", "deleted"),
]


def _bytes_for(filename: str, idx: int) -> bytes:
    if filename.endswith(".txt"):
        return b"Harbor tide table\n2026-03-08\n"
    buf = io.BytesIO()
    Image.new("RGB", (640, 480), (40 + idx * 9 % 180, 90, 160)).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def run_quiz_seed() -> None:
    init_db()
    conn = get_conn()
    row = conn.execute("SELECT id FROM collections WHERE name = ?", (COLLECTION,)).fetchone()
    if row:
        collection_id = row["id"]
    else:
        with transaction() as conn:
            collection_id = conn.execute(
                "INSERT INTO collections (uuid, name, description, kind, created_at) VALUES (?,?,?, 'folder', ?)",
                (str(uuidlib.uuid4()), COLLECTION, "Harbor search, tag filters and CSV export",
                 "2026-03-01T08:00:00+00:00")).lastrowid

    for idx, (filename, title, description, tags, created_at, status) in enumerate(ASSETS):
        data = _bytes_for(filename, idx)
        sha = hashlib.sha256(data).hexdigest()
        known = conn.execute("SELECT id FROM assets WHERE sha256 = ?", (sha,)).fetchone()
        asset_id = known["id"] if known else ingest.ingest_stream(
            io.BytesIO(data), filename, run_ai=False, title=title)["id"]
        with transaction() as conn:
            conn.execute(
                "UPDATE assets SET title = ?, description = ?, status = ?, created_at = ?, "
                "updated_at = ? WHERE id = ?",
                (title, description, status, created_at, created_at, asset_id))
            for name in tags:
                conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (name,))
                conn.execute(
                    "INSERT OR IGNORE INTO asset_tags (asset_id, tag_id, source) VALUES "
                    "(?, (SELECT id FROM tags WHERE name = ?), 'manual')", (asset_id, name))
            conn.execute(
                "INSERT OR IGNORE INTO collection_assets (collection_id, asset_id, added_at) "
                "VALUES (?,?,?)", (collection_id, asset_id, created_at))
        ingest.reindex_fts(asset_id)

    print(f"Quiz scenario ready in '{COLLECTION}': {len(ASSETS)} assets.")
    print("harbor + include approved, campaign + exclude internal -> 14 matches.")
