# MCP Server Configuration Guide

MCP servers are configured automatically by `setup.sh`. Run it if you haven't already:

```bash
bash setup.sh
```

The script checks what's already configured and only asks for what's missing. It auto-generates `~/.kiro/settings/mcp.json` — no manual editing needed.

**Restart Kiro after setup** — MCP servers load at startup.

---

## Adding a Server Manually

Edit `~/.kiro/settings/mcp.json` and restart Kiro.

**SQLite memory (required — local knowledge DB):**
```json
"sqlite-memory": {
  "command": "uvx",
  "args": ["mcp-server-sqlite", "--db-path", "/Users/your-username/.ai-memory-vault/global_brain.db"]
}
```

**Jira:**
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

**SonarQube:**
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

**Postgres (via AWS Secrets Manager):**
```json
"postgres-db": {
  "command": "/Users/your-username/.kiro/settings/pg-mcp-wrapper.sh",
  "args": ["your-secret-id", "us-east-1"],
  "env": {"NODE_TLS_REJECT_UNAUTHORIZED": "0"},
  "disabled": false,
  "autoApprove": ["query"]
}
```

**Disable a server temporarily:**
```json
"some-server": {
  "disabled": true
}
```

---

## The `pg-mcp-wrapper.sh` Script

Fetches DB credentials from AWS Secrets Manager at runtime — no passwords stored in `mcp.json`.

Arguments:
- `$1` — Secrets Manager secret ID
- `$2` — AWS region
- `PG_HOST_OVERRIDE` env var — override the DB host from the secret

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `uvx: command not found` | `pip3 install uv` or `brew install uv` |
| `npx: command not found` | `brew install node` |
| Jira MCP not working | Token expired — regenerate at id.atlassian.com |
| Postgres MCP hangs | AWS creds expired — run `aws sso login` or `aws configure` |
| Server not in Kiro | Restart Kiro after editing mcp.json |
| `pg-mcp-wrapper.sh: Permission denied` | `chmod +x ~/.kiro/settings/pg-mcp-wrapper.sh` |
