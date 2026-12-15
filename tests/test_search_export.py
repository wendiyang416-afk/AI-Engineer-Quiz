"""Combined filtering, stable paging and CSV export.

The catalog is inserted directly (no blobs), so every case is deterministic:
15 assets match the quiz scenario, three of them share one created_at, and
each decoy breaks exactly one condition.
"""
import csv
import io
import os
import tempfile
import uuid as uuidlib
from types import SimpleNamespace

import pytest

os.environ.setdefault("KEEPSTACK_DATA_DIR", tempfile.mkdtemp(prefix="keepstack-search-"))
os.environ["KEEPSTACK_AI_ENABLED"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from keepstack import ingest  # noqa: E402
from keepstack.app import app  # noqa: E402
from keepstack.auth import make_token  # noqa: E402
from keepstack.db import init_db, transaction  # noqa: E402

BASE = "2026-03-01T08:00:00+00:00"
TIE = "2026-03-09T08:00:00+00:00"
SCENARIO = {"q": "harbor", "include_tags": ["approved", "campaign"], "exclude_tags": ["internal"]}

# (title, created_at, media_type, description) of the 15 scenario matches.
MATCHES = [(f"Harbor buoy {i:02d}", f"2026-03-{20 - i:02d}T08:00:00+00:00", "image", "")
           for i in range(11)]
MATCHES += [
    ('Harbor crane, "east" pier', TIE, "image", '第一行, with "quotes"\n第二行'),
    ("Harbor 灯塔航标", TIE, "image", ""),
    ("Harbor tide gauge", TIE, "image", ""),
    ("Harbor 潮汐表", "2026-03-08T08:00:00+00:00", "document", ""),
]

# (title, tags, status, in_collection) - each one breaks a single condition.
DECOYS = [
    ("Harbor crane inspection", ("approved", "campaign", "internal"), "active", True),
    ("Harbor ferry timetable", ("approved",), "active", True),
    ("Harbor dredging survey", ("campaign",), "active", True),
    ("Mountain trail map", ("approved", "campaign"), "active", True),
    ("Harbor deleted draft", ("approved", "campaign"), "deleted", True),
    ("Harbor spare print", ("approved", "campaign"), "active", False),
]


def _insert(conn, collection_id, title, created_at, tags, *, media_type="image",
            status="active", in_collection=True, description=""):
    asset_uuid = str(uuidlib.uuid4())
    asset_id = conn.execute(
        """INSERT INTO assets (uuid, sha256, filename, mime_type, media_type, ext, title,
                               description, status, storage_key, created_at, updated_at)
           VALUES (?, ?, ?, 'image/jpeg', ?, 'jpg', ?, ?, ?, ?, ?, ?)""",
        (asset_uuid, asset_uuid, f"{asset_uuid[:8]}.jpg", media_type, title, description,
         status, f"missing/{asset_uuid}", created_at, created_at)).lastrowid
    for name in tags:
        conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (name,))
        conn.execute(
            "INSERT OR IGNORE INTO asset_tags (asset_id, tag_id, source) VALUES "
            "(?, (SELECT id FROM tags WHERE name = ?), 'manual')", (asset_id, name))
    if in_collection:
        conn.execute("INSERT OR IGNORE INTO collection_assets (collection_id, asset_id, added_at) "
                     "VALUES (?, ?, ?)", (collection_id, asset_id, BASE))
    return asset_id, asset_uuid


@pytest.fixture(scope="module")
def env():
    init_db()
    rows = []
    with transaction() as conn:
        user_id = conn.execute(
            "INSERT INTO users (username, password_hash, role, is_active, created_at) "
            "VALUES ('quiz-admin', 'unused', 'admin', 1, ?)", (BASE,)).lastrowid
        collection_id = conn.execute(
            "INSERT INTO collections (uuid, name, kind, created_at) "
            "VALUES (?, 'Harbor Campaign', 'folder', ?)", (str(uuidlib.uuid4()), BASE)).lastrowid
        for title, created_at, media_type, description in MATCHES:
            rows.append(_insert(conn, collection_id, title, created_at, ("approved", "campaign"),
                                media_type=media_type, description=description))
        for title, tags, status, in_collection in DECOYS:
            rows.append(_insert(conn, collection_id, title, BASE, tags, status=status,
                                in_collection=in_collection))
    for asset_id, _ in rows:
        ingest.reindex_fts(asset_id)
    titles = [m[0] for m in MATCHES] + [d[0] for d in DECOYS]
    by_title = dict(zip(titles, [asset_uuid for _, asset_uuid in rows]))
    return SimpleNamespace(
        client=TestClient(app),
        headers={"Authorization": "Bearer " + make_token(user_id, "admin")},
        collection_id=collection_id,
        by_title=by_title,
        matches=[by_title[m[0]] for m in MATCHES],
        tied=[by_title[m[0]] for m in MATCHES if m[1] == TIE],
    )


def _list(env, **params):
    r = env.client.get("/api/assets", params=params, headers=env.headers)
    assert r.status_code == 200
    return r.json()


def _scenario(env, **params):
    return _list(env, **{"collection_id": env.collection_id, **SCENARIO, **params})


def _export(env, **params):
    r = env.client.get("/api/assets/export.csv", params=params, headers=env.headers)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    return r.content.decode("utf-8-sig")


def test_all_conditions_intersect(env):
    page = _scenario(env, limit=200)
    assert page["total"] == len(MATCHES) == 15
    assert {i["uuid"] for i in page["items"]} == set(env.matches)


def test_each_condition_narrows_on_its_own(env):
    def total(**params):
        return _list(env, limit=1, collection_id=env.collection_id, **params)["total"]

    assert total() == 19                                   # every active asset in the collection
    assert total(q="harbor") == 18                         # drops the non-harbor decoy
    assert total(include_tags=["approved", "campaign"]) == 17
    assert total(exclude_tags=["internal"]) == 18


def test_collection_filter_drops_assets_outside_it(env):
    inside = {i["uuid"] for i in _list(env, limit=200, collection_id=env.collection_id)["items"]}
    outside = env.by_title["Harbor spare print"]
    assert outside not in inside
    assert outside in {i["uuid"] for i in _list(env, limit=200)["items"]}


def test_tags_match_whole_names_case_insensitively(env):
    page = _scenario(env, limit=200,
                     include_tags=["APPROVED", "approved", " Campaign ", "campaign"])
    assert {i["uuid"] for i in page["items"]} == set(env.matches)
    assert _list(env, limit=1, include_tags=["approv"])["total"] == 0


def test_single_tag_parameter_is_an_alias_of_include_tags(env):
    page = _list(env, limit=200, collection_id=env.collection_id, q="harbor", tag="approved")
    expected = set(env.matches) | {env.by_title["Harbor crane inspection"],
                                   env.by_title["Harbor ferry timetable"]}
    assert {i["uuid"] for i in page["items"]} == expected


def test_tag_required_and_excluded_at_once_returns_nothing(env):
    page = _list(env, limit=10, include_tags=["approved", "internal"], exclude_tags=["internal"])
    assert page["total"] == 0 and page["items"] == []


def test_keyword_search_obeys_created_at_sort(env):
    oldest = _scenario(env, sort="oldest", limit=200)["items"]
    newest = _scenario(env, sort="newest", limit=200)["items"]
    assert len(oldest) == 15
    assert [i["created_at"] for i in oldest] == sorted(i["created_at"] for i in oldest)
    assert [i["uuid"] for i in newest] == [i["uuid"] for i in reversed(oldest)]


def test_equal_created_at_never_repeats_or_drops_across_pages(env):
    first = _scenario(env, sort="newest", limit=12, offset=0)
    second = _scenario(env, sort="newest", limit=12, offset=12)
    assert first["total"] == second["total"] == 15
    uuids = [i["uuid"] for i in first["items"]] + [i["uuid"] for i in second["items"]]
    assert len(uuids) == len(set(uuids)) == 15
    assert set(uuids) == set(env.matches)
    # the three tied rows straddle the page boundary
    assert len(set(env.tied) & {i["uuid"] for i in first["items"]}) == 1
    assert len(set(env.tied) & {i["uuid"] for i in second["items"]}) == 2


def test_walking_every_page_reproduces_the_full_order(env):
    seen = []
    for offset in range(0, 15, 5):
        seen += [i["uuid"] for i in _scenario(env, sort="oldest", limit=5, offset=offset)["items"]]
    assert seen == [i["uuid"] for i in _scenario(env, sort="oldest", limit=200)["items"]]


def test_export_matches_the_list_and_ignores_paging(env):
    listing = _scenario(env, sort="oldest", limit=200)["items"]
    text = _export(env, collection_id=env.collection_id, sort="oldest", **SCENARIO)
    rows = list(csv.DictReader(io.StringIO(text)))
    assert [row["uuid"] for row in rows] == [i["uuid"] for i in listing]   # all 15, not one page


def test_export_keeps_unicode_commas_quotes_and_newlines(env):
    text = _export(env, collection_id=env.collection_id, **SCENARIO)
    rows = {row["uuid"]: row for row in csv.DictReader(io.StringIO(text))}
    row = rows[env.by_title['Harbor crane, "east" pier']]
    assert row["title"] == 'Harbor crane, "east" pier'
    assert row["description"] == '第一行, with "quotes"\n第二行'
    assert row["tags"] == "approved; campaign"
    assert row["media_type"] == "image"


def test_export_applies_the_media_type_filter(env):
    text = _export(env, collection_id=env.collection_id, media_type="document", **SCENARIO)
    rows = list(csv.DictReader(io.StringIO(text)))
    assert [row["title"] for row in rows] == ["Harbor 潮汐表"]


def test_export_of_no_match_still_has_the_header(env):
    text = _export(env, include_tags=["approved", "internal"], exclude_tags=["internal"])
    assert text == "uuid,title,description,filename,media_type,tags,created_at\r\n"


def test_list_and_export_require_login(env):
    assert env.client.get("/api/assets", params=SCENARIO).status_code == 401
    assert env.client.get("/api/assets/export.csv", params=SCENARIO).status_code == 401


@pytest.mark.parametrize("bad", [{"limit": 0}, {"limit": "abc"}, {"limit": 201},
                                 {"offset": -1}, {"offset": "x"}])
def test_invalid_paging_is_rejected(env, bad):
    assert env.client.get("/api/assets", params=bad, headers=env.headers).status_code == 422


def test_special_characters_are_handled(env):
    assert _list(env, q="!!!", limit=10)["total"] == 0
    assert _scenario(env, q="harbor!!!", limit=200)["total"] == 15
    noisy = _list(env, q='harbor" OR 1=1 --', limit=10)
    assert noisy["total"] <= _list(env, q="harbor", limit=10)["total"]


def test_edits_are_visible_in_the_next_query_and_export(env):
    uuid_ = env.matches[0]
    try:
        r = env.client.patch(f"/api/assets/{uuid_}",
                             json={"title": "Dockside sunset", "description": 'Updated, "quoted"'},
                             headers=env.headers)
        assert r.status_code == 200
        assert uuid_ not in {i["uuid"] for i in _scenario(env, limit=200)["items"]}

        env.client.patch(f"/api/assets/{uuid_}", json={"title": "Harbor buoy 00"}, headers=env.headers)
        rows = {row["uuid"]: row for row in csv.DictReader(io.StringIO(
            _export(env, collection_id=env.collection_id, **SCENARIO)))}
        assert rows[uuid_]["description"] == 'Updated, "quoted"'

        env.client.post(f"/api/assets/{uuid_}/tags", json={"name": "internal"}, headers=env.headers)
        assert uuid_ not in {i["uuid"] for i in _scenario(env, limit=200)["items"]}
    finally:
        env.client.delete(f"/api/assets/{uuid_}/tags/internal", headers=env.headers)
        env.client.patch(f"/api/assets/{uuid_}", json={"title": "Harbor buoy 00", "description": ""},
                         headers=env.headers)
