# AI Memory Vault — Implementation Spec

> A persistent, cross-session knowledge base for engineers and engineering teams.  
> The AI agent queries this knowledge base before touching any external tool — surfacing prior investigation findings, architectural decisions, and accumulated context automatically.  
> No domain knowledge is pre-loaded. No employer or team is assumed. Works for a solo engineer on day one.

---

## Individual vs Team Use

This system works equally well for a single engineer as it does for a team.

**As an individual:**
- The SQLite + ChromaDB layers are fully self-contained — no DynamoDB, no team setup required
- Personal investigation findings, debugging patterns, and architectural notes accumulate across sessions
- No domain knowledge is pre-loaded — the system learns only what you explicitly save via `mem update`
- Nothing about your employer, team, or domain is required or assumed

**As a team:**
- DynamoDB acts as the optional sync layer — enable only when you want to share knowledge across contributors
- Each contributor's entries are attributed via the `developer` field
- New team members get accumulated context automatically on first `ddb_sync.py pull`

**The knowledge base contains only what you put into it.** There is no pre-built domain model. A frontend engineer, a data engineer, a solo indie developer, and an enterprise platform team can all use the same system — the scopes, tags, and content reflect their own work, not any assumed domain.

---

## System Overview

Three storage tiers working in sequence:

```
SQLite + FTS  (local, instant, zero cost)
    → ChromaDB  (local semantic search, fully offline)
        → DynamoDB  (optional team sync layer)
```

The agent implements a **Query-First Rule**: before calling Jira, AWS, any cloud console, or reading code — it queries the knowledge base. This applies to every session, every developer, including new team members who haven't set any context yet.

---

## Context Loading — Weighted Preference Order

The agent loads context in strict priority order, stopping as soon as a step returns useful results. Each step has a defined quality weight that determines when to stop vs escalate.

| Priority | Step | Method | Weight | Stop condition |
|----------|------|---------|--------|----------------|
| 1 | **Scope summaries** | SQL `WHERE type='summary'` | Highest — always run | Always load; never skip |
| 2 | **Scoped detail rows** | SQL `WHERE scope='<scope>'` | High — precise, zero ambiguity | Stop if ≥1 relevant row returned |
| 3 | **Full-text search (FTS)** | FTS5 `MATCH` on content + tags | High — exact keyword, fast | Stop if ≥1 result returned |
| 4 | **Semantic search (RAG)** | ChromaDB cosine similarity | Medium — fuzzy, concept-level | Stop if similarity score ≥ 0.65 |
| 5 | **Full scan** | SQL `SELECT *` no filter | Low — last resort, noisy | Use only when steps 1–4 return nothing |

**Why this order:**

- **Summaries first** — one row per scope, minimal tokens, gives the agent orientation before anything else. Never skipped.
- **Scoped SQL before FTS** — when the scope is already known (from the user's message, a ticket ID, or prior context), a direct SQL filter is more precise and cheaper than a keyword search.
- **FTS before RAG** — exact keyword match is deterministic and fast. RAG adds latency and introduces false positives at low similarity scores. Only escalate when FTS returns zero.
- **RAG with threshold** — results below 0.65 cosine similarity are discarded. A low-confidence semantic match is worse than no match; it injects noise into the agent's context window.
- **Full scan avoided** — scanning all rows at session start defeats lazy loading. It is a diagnostic tool, not a default.

**Lazy Loading Rule:** Step 1 (summaries) runs at every session start. Steps 2–5 run on demand only — triggered when the user's first message makes the relevant scope clear via a task keyword, ticket ID, or explicit scope mention. Pre-loading all scope detail rows at session start wastes 3,000–6,000 tokens per session.

**Quality signal for the agent:** When presenting retrieved context to the user, prefix it with its source tier:
- *"From memory (confirmed fact):"* — came from scoped SQL, type = architecture/behavior/known-bug
- *"From memory (keyword match):"* — came from FTS
- *"From memory (semantic match, ~NN% confidence):"* — came from RAG
- *"No prior memory found — starting fresh."* — all steps returned nothing

---

## Storage Layer Specs

### Tier 1 — SQLite (`~/.ai-memory-vault/global_brain.db`)

**Table: `memories`**

| Column | Type | Notes |
|--------|------|-------|
| `id` | INTEGER PK AUTOINCREMENT | |
| `scope` | TEXT | Domain area — define your own (e.g. `auth`, `payments`, `infra`, `shared`) |
| `type` | TEXT | See allowed types below |
| `tags` | TEXT | Free-form keywords, comma-separated |
| `content` | TEXT | The knowledge itself |
| `updated_at` | INTEGER | Unix timestamp |
| `stale_after` | INTEGER | Unix timestamp; NULL = never expires |
| `stale_reason` | TEXT | Why it was marked stale |

**Table: `memories_fts`** — FTS5 virtual table over `content` + `tags`, linked to `memories` via `content_rowid='id'`

**Table: `meta`** — key/value store for DB metadata

**Allowed types:**

| Type | Use for | Expires? |
|------|---------|----------|
| `architecture` | System design decisions, component relationships | Never |
| `component` | Details about a specific service or module | Never |
| `behavior` | Confirmed runtime behavior, business rules | Never |
| `known-bug` | Confirmed bugs, workarounds | Never |
| `config` | Environment config, feature flags, endpoints | Never |
| `reference` | Links, runbooks, doc pointers | Never |
| `pending-change` | Planned changes not yet merged | Never |
| `summary` | Auto-generated per-scope summary (one per scope) | Never |
| `ephemeral` | Sprint context, test results, transient state | 7 days |

**Rules:**
- Only `ephemeral` rows ever get a `stale_after` TTL (7-day default: `unixepoch()+604800`)
- All other types: `stale_after = NULL` — knowledge never expires automatically
- Never store: user/entity IDs, case-specific timestamps, query result rows, secrets
- Before any INSERT: check for conflicts on same `scope` + `tags`; mark old row stale first, then insert fresh

**Schema DDL:**
```sql
CREATE TABLE IF NOT EXISTS memories (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  scope       TEXT,
  type        TEXT,
  tags        TEXT,
  content     TEXT,
  updated_at  INTEGER,
  stale_after INTEGER,
  stale_reason TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts
  USING fts5(content, tags, content='memories', content_rowid='id');

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
```

---

### Tier 2 — ChromaDB (`~/.ai-memory-vault/chroma/`)

- Collection name: `crew_memory` (rename to match your project)
- Embedding model: `all-MiniLM-L6-v2` (sentence-transformers, local, ~80MB, no network required)
- Synced from SQLite via `rag_sync.py sync` — run after every bulk insert
- Each document = `content` field; metadata carries `scope`, `type`, `tags`, `updated_at`, `db_id`
- Similarity score = `(1 - cosine_distance) * 100`
- **Minimum useful threshold: 65%** — discard results below this to avoid noise

---

### Tier 3 — DynamoDB (optional, team sync)

- Table configurable via `AI_MEMORY_DDB_TABLE` env var
- Partition key: `id` (String), no sort key required
- On-demand billing recommended
- Additional fields for fuzzy scan: `content_lower`, `tags_lower`, `content_norm`, `tags_norm`
  - `_lower` = lowercase of original
  - `_norm` = lowercase, hyphens and spaces stripped (e.g. `PROJ-123` → `proj123`)
- `developer` field — identifies contributor
- Filter on scan: exclude rows where `stale_after` exists and is past current epoch
- Pagination: follow `LastEvaluatedKey` until exhausted
- Sort results by `updated_at` descending before returning

---

## Web UI (Flask App)

**Port:** 5001  
**Dependencies:** `flask==3.1.0`, `boto3`, `chromadb`, `sentence-transformers`

**Routes:**

| Route | Method | Description |
|-------|--------|-------------|
| `/` | GET | Main search UI |
| `/comparison` | GET | Before/after comparison view |
| `/vault` | GET | Presentation/demo view |
| `/search` | POST | Local search (SQLite FTS + ChromaDB RAG) |
| `/search/shared` | POST | DynamoDB team search |
| `/summarize` | POST | Generate bullet-point summary of a memory row |
| `/stats` | GET | Per-scope row counts from SQLite |
| `/stats/shared` | GET | Per-developer row counts from DynamoDB |

**`/search` request:**
```json
{ "query": "string", "scope": "string (optional)", "mode": "smart|fts|rag|recent" }
```

**`/search` response:**
```json
{
  "results": [...],
  "count": 0,
  "mode": "fts|rag|recent|smart",
  "fts_tried": true,
  "rag_tried": false,
  "error": null
}
```

**Search modes:**
- `smart` (default): FTS first → RAG fallback if zero results
- `fts`: exact keyword only
- `rag`: semantic only
- `recent`: latest 20 rows, no query needed

**Result row shape (both local and DDB):**
```json
{
  "id": "string",
  "scope": "string",
  "type": "string",
  "tags": "string",
  "content": "string",
  "updated_at": 1234567890,
  "updated_at_str": "Jul 31, 2026 18:00 UTC",
  "similarity": 87.3
}
```

**`/summarize` request:**
```json
{ "content": "string", "tags": "string", "type": "string", "scope": "string" }
```

**`/summarize` response:**
```json
{ "bullets": [["🎫 Ticket", "PROJ-123"], ["📦 Where", "auth · Known bug"], ...] }
```

Bullet extraction logic (in order):
1. Ticket references via regex (`[A-Z]+-\d+`)
2. Scope + type label
3. First 2 meaningful sentences from content (>25 chars each, stripped of preamble)
4. Status indicator: Confirmed / Pending / Fixed
5. Technical terms detected: data stores, lambdas, state machines, environments, branches

---

## Agent Steering Files

Steering files are plain Markdown loaded by the AI IDE as persistent system instructions. They encode the agent's operating rules — lookup order, lazy loading, post-task behavior, trigger phrases.

**Required files:**

| File | Purpose |
|------|---------|
| `steering/memory-core.md` | Session start routine, lookup order, lazy loading rule, context weighting, core DB rules |
| `steering/prompt-templates.md` | Trigger phrases and their workflow definitions |

**IDE locations — copy files to the appropriate path:**

| IDE / Agent | Location |
|-------------|----------|
| **Kiro** | `~/.kiro/steering/*.md` |
| **Cursor** | `.cursorrules` |
| **Windsurf** | `.windsurfrules` |
| **GitHub Copilot** | `.github/copilot-instructions.md` |
| **GitLab Duo** | `.gitlab/duo/instructions.md` |
| **Amazon Q Developer** | `.amazonq/instructions.md` in repo root |
| **Claude (claude.ai Projects)** | Paste into Project Instructions |
| **Claude API / custom agent** | Include as `system` message block |
| **Claude Desktop MCP** | Add to system prompt in `claude_desktop_config.json` |

The memory layer (SQLite + ChromaDB + DynamoDB) is 100% IDE-agnostic. Only these steering file paths differ between IDEs.

---

## Trigger Phrases (Prompt Templates)

The agent executes these workflows immediately when the user says the trigger phrase, without asking for clarification unless a required variable is missing.

**`mem update`** — Save session findings:
1. Check for existing rows with same scope+tags; mark stale if found
2. Insert fresh row with confirmed facts from this session
3. Run `rag_sync.py sync` + `rag_sync.py summarize` + `ddb_sync.py push`
4. Append to `session.log`

**`start <TICKET-ID>`** — New feature/bug fix workflow:
1. Fetch ticket (summary, description, acceptance criteria)
2. FTS on ticket keywords → load relevant memory scope
3. Check repo branch vs master
4. Read spec/README; sync to `~/.ai-memory-vault/specs/`
5. Present numbered implementation plan with files to change, approach, test strategy
6. **Wait for explicit "go"/"yes"/"start" before writing any code**
7. After implementation: run tests, fix failures, then present result

**`investigate <id> <date> <context>`** — Production failure investigation:
1. FTS on `<id>` and `<context>` — surface prior findings first
2. Check CloudWatch logs for time window around `<date>`
3. Check relevant data stores
4. Report root cause hypothesis, component that failed, recommended fix
5. Prompt `mem update` if new finding confirmed

**`sf-health`** — Check Step Functions for FAILED executions:
1. List executions with status `FAILED` for each configured state machine (last 24h)
2. Report execution name, start time, error, and cause per failure
3. If failures found → start investigation flow

**`lambda-health [function] [hours]`** — Check Lambda function health:
1. Query CloudWatch Logs Insights for `ERROR|WARN|Task timed out`
2. Check metrics: `Errors`, `Throttles`, `Duration`
3. Report error count, throttle count, p99 duration, sample error messages

**`apigw-health [api] [stage] [hours]`** — Check API Gateway error rates:
1. Check CloudWatch metrics: `4XXError`, `5XXError`, `Latency`, `Count`
2. Check access logs for failing endpoints
3. Report: total requests, 4xx rate, 5xx rate, p99 latency, top failing endpoints
4. Flag as actionable if 5xx rate > 1%

**`show prompts`** — List all trigger phrases with one-line descriptions.

---

## Utility Scripts (`~/.ai-memory-vault/bin/`)

**`rag_sync.py`**

| Command | Action |
|---------|--------|
| `sync` | Read all non-stale SQLite rows, upsert into ChromaDB collection |
| `summarize` | Generate/refresh one `summary` row per scope in SQLite |
| `query "<text>" [--scope X] [--top N]` | Semantic search, return top-N results (default 5) |

**`ddb_sync.py`**

| Command | Action |
|---------|--------|
| `pull` | Scan DynamoDB, merge into local SQLite (skip rows already present by id) |
| `push` | Write local SQLite rows to DynamoDB, add `developer` field |
| `status` | Print: local row count, DDB row count, last sync timestamp |

**`session-log.sh "<message>"`** — Append timestamped entry to `~/.ai-memory-vault/session.log`

---

## Setup Script (`setup.sh`)

Interactive one-command bootstrap. Environment variables:
- `AI_MEMORY_BUCKET` — S3 bucket for team-hosted artifacts (optional)
- `AI_MEMORY_REGION` — AWS region (default: `us-east-1`)
- `AI_MEMORY_DDB_TABLE` — DynamoDB table name for team sync (optional)

**Steps:**
1. OS check: macOS or Linux/WSL2 required
2. Python 3.11+ check; installs via brew or apt-get if missing
3. AWS credentials check (`aws sts get-caller-identity`) — required only if DDB sync is enabled
4. Read existing IDE MCP config — detect which servers are already configured; skip those
5. Prompt only for missing integrations (Jira, GitLab, SonarQube, Postgres) — skip if already present
6. Display summary of what will be added; wait for user confirmation before writing anything
7. Create directories: `~/.ai-memory-vault/{bin,chroma,specs}`
8. Pull artifacts from S3 if `AI_MEMORY_BUCKET` is set; otherwise use local repo files
9. Write/merge MCP config (additive — never overwrites existing entries, backs up first)
10. Install Python dependencies
11. Initialize SQLite schema
12. Run `ddb_sync.py pull` → `rag_sync.py sync` → `rag_sync.py summarize`

---

## MCP Server Configuration

Minimum required entry in your IDE's MCP config file:

```json
"sqlite-memory": {
  "command": "uvx",
  "args": ["mcp-server-sqlite", "--db-path", "/Users/<username>/.ai-memory-vault/global_brain.db"]
}
```

Optional entries:

```json
"jira-bridge": {
  "command": "npx",
  "args": ["-y", "mcp-jira-cloud"],
  "env": {
    "JIRA_BASE_URL": "https://your-org.atlassian.net",
    "JIRA_USER_EMAIL": "you@yourcompany.com",
    "JIRA_API_TOKEN": "your-api-token"
  }
}
```

```json
"sonarqube": {
  "command": "npx",
  "args": ["-y", "@modelcontextprotocol/server-sonarqube"],
  "env": {
    "SONARQUBE_URL": "https://your-sonar-instance.com",
    "SONARQUBE_TOKEN": "your-sonar-token"
  }
}
```

```json
"postgres-db": {
  "command": "/Users/<username>/.kiro/settings/pg-mcp-wrapper.sh",
  "args": ["your-secret-id", "us-east-1"],
  "env": {"NODE_TLS_REJECT_UNAUTHORIZED": "0"},
  "autoApprove": ["query"]
}
```

`pg-mcp-wrapper.sh` fetches DB credentials from AWS Secrets Manager at runtime — no passwords stored in the config file.

---

## Session Start Routine (Agent Must Do This Every Session)

```bash
# 1. Load summaries — always, every session (minimal tokens)
sqlite3 ~/.ai-memory-vault/global_brain.db \
  "SELECT scope, content FROM memories
   WHERE type='summary' AND (stale_after IS NULL OR stale_after > unixepoch())
   ORDER BY id;"

# 2. Session log — last 10 lines for continuity after context compaction
tail -10 ~/.ai-memory-vault/session.log

# 3. Pull latest shared knowledge — non-blocking, ignore errors
python3 ~/.ai-memory-vault/bin/ddb_sync.py pull 2>/dev/null || true
```

Health checks run in parallel:
- **Jira:** curl to `/rest/api/3/myself` → report `Jira OK` or `Jira AUTH EXPIRED`
- **VPN:** curl to internal host, 3s timeout → report `VPN OK` or `VPN DOWN`
- **AWS:** `aws sts get-caller-identity` → report `AWS OK` or `AWS creds EXPIRED`

---

## Post-Task Hook (Agent Must Do This After Every Task)

After every completed task — code change, investigation, analysis, or decision:

1. Ask: *"Anything worth saving to memory from this task?"*
2. If new architectural or behavioral facts were confirmed: run `mem update` automatically
3. If nothing new confirmed: state that explicitly — do not skip silently

After every INSERT or UPDATE to `global_brain.db`, always auto-run:
```bash
python3 ~/.ai-memory-vault/bin/rag_sync.py sync
python3 ~/.ai-memory-vault/bin/rag_sync.py summarize
python3 ~/.ai-memory-vault/bin/ddb_sync.py push
```

---

## Dependencies

```
flask==3.1.0
boto3
chromadb
sentence-transformers
sqlite3  # Python stdlib
```

System tools required: `sqlite3` CLI, `uvx` (install via `pip install uv` or `brew install uv`), `npx` (install via `brew install node`), `aws` CLI

---

## Directory Structure

```
~/.ai-memory-vault/
├── global_brain.db       # SQLite knowledge store
├── chroma/               # ChromaDB vector index
├── specs/                # Synced spec/design/README files from repos
│   └── <project>/
│       └── <component>.md
├── bin/
│   ├── rag_sync.py       # SQLite → ChromaDB sync + semantic search
│   ├── ddb_sync.py       # DynamoDB push/pull/status
│   └── session-log.sh    # Append to session log
└── session.log           # Running log of findings and decisions
```

---

## What to Customize Per Project

The following are intentionally left as placeholders — substitute your own values:

| Placeholder | What to replace with |
|-------------|---------------------|
| Scope names | Your domain areas (e.g. `auth`, `payments`, `data-pipeline`, `shared`) |
| DDB table name | Your team's DynamoDB table |
| S3 bucket | Your team's artifact bucket (only needed for shared team installs) |
| Step Function ARNs in `sf-health` | Your state machine ARNs |
| Lambda function names in `lambda-health` | Your function names |
| API Gateway names in `apigw-health` | Your API names and stages |
| ChromaDB collection name | Rename `crew_memory` to match your project |
| Postgres secret IDs | Your Secrets Manager secret paths |

Everything else in this spec is generic and requires no modification.

---

## Troubleshooting

| Problem | Fix |
|---------|-----|
| `uvx: command not found` | `pip3 install uv` or `brew install uv` |
| `npx: command not found` | `brew install node` |
| `rag_sync.py sync` fails | `pip3 install sentence-transformers` |
| `ddb_sync.py pull` auth error | Refresh AWS credentials |
| MCP server not appearing in IDE | Restart the IDE after editing MCP config |
| `sqlite3` not found on WSL2 | `sudo apt-get install sqlite3` |
| Windows PowerShell: command not found | Use WSL2 terminal — native Windows not supported |

---

*MIT License*
