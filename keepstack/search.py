"""Search and discovery.

Three complementary modes over one catalog:

  * keyword  - FTS5 full-text across title, description, tags, metadata
  * filter   - faceted structured filters (media type, tag, status, dates)
  * semantic - embedding cosine ranking ("natural language" / more-like-this)

Facet counts are returned alongside results so the UI can render a live,
drill-down sidebar.
"""
from __future__ import annotations

from typing import Iterable, Optional

from . import ai
from .db import get_conn

SORTS = {
    # Every sort ends in a.id so equal keys keep one fixed order across pages.
    "newest": "a.created_at DESC, a.id DESC",
    "oldest": "a.created_at ASC, a.id ASC",
    "name": "a.title ASC, a.id ASC",
    "largest": "a.size DESC, a.id DESC",
}


def _fts_query(q: str) -> str:
    """Turn user text into a safe FTS5 prefix query."""
    terms = [t for t in "".join(c if c.isalnum() or c.isspace() else " " for c in q).split() if t]
    return " ".join(f'"{t}"*' for t in terms)


def _norm_tags(values: Optional[Iterable[str]]) -> list[str]:
    """Lower-cased, de-duplicated tag names in input order; blanks dropped."""
    out: list[str] = []
    for value in values or ():
        name = (value or "").strip().lower()
        if name and name not in out:
            out.append(name)
    return out


def _build_query(
    *,
    q: str,
    media_type: Optional[str],
    include_tags: list[str],
    exclude_tags: list[str],
    collection_id: Optional[int],
    status: str,
    sort: str,
) -> tuple[str, str, list, str]:
    """Compose the WHERE/ORDER clause shared by the list and the CSV export.

    Returns ``(join_sql, where_sql, params, order_sql)``. Tag and collection
    conditions are EXISTS subqueries, so one asset can never be counted or
    paged twice.
    """
    where = ["a.status = ?"]
    params: list = [status]
    join = ""

    if q.strip():
        terms = _fts_query(q)
        if terms:
            join += " JOIN asset_fts f ON f.rowid = a.id"
            where.append("asset_fts MATCH ?")
            params.append(terms)
        else:
            where.append("0")  # keyword with nothing indexable matches nothing

    if media_type:
        where.append("a.media_type = ?")
        params.append(media_type)
    if collection_id is not None:
        where.append("EXISTS (SELECT 1 FROM collection_assets ca"
                     " WHERE ca.asset_id = a.id AND ca.collection_id = ?)")
        params.append(collection_id)
    for name in include_tags:
        where.append("EXISTS (SELECT 1 FROM asset_tags at JOIN tags t ON t.id = at.tag_id"
                     " WHERE at.asset_id = a.id AND t.name = ?)")
        params.append(name)
    if exclude_tags:
        marks = ", ".join("?" * len(exclude_tags))
        where.append("NOT EXISTS (SELECT 1 FROM asset_tags at JOIN tags t ON t.id = at.tag_id"
                     f" WHERE at.asset_id = a.id AND t.name IN ({marks}))")
        params.extend(exclude_tags)
    if set(include_tags) & set(exclude_tags):
        where.append("0")  # a tag that is both required and excluded cannot match

    return join, " AND ".join(where), params, SORTS.get(sort, SORTS["newest"])


def search(
    *,
    q: str = "",
    media_type: Optional[str] = None,
    include_tags: Optional[Iterable[str]] = None,
    exclude_tags: Optional[Iterable[str]] = None,
    collection_id: Optional[int] = None,
    status: str = "active",
    sort: str = "newest",
    mode: str = "keyword",
    limit: int = 60,
    offset: int = 0,
) -> dict:
    conn = get_conn()

    # Semantic mode ranks the candidate pool by embedding similarity.
    if mode == "semantic" and q.strip():
        return _semantic_search(q, media_type, status, limit, offset)

    include_tags = _norm_tags(include_tags)
    exclude_tags = _norm_tags(exclude_tags)
    join, where_sql, params, order = _build_query(
        q=q, media_type=media_type, include_tags=include_tags, exclude_tags=exclude_tags,
        collection_id=collection_id, status=status, sort=sort,
    )

    total = conn.execute(
        f"SELECT COUNT(*) AS c FROM assets a{join} WHERE {where_sql}", params
    ).fetchone()["c"]

    rows = conn.execute(
        f"""SELECT a.* FROM assets a{join} WHERE {where_sql}
            ORDER BY {order} LIMIT ? OFFSET ?""",
        [*params, limit, offset],
    ).fetchall()

    return {
        "total": total,
        "items": [_card(dict(r)) for r in rows],
        "facets": _facets(status),
        "mode": mode,
    }


def export_rows(
    *,
    q: str = "",
    media_type: Optional[str] = None,
    include_tags: Optional[Iterable[str]] = None,
    exclude_tags: Optional[Iterable[str]] = None,
    collection_id: Optional[int] = None,
    status: str = "active",
    sort: str = "newest",
) -> list[dict]:
    """Every matching asset, unpaged, with its tags joined for CSV export."""
    conn = get_conn()
    include_tags = _norm_tags(include_tags)
    exclude_tags = _norm_tags(exclude_tags)
    join, where_sql, params, order = _build_query(
        q=q, media_type=media_type, include_tags=include_tags, exclude_tags=exclude_tags,
        collection_id=collection_id, status=status, sort=sort,
    )
    rows = conn.execute(
        f"""SELECT a.uuid, a.title, a.description, a.filename, a.media_type, a.created_at,
                   (SELECT GROUP_CONCAT(name, '; ') FROM (
                        SELECT t.name AS name FROM asset_tags at JOIN tags t ON t.id = at.tag_id
                        WHERE at.asset_id = a.id ORDER BY t.name)) AS tags
            FROM assets a{join} WHERE {where_sql} ORDER BY {order}""",
        params,
    ).fetchall()
    return [{**dict(row), "tags": row["tags"] or ""} for row in rows]


def _semantic_search(q, media_type, status, limit, offset) -> dict:
    conn = get_conn()
    qvec = ai.embed(q)
    where = ["status = ?", "embedding IS NOT NULL"]
    params: list = [status]
    if media_type:
        where.append("media_type = ?")
        params.append(media_type)
    rows = conn.execute(
        f"SELECT * FROM assets WHERE {' AND '.join(where)}", params
    ).fetchall()
    scored = []
    for r in rows:
        score = ai.cosine(qvec, ai.unpack_embedding(r["embedding"]))
        scored.append((score, r))
    scored.sort(key=lambda x: x[0], reverse=True)
    page = scored[offset:offset + limit]
    items = []
    for score, r in page:
        card = _card(dict(r))
        card["score"] = round(score, 4)
        items.append(card)
    return {"total": len(scored), "items": items, "facets": _facets(status), "mode": "semantic"}


def more_like(asset_id: int, limit: int = 12) -> list[dict]:
    conn = get_conn()
    base = conn.execute("SELECT embedding FROM assets WHERE id = ?", (asset_id,)).fetchone()
    if not base or not base["embedding"]:
        return []
    bvec = ai.unpack_embedding(base["embedding"])
    rows = conn.execute(
        "SELECT * FROM assets WHERE id != ? AND status = 'active' AND embedding IS NOT NULL",
        (asset_id,),
    ).fetchall()
    scored = [(ai.cosine(bvec, ai.unpack_embedding(r["embedding"])), r) for r in rows]
    scored.sort(key=lambda x: x[0], reverse=True)
    out = []
    for score, r in scored[:limit]:
        card = _card(dict(r))
        card["score"] = round(score, 4)
        out.append(card)
    return out


def _facets(status: str) -> dict:
    conn = get_conn()
    media = conn.execute(
        "SELECT media_type, COUNT(*) c FROM assets WHERE status = ? GROUP BY media_type ORDER BY c DESC",
        (status,),
    ).fetchall()
    tags = conn.execute(
        """SELECT t.name, COUNT(*) c FROM tags t
           JOIN asset_tags at ON at.tag_id = t.id
           JOIN assets a ON a.id = at.asset_id AND a.status = ?
           GROUP BY t.name ORDER BY c DESC LIMIT 25""",
        (status,),
    ).fetchall()
    return {
        "media_types": [{"value": r["media_type"], "count": r["c"]} for r in media],
        "tags": [{"value": r["name"], "count": r["c"]} for r in tags],
    }


def _card(a: dict) -> dict:
    """Compact asset representation for grid/list views."""
    return {
        "id": a["id"],
        "uuid": a["uuid"],
        "title": a["title"],
        "filename": a["filename"],
        "media_type": a["media_type"],
        "mime_type": a["mime_type"],
        "ext": a["ext"],
        "size": a["size"],
        "width": a["width"],
        "height": a["height"],
        "alt_text": a["alt_text"],
        "status": a["status"],
        "created_at": a["created_at"],
    }
