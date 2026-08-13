#!/usr/bin/env python3
"""
savings-tracker.py — Track and report estimated time + token savings
from the agentic memory layer.

Usage:
  python3 savings-tracker.py log              # log a completed task
  python3 savings-tracker.py report           # print savings summary (team DDB aggregate)
  python3 savings-tracker.py report --json    # output JSON report file
  python3 savings-tracker.py report --local   # local SQLite only (offline)

How savings are estimated:
  Without memory: dev opens Jira, skims GitLab, asks Slack, re-reads docs.
  With memory:    Kiro queries DDB/local memory, context loads in seconds.

  Time saved     = task_type baseline - memory_load_time
  Tokens saved   = context_tokens_avoided (architecture not re-sent every session)
                 + investigation_tokens_avoided (Jira/GitLab not re-fetched)

Task type baselines (minutes — conservative estimates):
  investigation   : 30 min without / 3 min with  → 27 min saved
  bug-fix         : 20 min without / 2 min with  → 18 min saved
  onboarding      : 60 min without / 5 min with  → 55 min saved (one-time per dev)
  feature         : 15 min without / 2 min with  → 13 min saved
  architecture    : 45 min without / 3 min with  → 42 min saved
  general         : 10 min without / 1 min with  →  9 min saved

Token baselines (per task — what would have been re-sent without memory):
  investigation   : 4000 tokens (architecture + component context)
  bug-fix         : 3000 tokens
  onboarding      : 6000 tokens (full system architecture re-explained)
  feature         : 2000 tokens
  architecture    : 5000 tokens
  general         : 1000 tokens

Per-hit multiplier: each memory row cited adds 15% to token savings
(more hits = more context avoided = more tokens saved)
"""

import argparse
import json
import os
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

DB_PATH      = Path.home() / ".ai-memory-vault" / "global_brain.db"
TRACKER_DB   = Path.home() / ".ai-memory-vault" / "savings_tracker.db"
REPORT_DIR   = Path.home() / "Downloads"

# DDB config — same table as knowledge base, savings rows use type='savings'
DDB_TABLE  = os.environ.get("DDB_TABLE",  "your-team-ai-memory")
DDB_REGION = os.environ.get("AWS_REGION", "us-west-2")
DEVELOPER  = os.environ.get("USER", "unknown")

# ── Baseline estimates (unchanged) ───────────────────────────────────────────
TIME_BASELINES = {
    "investigation": {"without": 30,  "with": 3},
    "bug-fix":       {"without": 20,  "with": 2},
    "onboarding":    {"without": 60,  "with": 5},
    "feature":       {"without": 15,  "with": 2},
    "architecture":  {"without": 45,  "with": 3},
    "general":       {"without": 10,  "with": 1},
    "upgrade":       {"without": 300, "with": 30},  # multi-repo infra upgrade — 5hrs without, 30min with per session
}

TOKEN_BASELINES = {
    "investigation": 4000,
    "bug-fix":       3000,
    "onboarding":    6000,
    "feature":       2000,
    "architecture":  5000,
    "general":       1000,
    "upgrade":       8000,  # full doc + repo inventory + V2 lessons context avoided per session
}

PER_HIT_TOKEN_MULTIPLIER   = 0.15
SETUP_TIME_WITHOUT_HOURS   = 18
SETUP_TIME_WITH_DDB_HOURS  = 1


# ── DDB helper ────────────────────────────────────────────────────────────────
def get_ddb_table():
    import boto3
    return boto3.resource("dynamodb", region_name=DDB_REGION).Table(DDB_TABLE)


# ── Local SQLite helpers (unchanged — still the backup) ──────────────────────
def get_tracker_db():
    conn = sqlite3.connect(TRACKER_DB)
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE IF NOT EXISTS task_savings (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            logged_at   INTEGER NOT NULL,
            task_type   TEXT    NOT NULL,
            description TEXT,
            memory_hits INTEGER DEFAULT 0,
            source      TEXT,
            minutes_saved   REAL,
            tokens_saved    INTEGER,
            developer   TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS developer_onboarding (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            logged_at   INTEGER NOT NULL,
            developer   TEXT    NOT NULL,
            setup_type  TEXT    DEFAULT 'ddb-native',
            hours_saved REAL    DEFAULT 17
        )
    """)
    conn.commit()
    return conn


def get_memory_stats():
    """Pull times_cited and times_surfaced from global_brain.db — unchanged."""
    if not DB_PATH.exists():
        return {"total_cited": 0, "total_surfaced": 0, "cited_by_scope": {}}
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT scope, SUM(times_cited) as cited, SUM(times_surfaced) as surfaced
        FROM memories
        WHERE stale_after IS NULL OR stale_after > unixepoch()
        GROUP BY scope
    """).fetchall()
    conn.close()
    total_cited    = sum(r["cited"]    or 0 for r in rows)
    total_surfaced = sum(r["surfaced"] or 0 for r in rows)
    cited_by_scope = {r["scope"]: int(r["cited"] or 0) for r in rows}
    return {
        "total_cited":    total_cited,
        "total_surfaced": total_surfaced,
        "cited_by_scope": cited_by_scope,
    }


# ── LOG TASK ─────────────────────────────────────────────────────────────────
def log_task(task_type, description, memory_hits, source):
    if task_type not in TIME_BASELINES:
        print(f"[savings] Unknown task type: {task_type}")
        print(f"[savings] Valid types: {', '.join(TIME_BASELINES.keys())}")
        return

    baseline      = TIME_BASELINES[task_type]
    minutes_saved = baseline["without"] - baseline["with"]
    token_base    = TOKEN_BASELINES[task_type]
    tokens_saved  = int(token_base * (1 + memory_hits * PER_HIT_TOKEN_MULTIPLIER))
    now           = int(time.time())

    # 1. Write to local SQLite (backup — always works offline)
    conn = get_tracker_db()
    conn.execute("""
        INSERT INTO task_savings
            (logged_at, task_type, description, memory_hits, source, minutes_saved, tokens_saved, developer)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (now, task_type, description, memory_hits, source, minutes_saved, tokens_saved, DEVELOPER))
    conn.commit()
    conn.close()

    # 2. Write to shared DDB (team aggregate) — non-blocking, fails silently
    ddb_ok = False
    try:
        table = get_ddb_table()
        table.put_item(Item={
            "id":           str(uuid.uuid4()),
            "scope":        "savings",
            "type":         "savings",
            "tags":         task_type,
            "content":      json.dumps({
                "task_type":    task_type,
                "description":  description,
                "memory_hits":  memory_hits,
                "source":       source,
                "minutes_saved": minutes_saved,
                "tokens_saved": tokens_saved,
                "developer":    DEVELOPER,
            }),
            "updated_at":   now,
            "developer":    DEVELOPER,
            "private":      0,
        })
        ddb_ok = True
    except Exception as e:
        pass  # DDB unavailable — local backup already written, no data lost

    print(f"[savings] Task logged ✅  (local {'+ DDB' if ddb_ok else '— DDB unavailable, local only'})")
    print(f"[savings] type={task_type} | hits={memory_hits} | source={source}")
    print(f"[savings] Estimated saved: {minutes_saved} min | {tokens_saved:,} tokens")


# ── LOG ONBOARDING ────────────────────────────────────────────────────────────
def log_onboarding(developer, setup_type="ddb-native"):
    hours_saved = SETUP_TIME_WITHOUT_HOURS - SETUP_TIME_WITH_DDB_HOURS
    now         = int(time.time())

    # 1. Local SQLite
    conn = get_tracker_db()
    conn.execute("""
        INSERT INTO developer_onboarding (logged_at, developer, setup_type, hours_saved)
        VALUES (?, ?, ?, ?)
    """, (now, developer, setup_type, hours_saved))
    conn.commit()
    conn.close()

    # 2. Shared DDB
    ddb_ok = False
    try:
        table = get_ddb_table()
        table.put_item(Item={
            "id":        str(uuid.uuid4()),
            "scope":     "savings",
            "type":      "savings",
            "tags":      "onboarding",
            "content":   json.dumps({
                "task_type":   "onboarding",
                "developer":   developer,
                "setup_type":  setup_type,
                "hours_saved": hours_saved,
            }),
            "updated_at": now,
            "developer":  DEVELOPER,
            "private":    0,
        })
        ddb_ok = True
    except Exception:
        pass

    print(f"[savings] Onboarding logged for {developer} ✅  (local {'+ DDB' if ddb_ok else '— DDB unavailable'})")
    print(f"[savings] Setup type: {setup_type} | Hours saved: {hours_saved}h")


# ── LOG LATENCY ───────────────────────────────────────────────────────────────
def log_latency(query, scope, ddb_ms, chroma_ms, ddb_hits, chroma_hits):
    """Log a latency comparison between DDB native and ChromaDB backends."""
    now = int(time.time())
    faster = "ddb" if ddb_ms < chroma_ms else "chroma"
    delta_ms = abs(ddb_ms - chroma_ms)

    row = {
        "logged_at":   now,
        "query":       query[:100],
        "scope":       scope,
        "ddb_ms":      ddb_ms,
        "chroma_ms":   chroma_ms,
        "faster":      faster,
        "delta_ms":    delta_ms,
        "ddb_hits":    ddb_hits,
        "chroma_hits": chroma_hits,
        "developer":   DEVELOPER,
    }

    # Local SQLite
    conn = get_tracker_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS latency_log (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            logged_at    INTEGER NOT NULL,
            query        TEXT,
            scope        TEXT,
            ddb_ms       REAL,
            chroma_ms    REAL,
            faster       TEXT,
            delta_ms     REAL,
            ddb_hits     INTEGER,
            chroma_hits  INTEGER,
            developer    TEXT
        )
    """)
    conn.execute("""
        INSERT INTO latency_log
            (logged_at, query, scope, ddb_ms, chroma_ms, faster, delta_ms, ddb_hits, chroma_hits, developer)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (now, query, scope, ddb_ms, chroma_ms, faster, delta_ms, ddb_hits, chroma_hits, DEVELOPER))
    conn.commit()
    conn.close()

    # DDB
    try:
        table = get_ddb_table()
        table.put_item(Item={
            "id":        str(uuid.uuid4()),
            "scope":     "savings",
            "type":      "latency",
            "tags":      "bench,latency,ddb-vs-chroma",
            "content":   json.dumps(row),
            "updated_at": now,
            "developer": DEVELOPER,
            "private":   0,
        })
    except Exception:
        pass


def latency_report():
    """Show latency comparison stats from logged bench runs."""
    conn = get_tracker_db()
    try:
        rows = conn.execute("""
            SELECT faster, COUNT(*) as cnt,
                   AVG(ddb_ms) as avg_ddb, AVG(chroma_ms) as avg_chroma,
                   AVG(delta_ms) as avg_delta,
                   MIN(ddb_ms) as min_ddb, MIN(chroma_ms) as min_chroma
            FROM latency_log GROUP BY faster
        """).fetchall()
        total = conn.execute("SELECT COUNT(*) as n FROM latency_log").fetchone()["n"]
        avg = conn.execute("""
            SELECT AVG(ddb_ms) as ddb, AVG(chroma_ms) as chroma FROM latency_log
        """).fetchone()
    except Exception:
        print("[savings] No latency data yet — run: ddb_sync.py bench <query>")
        conn.close()
        return
    conn.close()

    print(f"\n{'═'*60}")
    print(f"  LATENCY COMPARISON: DDB native vs ChromaDB")
    print(f"  Total bench runs: {total}")
    print(f"{'═'*60}")
    if avg["ddb"] and avg["chroma"]:
        print(f"  Avg DDB latency:     {avg['ddb']:>8.1f}ms")
        print(f"  Avg ChromaDB latency:{avg['chroma']:>8.1f}ms")
        winner = "DDB native" if avg["ddb"] < avg["chroma"] else "ChromaDB"
        delta = abs(avg["ddb"] - avg["chroma"])
        print(f"  Overall faster:      {winner} by {delta:.0f}ms avg")
    for r in rows:
        print(f"  {r['faster']:<10} faster: {r['cnt']} run(s)  "
              f"avg_delta={r['avg_delta']:.0f}ms")
    print(f"{'═'*60}\n")
def _fetch_ddb_savings():
    """Scan DDB for type='savings' rows. Returns parsed list or None if unavailable."""
    try:
        import boto3
        from boto3.dynamodb.conditions import Attr
        table = get_ddb_table()
        resp  = table.scan(FilterExpression=Attr("type").eq("savings"))
        items = resp.get("Items", [])
        while "LastEvaluatedKey" in resp:
            resp  = table.scan(
                FilterExpression=Attr("type").eq("savings"),
                ExclusiveStartKey=resp["LastEvaluatedKey"]
            )
            items += resp.get("Items", [])
        return items
    except Exception:
        return None


def _aggregate_ddb_items(items):
    """Parse DDB savings rows into report-ready aggregates."""
    by_type   = {}
    total_min = 0.0
    total_tok = 0
    total_tasks = 0
    onboard_hrs = 0.0
    onboard_cnt = 0
    devs        = set()

    for item in items:
        try:
            data = json.loads(item.get("content", "{}"))
        except Exception:
            continue

        dev = data.get("developer") or item.get("developer", "unknown")
        devs.add(dev)

        task_type = data.get("task_type", item.get("tags", "general"))

        if task_type == "onboarding" and "hours_saved" in data:
            onboard_hrs += float(data["hours_saved"])
            onboard_cnt += 1
            continue

        mins = float(data.get("minutes_saved", 0))
        toks = int(data.get("tokens_saved",   0))
        hits = int(data.get("memory_hits",    0))

        total_min   += mins
        total_tok   += toks
        total_tasks += 1

        if task_type not in by_type:
            by_type[task_type] = {"count": 0, "total_minutes": 0.0, "total_tokens": 0}
        by_type[task_type]["count"]         += 1
        by_type[task_type]["total_minutes"] += mins
        by_type[task_type]["total_tokens"]  += toks

    return {
        "total_tasks":            total_tasks,
        "total_minutes_saved":    round(total_min, 1),
        "total_hours_saved":      round(total_min / 60, 2),
        "total_tokens_saved":     total_tok,
        "developers_onboarded":   onboard_cnt,
        "onboarding_hours_saved": round(onboard_hrs, 1),
        "total_hours_all":        round((total_min / 60) + onboard_hrs, 2),
        "active_developers":      len(devs),
        "by_task_type": [
            {
                "task_type":     t,
                "count":         v["count"],
                "total_minutes": round(v["total_minutes"], 1),
                "total_tokens":  v["total_tokens"],
            }
            for t, v in sorted(by_type.items(), key=lambda x: -x[1]["total_minutes"])
        ],
    }


# ── REPORT ───────────────────────────────────────────────────────────────────
def report(as_json=False, local_only=False):
    mem_stats = get_memory_stats()
    source_label = "local SQLite"
    agg = None

    # Try DDB first (team aggregate) unless --local flag
    if not local_only:
        items = _fetch_ddb_savings()
        if items is not None:
            agg = _aggregate_ddb_items(items)
            source_label = f"shared DDB ({agg['active_developers']} developer(s))"

    # Fall back to local SQLite
    if agg is None:
        conn = get_tracker_db()
        totals = conn.execute("""
            SELECT COUNT(*) as tasks, SUM(minutes_saved) as minutes, SUM(tokens_saved) as tokens
            FROM task_savings
        """).fetchone()
        by_type = conn.execute("""
            SELECT task_type, COUNT(*) as count,
                   SUM(minutes_saved) as total_minutes, SUM(tokens_saved) as total_tokens
            FROM task_savings GROUP BY task_type ORDER BY total_minutes DESC
        """).fetchall()
        onboard = conn.execute("""
            SELECT COUNT(*) as cnt, SUM(hours_saved) as hrs FROM developer_onboarding
        """).fetchone()
        conn.close()

        minutes    = float(totals["minutes"] or 0)
        tokens     = int(totals["tokens"]    or 0)
        tasks      = int(totals["tasks"]     or 0)
        o_hrs      = float(onboard["hrs"]    or 0)
        o_cnt      = int(onboard["cnt"]      or 0)
        agg = {
            "total_tasks":            tasks,
            "total_minutes_saved":    round(minutes, 1),
            "total_hours_saved":      round(minutes / 60, 2),
            "total_tokens_saved":     tokens,
            "developers_onboarded":   o_cnt,
            "onboarding_hours_saved": round(o_hrs, 1),
            "total_hours_all":        round((minutes / 60) + o_hrs, 2),
            "active_developers":      1,
            "by_task_type": [
                {
                    "task_type":     r["task_type"],
                    "count":         r["count"],
                    "total_minutes": round(float(r["total_minutes"] or 0), 1),
                    "total_tokens":  int(r["total_tokens"] or 0),
                }
                for r in by_type
            ],
        }

    data = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source":        source_label,
        "summary":       agg,
        "memory_health": mem_stats,
        "assumptions": {
            "time_baselines_minutes":    TIME_BASELINES,
            "token_baselines":           TOKEN_BASELINES,
            "per_hit_token_multiplier":  PER_HIT_TOKEN_MULTIPLIER,
            "setup_time_without_hours":  SETUP_TIME_WITHOUT_HOURS,
            "setup_time_with_ddb_hours": SETUP_TIME_WITH_DDB_HOURS,
        },
    }

    if as_json:
        ts   = datetime.now().strftime("%Y%m%dT%H%M%S")
        path = REPORT_DIR / f"kiro-savings-report-{ts}.json"
        with open(path, "w") as f:
            json.dump(data, f, indent=2)
        print(f"[savings] Report written to {path}")
        return

    total_hours  = agg["total_hours_all"]
    total_tokens = agg["total_tokens_saved"]
    total_tasks  = agg["total_tasks"]
    onboard      = agg["developers_onboarded"]
    o_hrs        = agg["onboarding_hours_saved"]
    active_devs  = agg["active_developers"]

    print(f"\n{'═'*65}")
    print(f"  KIRO MEMORY LAYER — SAVINGS REPORT")
    print(f"  {data['generated_at'][:19].replace('T',' ')} UTC  |  source: {source_label}")
    print(f"{'═'*65}")
    print(f"  Active developers:     {active_devs}")
    print(f"  Tasks logged:          {total_tasks}")
    print(f"  Time saved (tasks):    {agg['total_minutes_saved']:.0f} min ({agg['total_hours_saved']:.1f} hrs)")
    print(f"  Onboarding saved:      {o_hrs:.1f} hrs ({onboard} developer(s))")
    print(f"  TOTAL TIME SAVED:      {total_hours:.1f} hrs")
    print(f"  Tokens saved:          {total_tokens:,}")
    print(f"{'─'*65}")
    print(f"  Memory health (local):")
    print(f"    Rows cited:          {mem_stats['total_cited']}")
    print(f"    Rows surfaced:       {mem_stats['total_surfaced']}")
    if mem_stats["cited_by_scope"]:
        top = max(mem_stats["cited_by_scope"], key=mem_stats["cited_by_scope"].get)
        print(f"    Top scope (cited):   {top}")
    print(f"{'─'*65}")
    if agg["by_task_type"]:
        print(f"  By task type:")
        for r in agg["by_task_type"]:
            print(f"    {r['task_type']:<16} {r['count']:>3} tasks  "
                  f"{r['total_minutes']:>6.0f} min  "
                  f"{r['total_tokens']:>8,} tokens")
    print(f"{'═'*65}\n")


# ── MAIN ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd")

    lg = sub.add_parser("log", help="Log a completed task")
    lg.add_argument("--type",   required=True, dest="task_type",
                    choices=list(TIME_BASELINES.keys()))
    lg.add_argument("--desc",   default="", dest="description")
    lg.add_argument("--hits",   type=int, default=0, dest="memory_hits")
    lg.add_argument("--source", default="local-memory",
                    help="local-memory / ddb / jira / gitlab / base-model")

    lo = sub.add_parser("log-onboarding", help="Log a new developer onboarded")
    lo.add_argument("--developer",  required=True)
    lo.add_argument("--setup-type", default="ddb-native",
                    choices=["ddb-native", "full-local", "consumer-kit"])

    rp = sub.add_parser("report", help="Print savings summary")
    rp.add_argument("--json",  action="store_true", help="Write JSON to ~/Downloads/")
    rp.add_argument("--local", action="store_true", help="Local SQLite only (offline)")

    ll = sub.add_parser("log-latency", help="Log a DDB vs ChromaDB latency comparison")
    ll.add_argument("--query",       required=True)
    ll.add_argument("--scope",       default="all")
    ll.add_argument("--ddb-ms",      type=float, required=True)
    ll.add_argument("--chroma-ms",   type=float, required=True)
    ll.add_argument("--ddb-hits",    type=int, default=0)
    ll.add_argument("--chroma-hits", type=int, default=0)

    sub.add_parser("latency-report", help="Show DDB vs ChromaDB latency stats")

    args = parser.parse_args()

    if args.cmd == "log":
        log_task(args.task_type, args.description, args.memory_hits, args.source)
    elif args.cmd == "log-onboarding":
        log_onboarding(args.developer, args.setup_type)
    elif args.cmd == "log-latency":
        log_latency(args.query, args.scope, args.ddb_ms, args.chroma_ms, args.ddb_hits, args.chroma_hits)
    elif args.cmd == "latency-report":
        latency_report()
    elif args.cmd == "report":
        report(as_json=args.json, local_only=getattr(args, "local", False))
    else:
        parser.print_help()
