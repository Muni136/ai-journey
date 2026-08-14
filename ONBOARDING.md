# AI Memory Vault — Team Onboarding

**Persistent knowledge store for engineering teams.**  
Every architectural decision, investigation finding, and confirmed behavior — queryable by anyone on the team, automatically surfaced by your AI agent before it acts.

---

## Prerequisites

| Requirement | Notes |
|---|---|
| **macOS** or **WSL2 on Windows** | Native Windows CMD/PowerShell not supported |
| AWS CLI configured | `aws configure` or `aws sso login` |
| Kiro CLI *(or Cursor / Windsurf / GitHub Copilot / GitLab Duo)* | [Download Kiro](https://kiro.dev) — see [Adapting to Other IDEs](#adapting-to-other-ai-ides) |
| Python 3.11+ | `brew install python3` or `apt-get install python3` |

> **Windows users:** Install WSL2 (`wsl --install` in PowerShell as Admin), then follow all steps inside the WSL2 terminal.

---

## One-Time Setup (~5–15 minutes)

### Option A — Same-department developers (fastest)

Already have Kiro + AWS SSO on the dev account configured? Ask your team lead for the onboard script location. One command (~5-10 min):

```bash
aws s3 cp s3://<your-team-artifacts-bucket>/bin/onboard.sh /tmp/onboard.sh && bash /tmp/onboard.sh
```

**What it does (all prompted, all default Y):**
1. Installs `boto3` + `chromadb` — skips if already installed (~1 min first time)
2. Configures **Amazon Bedrock Titan Embeddings v2** as the embedding backend (approved service, ~$0.001/month)
3. Full DDB pull → warms local ChromaDB with all team rows (~2 min)

**Total: ~5-10 min** if Kiro + AWS SSO already configured.

**Prerequisites:**
- Active AWS SSO session: `aws sso login` (dev account)
- Python 3.8+, ~300MB disk

---

### Option B — S3-hosted artifacts (team setup)

If your team hosts artifacts in S3:

```bash
AI_MEMORY_BUCKET=your-s3-bucket AI_MEMORY_REGION=us-east-1 bash setup.sh
```

### Option C — Local setup (individual, no AWS required for memory)

Clone this repo and run directly:

```bash
git clone https://github.com/munikumar-pulikanti/ai-memory-vault.git ~/Downloads/ai-memory-vault-public
cd ~/Downloads/ai-memory-vault-public
bash setup.sh
```

**Total: ~15 min** including model download.

The script handles everything:
- Creates `~/.ai-memory-vault/` directory structure
- Initializes local SQLite knowledge DB
- Walks you through configuring MCP integrations (Jira, SonarQube) — only asks for what's missing
- Auto-generates `~/.kiro/settings/mcp.json`
- Pulls shared team knowledge from DynamoDB (if configured)
- Indexes ChromaDB for local semantic search

**Restart Kiro when done** — MCP servers load at startup.

---

## Daily Workflow

Zero habit change. After every completed task, say **`mem update`** in Kiro.

Kiro will:
1. Check for duplicate/conflicting rows
2. Save confirmed findings to local SQLite
3. Sync to shared team DynamoDB
4. Re-index ChromaDB

To manually pull latest team knowledge:
```bash
python3 ~/.ai-memory-vault/bin/ddb_sync.py pull
```

---

## Architecture

```
┌─────────────────────────────────────────────┐
│              Kiro Agent (IDE)               │
│  ┌─────────────────────────────────────┐   │
│  │  Steering Files (memory.md, etc.)   │   │
│  │  Query-First Rule: DB before tools  │   │
│  └──────────────┬──────────────────────┘   │
└─────────────────┼───────────────────────────┘
                  │
        ┌─────────▼─────────┐
        │  SQLite + FTS     │  ← local, instant
        │  global_brain.db  │
        └─────────┬─────────┘
                  │
        ┌─────────▼─────────┐
        │  ChromaDB (RAG)   │  ← semantic search, offline
        │  all-MiniLM-L6-v2 │
        └─────────┬─────────┘
                  │
        ┌─────────▼─────────┐
        │  DynamoDB         │  ← team sync layer
        │  (shared store)   │
        └───────────────────┘
```

**Lookup order:** SQL summaries → FTS → RAG → full scan. Stops at first useful result.

**Token savings:** Lazy loading — only loads context relevant to the current task scope.

---

## Shared DynamoDB Table (Optional — Team Setup)

To enable team knowledge sharing, create a DynamoDB table and set:

```bash
export AI_MEMORY_DDB_TABLE=your-team-ai-memory-table
export AI_MEMORY_REGION=us-east-1
```

Table schema:
- Partition key: `id` (String)
- No sort key required
- On-demand billing recommended

---

## Web Demo App

Search the shared knowledge base visually:

```bash
cd ~/Downloads/ai-memory-vault-public && python3 app.py
# Open: http://localhost:5001
```

Search modes:
- **⚡ Smart** — FTS first, falls back to RAG
- **🔍 FTS** — exact keyword (case-insensitive)
- **🧠 RAG** — semantic / concept search
- **🕐 Recent** — latest rows
- **🌐 Shared (DDB)** — query team DynamoDB directly

---

## Adapting to Other AI IDEs

The memory layer (SQLite + ChromaDB + DynamoDB) is 100% IDE-agnostic. Only the steering files need adapting:

| IDE / Agent | Steering file location |
|-------------|----------------------|
| **Kiro** | `~/.kiro/steering/*.md` |
| **Claude (claude.ai Projects)** | Paste into Project Instructions |
| **Claude API / custom agent** | Include as a `system` message block |
| **Amazon Q Developer** | `.amazonq/instructions.md` in your repo |
| **GitHub Copilot** | `.github/copilot-instructions.md` |
| **GitLab Duo** | `.gitlab/duo/instructions.md` |
| **Cursor** | `.cursorrules` |
| **Windsurf** | `.windsurfrules` |
| **Claude Desktop (MCP)** | Add to system prompt in `claude_desktop_config.json` |

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `aws s3 cp` fails | Run `aws configure` or `aws sso login` |
| `ddb_sync.py pull` auth error | Refresh AWS credentials |
| `rag_sync.py sync` fails | `pip3 install sentence-transformers` |
| MCP not showing in Kiro | Restart Kiro after setup |
| Windows: command not found | Use WSL2 terminal, not PowerShell |
| `sqlite3` not found on WSL2 | `sudo apt-get install sqlite3` |
| `uvx: command not found` | `pip3 install uv` or `brew install uv` |
| `npx: command not found` | `brew install node` |

---

*MIT License · Contributions welcome*
