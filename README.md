# AI Memory Vault

**Persistent AI memory for engineering teams — built for Kiro agentic workflows.**

Your AI agent remembers everything across sessions: investigation findings, architectural decisions, known bugs, script commands. It queries this knowledge base *before* touching any tool — Jira, AWS, code repos, Confluence. New team members get accumulated context automatically.

---

## Why

Engineers re-investigate the same problems constantly. Logs, tickets, dashboards — trying to remember what was figured out last month. This fixes that.

The agent queries the knowledge base before acting. So instead of starting from scratch every session, it starts from where the team left off.

**Observable token savings:** lazy loading means only the relevant scope is loaded per session — not everything upfront.

---

## Architecture

```
┌─────────────────────────────────────────────┐
│              Kiro Agent (IDE)               │
│         Query-First: DB before tools        │
└──────────────────┬──────────────────────────┘
                   │
         ┌─────────▼─────────┐
         │  SQLite + FTS     │  local, instant, zero cost
         └─────────┬─────────┘
                   │
         ┌─────────▼─────────┐
         │  ChromaDB (RAG)   │  semantic search, fully offline
         │  all-MiniLM-L6-v2 │  ~80MB model, no network
         └─────────┬─────────┘
                   │
         ┌─────────▼─────────┐
         │  DynamoDB         │  team sync — shared knowledge
         └───────────────────┘
```

**Lookup order:** SQL summaries → scoped SQL → FTS → RAG → full scan. Stops at first useful result.

---

## Quick Start

```bash
git clone https://github.com/Muni136/ai-memory-vault.git
cd ai-memory-vault
bash setup.sh
```

Then restart Kiro — MCP servers load at startup.

---

## What's Included

| File/Dir | Purpose |
|----------|---------|
| `setup.sh` | One-command bootstrap installer |
| `app.py` | Web UI for searching the knowledge base |
| `steering/prompt-templates.md` | Trigger phrases and agentic workflows — copy to your IDE's steering location |
| `bin/rag_sync.py` | Sync SQLite → ChromaDB for semantic search |
| `bin/ddb_sync.py` | Push/pull team knowledge via DynamoDB |
| `bin/session-log.sh` | Append findings to session log |
| `templates/` | Web UI templates |

---

## Knowledge DB Rules

- **Store:** architecture, component behavior, known bugs, config, references, pending changes
- **Never store:** user IDs, case-specific data, query result rows, timestamps
- **Ephemeral facts** (sprint context, test results): set 7-day TTL with `stale_after`
- **Architectural knowledge:** `stale_after = NULL` — never expires

---

## Trigger Phrases (Prompt Templates)

| Phrase | Action |
|--------|--------|
| `mem update` | Save session findings to DB + sync |
| `show prompts` | List all available trigger phrases |
| `sf-health` | Check Step Functions for failures (customize ARNs) |
| `lambda-health` | Check Lambda error rates / recent failures (customize log groups) |
| `apigw-health` | Check API Gateway 4xx/5xx error rates (customize stage/API name) |
| `investigate <id> <date> <worker>` | Run investigation workflow |
| `start <TICKET-ID>` | New feature/bug fix workflow |

Customize `steering/prompt-templates.md` for your team's workflows.

---

## Adapting to Other AI IDEs

The memory layer is 100% IDE-agnostic. Only steering files need adapting:

| IDE / Agent | Location |
|-------------|----------|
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

## Stack

- **SQLite** — local knowledge store + FTS
- **ChromaDB** — local semantic search (offline, no API key)
- **DynamoDB** — optional team sync layer
- **Kiro** — agentic IDE ([kiro.dev](https://kiro.dev)) · also works with Cursor, Windsurf, GitHub Copilot, GitLab Duo
- **sentence-transformers** — `all-MiniLM-L6-v2` embedding model

---

## Requirements

- Python 3.11+
- AWS CLI (for DynamoDB sync and optional S3 artifact hosting)
- Kiro CLI or any compatible AI IDE (Cursor, Windsurf, GitHub Copilot, GitLab Duo)
- macOS or WSL2

---

## License

MIT
