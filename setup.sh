#!/usr/bin/env bash
# =============================================================================
#  AI Memory Vault — Bootstrap Installer
#  Checks existing MCP setup, asks only for missing integrations,
#  then wires everything in one shot.
#  Usage: bash setup.sh
#
#  Prerequisites:
#    - AWS CLI configured (aws configure or aws sso login)
#    - S3 bucket with artifacts (set BUCKET below or pass as env var)
#    - Kiro CLI installed
# =============================================================================
set -euo pipefail

# ── Configure these for your environment ──────────────────────────────────────
BUCKET="${AI_MEMORY_BUCKET:-your-s3-artifacts-bucket}"
REGION="${AI_MEMORY_REGION:-us-east-1}"
DDB_TABLE="${AI_MEMORY_DDB_TABLE:-your-team-ai-memory-table}"
# ──────────────────────────────────────────────────────────────────────────────

VAULT="$HOME/.ai-memory-vault"
KIRO_STEERING="$HOME/.kiro/steering"
KIRO_SETTINGS="$HOME/.kiro/settings"
DEMO="$HOME/Downloads/ai-memory-vault-public"
MCP_FILE="$KIRO_SETTINGS/mcp.json"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'
ok()     { echo -e "${GREEN}  ✓ $1${NC}"; }
warn()   { echo -e "${YELLOW}  ⚠ $1${NC}"; }
info()   { echo -e "${CYAN}  → $1${NC}"; }
fail()   { echo -e "${RED}  ✗ $1${NC}"; exit 1; }
header() { echo -e "\n${BOLD}${CYAN}$1${NC}"; }
skip()   { echo -e "  ${YELLOW}↷ $1 — skipped${NC}"; }

# Collected credentials
USER_EMAIL=""
JIRA_TOKEN="";    JIRA_BASE_URL=""
SONAR_TOKEN="";   SONAR_BASE_URL=""
CONFIRMED_URL=""

ask_yn() {
  local prompt="$1"
  local answer
  while true; do
    read -r -p "  ${prompt} [y/n]: " answer
    case "$answer" in
      [Yy]*) return 0 ;;
      [Nn]*) return 1 ;;
      *) echo "  Please enter y or n." ;;
    esac
  done
}

ask_url() {
  local label="$1"
  local default="$2"
  echo -e "  ${CYAN}${label} URL:${NC} ${BOLD}${default}${NC}"
  read -r -p "  Correct? Press Enter to confirm or type a different URL: " override
  if [[ -z "$override" ]]; then
    CONFIRMED_URL="$default"
  else
    CONFIRMED_URL="$override"
    warn "Using custom URL: $CONFIRMED_URL"
  fi
}

echo ""
echo -e "${CYAN}╔══════════════════════════════════════════════╗${NC}"
echo -e "${CYAN}║     AI Memory Vault — Bootstrap Installer    ║${NC}"
echo -e "${CYAN}╚══════════════════════════════════════════════╝${NC}"
echo ""

# ── OS check ──────────────────────────────────────────────────────────────────
OS=$(uname -s)
[[ "$OS" == "Darwin" || "$OS" == "Linux" ]] && ok "OS: $OS" || fail "Use macOS or WSL2 — native Windows not supported"

IS_WSL=false
grep -qi microsoft /proc/version 2>/dev/null && IS_WSL=true
[[ "$IS_WSL" == "true" ]] && info "WSL2 detected"

# ── Python ────────────────────────────────────────────────────────────────────
PY=$(python3 --version 2>/dev/null || echo "")
if [[ -z "$PY" ]]; then
  warn "python3 not found — attempting install..."
  if [[ "$IS_WSL" == "true" ]] || command -v apt-get &>/dev/null; then
    sudo apt-get update -qq && sudo apt-get install -y python3 python3-pip && ok "python3 installed via apt-get"
  elif command -v brew &>/dev/null; then
    brew install python3 && ok "python3 installed via Homebrew"
  else
    fail "python3 not found — install Python 3.11+ manually"
  fi
fi
ok "Python: $(python3 --version)"

# ── AWS creds ─────────────────────────────────────────────────────────────────
info "Checking AWS credentials..."
ACCOUNT=$(aws sts get-caller-identity --query Account --output text 2>/dev/null || echo "")
[[ -z "$ACCOUNT" ]] && fail "AWS credentials not configured — run 'aws configure' or 'aws sso login' first"
ok "AWS account: $ACCOUNT"

# ══════════════════════════════════════════════════════════════════════════════
#  STEP 1 — Inspect existing mcp.json
# ══════════════════════════════════════════════════════════════════════════════
header "── Step 1 of 2: MCP Configuration ────────────────────────────────────"
echo ""

HAS_SQLITE=false; HAS_JIRA=false; HAS_SONAR=false

if [[ -f "$MCP_FILE" ]]; then
  ok "Found existing mcp.json — checking what's already configured..."
  HAS_SQLITE=$(python3 -c "import json; d=json.load(open('$MCP_FILE')); print('true' if 'sqlite-memory' in d.get('mcpServers',{}) else 'false')" 2>/dev/null || echo false)
  HAS_JIRA=$(python3   -c "import json; d=json.load(open('$MCP_FILE')); print('true' if 'jira-bridge'   in d.get('mcpServers',{}) else 'false')" 2>/dev/null || echo false)
  HAS_SONAR=$(python3  -c "import json; d=json.load(open('$MCP_FILE')); print('true' if 'sonarqube'     in d.get('mcpServers',{}) else 'false')" 2>/dev/null || echo false)
else
  info "No mcp.json found — will create fresh."
fi
echo ""

# ── Jira ──────────────────────────────────────────────────────────────────────
if [[ "$HAS_JIRA" == "true" ]]; then
  ok "jira-bridge already configured — skipping"
else
  echo -e "  ${BOLD}Jira MCP${NC} — lets Kiro read/write Jira tickets directly."
  if ask_yn "Set up Jira integration?"; then
    ask_url "Jira" "https://your-org.atlassian.net"
    JIRA_BASE_URL="$CONFIRMED_URL"
    echo -e "\n  ${CYAN}Your email:${NC}"
    read -r -p "  > " USER_EMAIL
    echo -e "\n  ${CYAN}Jira API Token${NC} (create at https://id.atlassian.com/manage-profile/security/api-tokens):"
    read -r -s -p "  > " JIRA_TOKEN; echo ""
    [[ -z "$JIRA_TOKEN" ]] && fail "Jira token cannot be empty"
    ok "Jira token received"
  else
    skip "Jira"
  fi
fi

# ── SonarQube ─────────────────────────────────────────────────────────────────
if [[ "$HAS_SONAR" == "true" ]]; then
  ok "sonarqube already configured — skipping"
else
  echo ""
  echo -e "  ${BOLD}SonarQube MCP${NC} — lets Kiro query code quality results."
  if ask_yn "Set up SonarQube integration?"; then
    ask_url "SonarQube" "https://your-sonar-instance.com"
    SONAR_BASE_URL="$CONFIRMED_URL"
    echo -e "\n  ${CYAN}SonarQube Token:${NC}"
    read -r -s -p "  > " SONAR_TOKEN; echo ""
    [[ -z "$SONAR_TOKEN" ]] && fail "SonarQube token cannot be empty"
    ok "SonarQube token received"
  else
    skip "SonarQube"
  fi
fi

echo ""
read -r -p "  Press Enter to install, or Ctrl+C to abort..."
echo ""

# ══════════════════════════════════════════════════════════════════════════════
#  STEP 2 — Install
# ══════════════════════════════════════════════════════════════════════════════
header "── Step 2 of 2: Installing ─────────────────────────────────────────────"
echo ""

# ── Directories ───────────────────────────────────────────────────────────────
info "Creating directories..."
mkdir -p "$VAULT/bin" "$VAULT/chroma" "$VAULT/specs" "$KIRO_STEERING" "$KIRO_SETTINGS"
ok "Directories ready"

# ── Pull artifacts from S3 (if bucket configured) ─────────────────────────────
if [[ "$BUCKET" != "your-s3-artifacts-bucket" ]]; then
  info "Pulling tools from S3..."
  aws s3 sync "s3://$BUCKET/bin/"      "$VAULT/bin/"      --region "$REGION" --quiet
  aws s3 sync "s3://$BUCKET/steering/" "$KIRO_STEERING/"  --region "$REGION" --quiet
  chmod +x "$VAULT/bin/"*.py "$VAULT/bin/"*.sh 2>/dev/null || true
  ok "Artifacts synced from S3"
else
  warn "No S3 bucket configured — copy bin/ and steering/ files manually to $VAULT/bin/ and $KIRO_STEERING/"
fi

# ── mcp.json ──────────────────────────────────────────────────────────────────
info "Configuring mcp.json..."
[[ -f "$MCP_FILE" ]] && cp "$MCP_FILE" "${MCP_FILE}.bak" && ok "Backup saved: mcp.json.bak"

python3 - <<PYEOF
import json, os

mcp_file  = "$MCP_FILE"
home      = "$HOME"
email     = "$USER_EMAIL"
jira_tok  = "$JIRA_TOKEN"
jira_url  = "$JIRA_BASE_URL"
sonar_tok = "$SONAR_TOKEN"
sonar_url = "$SONAR_BASE_URL"

if os.path.exists(mcp_file):
    with open(mcp_file) as f:
        cfg = json.load(f)
else:
    cfg = {}

servers = cfg.setdefault("mcpServers", {})
added = []

if "sqlite-memory" not in servers:
    servers["sqlite-memory"] = {
        "command": "uvx",
        "args": ["mcp-server-sqlite", "--db-path", f"{home}/.ai-memory-vault/global_brain.db"]
    }
    added.append("sqlite-memory")

if jira_tok and "jira-bridge" not in servers:
    servers["jira-bridge"] = {
        "command": "npx",
        "args": ["-y", "mcp-jira-cloud"],
        "env": {
            "JIRA_BASE_URL": jira_url,
            "JIRA_USER_EMAIL": email,
            "JIRA_API_TOKEN": jira_tok
        }
    }
    added.append("jira-bridge")

if sonar_tok and "sonarqube" not in servers:
    servers["sonarqube"] = {
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-sonarqube"],
        "env": {
            "SONARQUBE_URL": sonar_url,
            "SONARQUBE_TOKEN": sonar_tok
        },
        "disabled": False
    }
    added.append("sonarqube")

with open(mcp_file, "w") as f:
    json.dump(cfg, f, indent=2)

for s in added:
    print(f"  ✓ Added: {s}")
if not added:
    print("  All selected servers already present")
PYEOF
ok "mcp.json updated"

# ── Python deps ───────────────────────────────────────────────────────────────
info "Installing Python dependencies..."
pip3 install -q boto3 chromadb sentence-transformers flask 2>/dev/null || \
pip3 install -q --break-system-packages boto3 chromadb sentence-transformers flask 2>/dev/null || \
warn "Some pip installs may need manual attention"
ok "Python dependencies installed"

# ── SQLite DB ─────────────────────────────────────────────────────────────────
info "Initializing local knowledge DB..."
DB="$VAULT/global_brain.db"
sqlite3 "$DB" "
CREATE TABLE IF NOT EXISTS memories (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  scope TEXT, type TEXT, tags TEXT, content TEXT,
  updated_at INTEGER, stale_after INTEGER, stale_reason TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts
  USING fts5(content, tags, content='memories', content_rowid='id');
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"
ok "SQLite DB ready"

# ── Pull shared team knowledge ────────────────────────────────────────────────
if [[ -f "$VAULT/bin/ddb_sync.py" && "$DDB_TABLE" != "your-team-ai-memory-table" ]]; then
  info "Pulling shared team knowledge from DynamoDB..."
  python3 "$VAULT/bin/ddb_sync.py" pull 2>/dev/null && ok "Team knowledge synced" || warn "DDB sync skipped"
else
  warn "DDB sync skipped — configure AI_MEMORY_DDB_TABLE or copy ddb_sync.py to $VAULT/bin/"
fi

# ── Index ChromaDB ────────────────────────────────────────────────────────────
if [[ -f "$VAULT/bin/rag_sync.py" ]]; then
  info "Building local semantic search index..."
  python3 "$VAULT/bin/rag_sync.py" sync      2>/dev/null && \
  python3 "$VAULT/bin/rag_sync.py" summarize 2>/dev/null && \
  ok "ChromaDB indexed" || warn "ChromaDB indexing skipped"
fi

# ── Done ──────────────────────────────────────────────────────────────────────
echo ""
echo -e "${GREEN}╔══════════════════════════════════════════════╗${NC}"
echo -e "${GREEN}║  All done! You're fully set up.              ║${NC}"
echo -e "${GREEN}╚══════════════════════════════════════════════╝${NC}"
echo ""
echo -e "${BOLD}  Next steps:${NC}"
echo -e "  1. ${BOLD}Restart Kiro${NC} — MCP servers load at startup"
echo -e "  2. Copy steering files to ~/.kiro/steering/"
echo -e "  3. Start the demo app:  cd $DEMO && python3 app.py"
echo -e "  4. Open:                http://localhost:5001"
echo ""
echo -e "${CYAN}  Daily usage — just say 'mem update' in Kiro after any task.${NC}"
echo ""
