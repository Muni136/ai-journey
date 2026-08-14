import sqlite3
import json
import os
from datetime import datetime, timezone
from flask import Flask, request, jsonify, render_template
import boto3
from boto3.dynamodb.conditions import Attr

app = Flask(__name__)

DB_PATH    = os.path.expanduser("~/.ai-memory-vault/global_brain.db")
CHROMA_PATH = os.path.expanduser("~/.ai-memory-vault/chroma")
DDB_TABLE  = os.environ.get("AI_MEMORY_DDB_TABLE", "your-team-ai-memory-table")
DDB_REGION = os.environ.get("AI_MEMORY_REGION", "us-east-1")


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def format_row(row):
    d = dict(row)
    if d.get("updated_at"):
        try:
            dt = datetime.fromtimestamp(d["updated_at"], tz=timezone.utc)
            d["updated_at_str"] = dt.strftime("%b %d, %Y %H:%M UTC")
        except Exception:
            d["updated_at_str"] = str(d["updated_at"])
    # Defaults for new quality fields
    d.setdefault("confidence", "suspected")
    d.setdefault("corroboration_count", 1)
    d.setdefault("times_surfaced", 0)
    d.setdefault("times_cited", 0)
    d.setdefault("needs_review", 0)
    return d


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/comparison")
def comparison():
    return render_template("comparison.html")


@app.route("/vault")
def vault():
    return render_template("presentation.html")


def fts_search(query, scope):
    """Step 1: exact keyword match via FTS index."""
    conn = get_db()
    sql = """
        SELECT m.id, m.scope, m.type, m.tags, m.content, m.updated_at,
               m.confidence, m.corroboration_count, m.times_surfaced, m.needs_review
        FROM memories_fts f
        JOIN memories m ON m.id = f.rowid
        WHERE f.memories_fts MATCH ?
          AND (m.stale_after IS NULL OR m.stale_after > unixepoch())
    """
    params = [query]
    if scope:
        sql += " AND m.scope = ?"
        params.append(scope)
    sql += " ORDER BY m.updated_at DESC LIMIT 10"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [format_row(r) for r in rows]


def rag_search(query, scope):
    """Step 2: semantic similarity via ChromaDB with weighted scoring. Returns (results, error)."""
    try:
        import chromadb, time
        client = chromadb.PersistentClient(path=CHROMA_PATH)
        collection = client.get_collection("ai_memory")
        where = {"scope": scope} if scope else None
        rag_results = collection.query(
            query_texts=[query],
            n_results=min(8 * 3, 24),  # fetch extra for re-ranking
            where=where,
            include=["documents", "metadatas", "distances"],
        )
        docs  = rag_results.get("documents", [[]])[0]
        metas = rag_results.get("metadatas", [[]])[0]
        dists = rag_results.get("distances",  [[]])[0]

        CONF_WEIGHTS = {"confirmed": 1.0, "suspected": 0.7, "hypothesis": 0.4}
        now_ts = int(time.time())

        scored = []
        for doc, meta, dist in zip(docs, metas, dists):
            ts = int(meta.get("updated_at", 0))
            base_sim = max(0.0, 1.0 - dist)
            conf = meta.get("confidence", "suspected")
            corrob = int(meta.get("corroboration_count", 1))
            days_old = max(0, (now_ts - ts) / 86400)
            recency_w = 1.0 / (1.0 + days_old * 0.02)
            conf_w = CONF_WEIGHTS.get(conf, 0.7)
            corrob_bonus = 1.2 if corrob >= 2 else 1.0
            weighted = base_sim * conf_w * recency_w * corrob_bonus

            ts_str = ""
            if ts:
                try:
                    from datetime import datetime, timezone
                    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
                    ts_str = dt.strftime("%b %d, %Y %H:%M UTC")
                except Exception:
                    pass
            scored.append((weighted, {
                "id":                  meta.get("db_id", ""),
                "scope":               meta.get("scope", ""),
                "type":                meta.get("type", ""),
                "tags":                meta.get("tags", ""),
                "content":             doc,
                "updated_at":          ts,
                "updated_at_str":      ts_str,
                "similarity":          round(base_sim * 100, 1),
                "weighted_score":      round(weighted * 100, 1),
                "confidence":          conf,
                "corroboration_count": corrob,
            }))

        scored.sort(key=lambda x: x[0], reverse=True)
        results = [r for _, r in scored[:8]]
        return results, None
    except Exception as e:
        return [], str(e)


@app.route("/search", methods=["POST"])
def search():
    body  = request.get_json(force=True)
    query = (body.get("query") or "").strip()
    scope = (body.get("scope") or "").strip()
    mode  = (body.get("mode") or "smart").strip()

    results   = []
    error     = None
    mode_used = mode
    fts_tried = False
    rag_tried = False

    try:
        # ── Recent: no query needed ──────────────────────────────────────
        if mode == "recent" or not query:
            mode_used = "recent"
            conn = get_db()
            sql = """
                SELECT id, scope, type, tags, content, updated_at,
                       confidence, corroboration_count, times_surfaced, needs_review
                FROM memories
                WHERE (stale_after IS NULL OR stale_after > unixepoch())
            """
            params = []
            if scope:
                sql += " AND scope = ?"
                params.append(scope)
            sql += " ORDER BY updated_at DESC LIMIT 20"
            rows = conn.execute(sql, params).fetchall()
            conn.close()
            results = [format_row(r) for r in rows]

        # ── Smart (default): FTS first → RAG fallback ───────────────────
        elif mode == "smart":
            fts_tried = True
            results = fts_search(query, scope)
            if results:
                mode_used = "fts"
            else:
                rag_tried = True
                results, rag_err = rag_search(query, scope)
                if rag_err:
                    error = f"FTS: 0 results. RAG unavailable: {rag_err}"
                    mode_used = "fts (RAG unavailable)"
                else:
                    mode_used = "rag"

        # ── FTS only ─────────────────────────────────────────────────────
        elif mode == "fts":
            fts_tried = True
            results = fts_search(query, scope)
            mode_used = "fts"

        # ── RAG only ─────────────────────────────────────────────────────
        elif mode == "rag":
            rag_tried = True
            results, rag_err = rag_search(query, scope)
            mode_used = "rag"
            if rag_err:
                error = rag_err

    except Exception as e:
        error = str(e)

    return jsonify({
        "results":   results,
        "count":     len(results),
        "mode":      mode_used,
        "fts_tried": fts_tried,
        "rag_tried": rag_tried,
        "error":     error,
    })


@app.route("/summarize", methods=["POST"])
def summarize():
    body    = request.get_json(force=True)
    content = (body.get("content") or "").strip()
    tags    = (body.get("tags")    or "").strip()
    type_   = (body.get("type")    or "").strip()
    scope   = (body.get("scope")   or "").strip()

    if not content:
        return jsonify({"bullets": []})

    import re

    bullets = []

    # ── Ticket references (generic pattern: PROJ-123) ────────────────────
    tickets = list(dict.fromkeys(re.findall(r'[A-Z][A-Z0-9]+-\d+', content + " " + tags)))
    if tickets:
        bullets.append(("🎫 Ticket", ", ".join(tickets[:3])))

    # ── Type label ───────────────────────────────────────────────────────
    type_labels = {
        "architecture":   "Architecture decision",
        "behavior":       "Confirmed behavior / business rule",
        "known-bug":      "Known bug",
        "config":         "Configuration",
        "component":      "Component detail",
        "reference":      "Reference",
        "pending-change": "Pending change",
        "ephemeral":      "Sprint-specific (TTL)",
    }
    label = type_labels.get(type_, type_)
    if scope and label:
        bullets.append(("📦 Where", f"{scope}  ·  {label}"))

    # ── First 2 meaningful sentences ─────────────────────────────────────
    clean = re.sub(r'^[A-Z][A-Z0-9]+-\d+\s*[:\-–]?\s*', '', content).strip()
    sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+', clean) if len(s.strip()) > 25]
    if sentences:
        bullets.append(("📝 What it covers", sentences[0][:220]))
    if len(sentences) > 1:
        bullets.append(("", sentences[1][:220]))

    # ── Status ───────────────────────────────────────────────────────────
    if re.search(r'\bconfirmed\b|\bvalidated\b|\bverified\b', content, re.IGNORECASE):
        bullets.append(("✔ Status", "Confirmed"))
    elif re.search(r'\bpending\b|\bTBD\b|\bto investigate\b', content, re.IGNORECASE):
        bullets.append(("⏳ Status", "Pending confirmation"))
    elif re.search(r'\bfixed\b|\bresolved\b', content, re.IGNORECASE):
        bullets.append(("✔ Status", "Fixed"))

    # ── Key technical terms ───────────────────────────────────────────────
    tech_hits = []
    checks = [
        (r'\b(DynamoDB|S3|RDS|Postgres|Redis|Kafka)\b',   "Data store"),
        (r'\b(lambda|Lambda|function)\b',                  "Lambda"),
        (r'\b(Step Function|state machine|workflow)\b',    "Workflow"),
        (r'\b(MR!?\d+|PR#?\d+|bugfix/\S+|branch)\b',     "Branch/MR"),
        (r'\b(deploy|deployed|deployment)\b',              "Deployment"),
    ]
    for pat, category in checks:
        m = re.search(pat, content)
        if m:
            tech_hits.append(f"{category}: {m.group(0)}")
    if tech_hits:
        bullets.append(("🔧 Involves", "  ·  ".join(tech_hits[:4])))

    return jsonify({"bullets": bullets})


@app.route("/conflict", methods=["POST"])
def conflict():
    """Check if a new memory conflicts with existing ones before saving."""
    body   = request.get_json(force=True)
    text   = (body.get("content") or "").strip()
    scope  = (body.get("scope")   or "").strip()
    if not text:
        return jsonify({"conflicts": [], "safe": True})
    try:
        import chromadb
        client = chromadb.PersistentClient(path=CHROMA_PATH)
        collection = client.get_collection("ai_memory")
        where = {"scope": scope} if scope else None
        results = collection.query(
            query_texts=[text],
            n_results=5,
            where=where,
            include=["documents", "metadatas", "distances"],
        )
        conflicts = []
        for id_, doc, meta, dist in zip(
            results["ids"][0], results["documents"][0],
            results["metadatas"][0], results["distances"][0]
        ):
            if dist <= 0.25:  # similarity threshold
                conflicts.append({
                    "id":         id_,
                    "scope":      meta.get("scope"),
                    "confidence": meta.get("confidence", "suspected"),
                    "distance":   round(dist, 3),
                    "similarity": round((1 - dist) * 100, 1),
                    "content":    doc[:300],
                })
        return jsonify({"conflicts": conflicts, "safe": len(conflicts) == 0})
    except Exception as e:
        return jsonify({"conflicts": [], "safe": True, "error": str(e)})


@app.route("/corroborate", methods=["POST"])
def corroborate():
    """Increment corroboration_count for a row — called when a 2nd developer confirms the same fact."""
    body = request.get_json(force=True)
    row_id = body.get("id")
    if not row_id:
        return jsonify({"error": "id required"}), 400
    conn = get_db()
    conn.execute(
        "UPDATE memories SET corroboration_count = corroboration_count + 1, confidence = CASE WHEN confidence = 'suspected' THEN 'confirmed' ELSE confidence END WHERE id = ?",
        (row_id,)
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/cite", methods=["POST"])
def cite():
    """Increment times_cited when a row was used in a fix/decision."""
    body = request.get_json(force=True)
    row_id = body.get("id")
    if not row_id:
        return jsonify({"error": "id required"}), 400
    conn = get_db()
    conn.execute("UPDATE memories SET times_cited = times_cited + 1 WHERE id = ?", (row_id,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/flag-review", methods=["POST"])
def flag_review():
    """Flag a row as needing human review (contradiction suspected)."""
    body = request.get_json(force=True)
    row_id = body.get("id")
    if not row_id:
        return jsonify({"error": "id required"}), 400
    conn = get_db()
    conn.execute("UPDATE memories SET needs_review = 1 WHERE id = ?", (row_id,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})



    try:
        conn = get_db()
        rows = conn.execute("""
            SELECT scope, COUNT(*) as count
            FROM memories
            WHERE stale_after IS NULL OR stale_after > unixepoch()
            GROUP BY scope
            ORDER BY count DESC
        """).fetchall()
        total = conn.execute("""
            SELECT COUNT(*) as total FROM memories
            WHERE stale_after IS NULL OR stale_after > unixepoch()
        """).fetchone()
        conn.close()
        return jsonify({
            "by_scope": [dict(r) for r in rows],
            "total": total["total"] if total else 0,
        })
    except Exception as e:
        return jsonify({"error": str(e), "by_scope": [], "total": 0})


def ddb_format(item):
    ts = item.get("updated_at", 0)
    ts_str = ""
    try:
        dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        ts_str = dt.strftime("%b %d, %Y %H:%M UTC")
    except Exception:
        pass
    return {
        "id":             item.get("id", ""),
        "scope":          item.get("scope", ""),
        "type":           item.get("type", ""),
        "tags":           item.get("tags", ""),
        "content":        item.get("content", ""),
        "updated_at":     ts,
        "updated_at_str": ts_str,
        "developer":      item.get("developer", ""),
    }


@app.route("/search/shared", methods=["POST"])
def search_shared():
    body  = request.get_json(force=True)
    query = (body.get("query") or "").strip()
    scope = (body.get("scope") or "").strip()
    results = []
    error   = None

    try:
        ddb = boto3.resource("dynamodb", region_name=DDB_REGION).Table(DDB_TABLE)
        now = int(datetime.now(tz=timezone.utc).timestamp())

        stale_filter = Attr("stale_after").not_exists() | Attr("stale_after").gt(now)

        if query:
            q_lower = query.lower()
            q_norm  = q_lower.replace("-", "").replace(" ", "")
            kw_filter = (
                Attr("content_lower").contains(q_lower) |
                Attr("tags_lower").contains(q_lower)    |
                Attr("content_norm").contains(q_norm)   |
                Attr("tags_norm").contains(q_norm)      |
                Attr("content").contains(query)         |
                Attr("tags").contains(query)
            )
            fe = kw_filter & stale_filter
        else:
            fe = stale_filter

        if scope:
            fe = fe & Attr("scope").eq(scope)

        items = []
        resp = ddb.scan(FilterExpression=fe)
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = ddb.scan(
                FilterExpression=fe,
                ExclusiveStartKey=resp["LastEvaluatedKey"]
            )
            items.extend(resp.get("Items", []))

        items.sort(key=lambda x: int(x.get("updated_at", 0)), reverse=True)
        results = [ddb_format(i) for i in items[:20]]

    except Exception as e:
        error = f"DDB error: {str(e)}"

    return jsonify({
        "results": results,
        "count":   len(results),
        "mode":    "shared (DDB)",
        "error":   error,
    })


@app.route("/stats/shared")
def stats_shared():
    try:
        client = boto3.client("dynamodb", region_name=DDB_REGION)
        desc   = client.describe_table(TableName=DDB_TABLE)
        count  = desc["Table"]["ItemCount"]
        ddb    = boto3.resource("dynamodb", region_name=DDB_REGION).Table(DDB_TABLE)
        resp = ddb.scan(ProjectionExpression="#sc, developer",
                        ExpressionAttributeNames={"#sc": "scope"})
        items = resp.get("Items", [])
        while "LastEvaluatedKey" in resp:
            resp = ddb.scan(
                ProjectionExpression="#sc, developer",
                ExpressionAttributeNames={"#sc": "scope"},
                ExclusiveStartKey=resp["LastEvaluatedKey"]
            )
            items.extend(resp.get("Items", []))
        by_dev = {}
        for item in items:
            dev = item.get("developer", "unknown")
            by_dev[dev] = by_dev.get(dev, 0) + 1
        by_dev_list = sorted(
            [{"developer": k, "count": v} for k, v in by_dev.items()],
            key=lambda x: x["count"], reverse=True
        )
        return jsonify({"total": len(items), "by_developer": by_dev_list})
    except Exception as e:
        return jsonify({"error": str(e), "total": 0, "by_developer": []})


@app.route("/api/savings")
def api_savings():
    import sqlite3 as _sq
    tracker_db = os.path.expanduser("~/.ai-memory-vault/savings_tracker.db")
    try:
        conn = _sq.connect(tracker_db)
        conn.row_factory = _sq.Row
        rows = conn.execute(
            "SELECT task_type, description, memory_hits, minutes_saved, tokens_saved, source "
            "FROM task_savings ORDER BY id DESC"
        ).fetchall()
        conn.close()
    except Exception:
        rows = []

    total_tasks   = len(rows)
    total_minutes = sum(r["minutes_saved"] or 0 for r in rows)
    total_tokens  = sum(r["tokens_saved"]  or 0 for r in rows)
    avg_hits      = (sum(r["memory_hits"] or 0 for r in rows) / total_tasks) if total_tasks else 0

    by_type = {}
    for r in rows:
        t = r["task_type"] or "general"
        if t not in by_type:
            by_type[t] = {"count": 0, "minutes": 0}
        by_type[t]["count"]   += 1
        by_type[t]["minutes"] += r["minutes_saved"] or 0

    by_source = {}
    for r in rows:
        s = r["source"] or "unknown"
        by_source[s] = by_source.get(s, 0) + 1

    recent = [dict(r) for r in rows[:8]]

    return jsonify({
        "total_tasks":   total_tasks,
        "total_minutes": total_minutes,
        "total_tokens":  total_tokens,
        "avg_hits":      avg_hits,
        "by_type":       by_type,
        "by_source":     by_source,
        "recent":        recent,
    })



    print("=" * 55)
    print("  AI Memory Vault — Demo Server")
    print("  Open: http://localhost:5001")
    print("=" * 55)
    app.run(debug=False, port=5001)
