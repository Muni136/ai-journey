#!/bin/bash
# onboard.sh — First-time setup for a new developer joining the team memory system.
#
# Usage:
#   bash ~/.ai-memory-vault/bin/onboard.sh

set -e

VAULT="$HOME/.ai-memory-vault"
PYTHON="/opt/homebrew/bin/python3"
if ! command -v "$PYTHON" &>/dev/null; then
    PYTHON="python3"
fi

echo ""
echo "═══════════════════════════════════════════════════════════"
echo "  Kiro Team Memory — Developer Onboarding"
echo "═══════════════════════════════════════════════════════════"
echo ""

# ── Prerequisites ─────────────────────────────────────────────────────────────
echo "▶ Checking prerequisites..."

if ! command -v "$PYTHON" &>/dev/null; then
    echo "  ✗ python3 not found. Install via: brew install python"
    exit 1
fi
echo "  ✓ python3: $($PYTHON --version)"

if ! aws sts get-caller-identity > /dev/null 2>&1; then
    echo "  ✗ AWS creds not active. Run: aws sso login"
    exit 1
fi
ACCOUNT=$(aws sts get-caller-identity --query Account --output text 2>/dev/null)
echo "  ✓ AWS creds active (account: $ACCOUNT)"

mkdir -p "$VAULT/bin" "$VAULT/chroma" "$VAULT/specs"
echo "  ✓ Vault directories ready"

# ── Option 1: Local MiniLM embeddings ────────────────────────────────────────
echo ""
echo "───────────────────────────────────────────────────────────"
echo "  OPTION 1 — Local embedding model (all-MiniLM-L6-v2)"
echo ""
echo "  Without: queries use DDB native SearchVectors API"
echo "           → costs ~\$0.10-0.20/month per developer at normal usage"
echo "           → requires AWS connection for every search"
echo ""
echo "  With:    embeddings run locally on your machine (~100MB model, CPU)"
echo "           → zero embedding cost, works offline"
echo "           → one-time ~2 min download, then instant forever"
echo "───────────────────────────────────────────────────────────"
read -p "  Install local MiniLM model to save on embedding costs? [Y/n] " USE_MINILLM
USE_MINILLM="${USE_MINILLM:-Y}"

if [[ "$USE_MINILLM" =~ ^[Yy] ]]; then
    echo ""
    echo "  Installing sentence-transformers and downloading model..."
    $PYTHON -m pip install --quiet --break-system-packages \
        "boto3>=1.43.68" \
        "sentence-transformers>=2.2.0" \
        "chromadb>=0.4.0" \
        2>&1 | grep -E "Successfully|already|ERROR" || true

    $PYTHON -c "
from sentence_transformers import SentenceTransformer
model = SentenceTransformer('all-MiniLM-L6-v2')
_ = model.encode('warmup', normalize_embeddings=True)
print('  ✓ MiniLM model downloaded and cached (~100MB)')
" 2>&1 | grep -v "Warning\|unauthenticated\|HF_TOKEN\|Loading\|it/s\|Batches"
    HAVE_MINILLM=true
else
    echo "  ⚠ Skipped — searches will use DDB native SearchVectors (VSU cost applies)"
    $PYTHON -m pip install --quiet --break-system-packages \
        "boto3>=1.43.68" \
        2>&1 | grep -E "Successfully|already|ERROR" || true
    HAVE_MINILLM=false
fi

# ── Option 2: Local ChromaDB ──────────────────────────────────────────────────
echo ""
echo "───────────────────────────────────────────────────────────"
echo "  OPTION 2 — Local ChromaDB vector store"
echo ""
echo "  Without: all semantic searches go to DDB native SearchVectors"
echo "           → VSU cost per query, requires AWS connection"
echo "           → team knowledge available but no private memory"
echo ""
echo "  With:    full local vector store (public + your private rows)"
echo "           → all daily queries free and offline-capable"
echo "           → delta pulled from team DDB at each session start"
echo "           → private rows never leave your machine"
echo "───────────────────────────────────────────────────────────"
read -p "  Set up local ChromaDB to save on query costs? [Y/n] " USE_CHROMA
USE_CHROMA="${USE_CHROMA:-Y}"

if [[ "$USE_CHROMA" =~ ^[Yy] ]]; then
    if [[ "$HAVE_MINILLM" != "true" ]]; then
        echo "  ⚠ ChromaDB works best with MiniLM — installing sentence-transformers..."
        $PYTHON -m pip install --quiet --break-system-packages \
            "sentence-transformers>=2.2.0" "chromadb>=0.4.0" \
            2>&1 | grep -E "Successfully|already|ERROR" || true
    fi

    echo ""
    echo "  Pulling all public team knowledge from DDB (first full pull)..."
    rm -f "$VAULT/.last_ddb_pull"  # reset marker for full first pull
    $PYTHON "$VAULT/bin/ddb_sync.py" pull 2>&1 | grep -v "Warning\|unauthenticated\|HF_TOKEN\|Loading\|it/s"

    echo ""
    echo "  Warming local ChromaDB..."
    $PYTHON "$VAULT/bin/rag_sync.py" sync     2>&1 | grep -v "Warning\|unauthenticated\|HF_TOKEN\|Loading\|it/s"
    $PYTHON "$VAULT/bin/rag_sync.py" summarize 2>&1 | grep -v "Warning\|unauthenticated\|HF_TOKEN\|Loading\|it/s"

    HAVE_CHROMA=true
    echo "  ✓ ChromaDB warmed — daily queries now free and offline-capable"
else
    echo "  ⚠ Skipped — all searches will use DDB native SearchVectors"
    HAVE_CHROMA=false
fi

# ── Option 3: Auto delta pull at session start ────────────────────────────────
if [[ "$HAVE_CHROMA" == "true" ]]; then
    echo ""
    echo "───────────────────────────────────────────────────────────"
    echo "  OPTION 3 — Auto delta pull at session start"
    echo ""
    echo "  Pulls only new/updated rows from team DDB each session"
    echo "  (incremental — only rows newer than last pull, not full scan)"
    echo "  → keeps your local ChromaDB in sync with teammates' saves"
    echo "  → adds ~1-2s to session start, near-zero DDB cost"
    echo "───────────────────────────────────────────────────────────"
    read -p "  Enable auto delta pull at session start? [Y/n] " USE_DELTA
    USE_DELTA="${USE_DELTA:-Y}"

    if [[ "$USE_DELTA" =~ ^[Yy] ]]; then
        # Write a marker file that session-start checks
        echo "enabled" > "$VAULT/.auto_delta_pull"
        echo "  ✓ Auto delta pull enabled"
        echo "    Add this to your Kiro steering session start:"
        echo "    python3 ~/.ai-memory-vault/bin/ddb_sync.py pull 2>/dev/null || true"
    else
        rm -f "$VAULT/.auto_delta_pull"
        echo "  ⚠ Skipped — run manually: python3 ~/.ai-memory-vault/bin/ddb_sync.py pull"
    fi
fi

# ── Log onboarding ────────────────────────────────────────────────────────────
DEVELOPER=$(whoami)
SETUP_TYPE="ddb-only"
[[ "$HAVE_MINILLM" == "true" && "$HAVE_CHROMA" == "true" ]] && SETUP_TYPE="ddb-native"
[[ "$HAVE_MINILLM" == "true" && "$HAVE_CHROMA" != "true" ]] && SETUP_TYPE="full-local"

$PYTHON "$VAULT/bin/savings-tracker.py" log-onboarding \
    --developer "$DEVELOPER" \
    --setup-type "$SETUP_TYPE" \
    2>/dev/null || true

# ── Summary ───────────────────────────────────────────────────────────────────
echo ""
echo "═══════════════════════════════════════════════════════════"
echo "  ✅ Onboarding complete for: $DEVELOPER"
echo ""
echo "  Your setup:"
printf "    Local MiniLM embeddings:  %s\n" "$( [[ "$HAVE_MINILLM" == "true" ]] && echo "✓ enabled (free, offline)" || echo "✗ skipped (VSU cost applies)" )"
printf "    Local ChromaDB:           %s\n" "$( [[ "$HAVE_CHROMA"  == "true" ]] && echo "✓ enabled (free, offline)" || echo "✗ skipped (DDB queries only)" )"
printf "    Auto delta pull:          %s\n" "$( [[ -f "$VAULT/.auto_delta_pull" ]] && echo "✓ enabled" || echo "✗ skipped" )"
echo ""
echo "  Test your setup:"
echo "    python3 ~/.ai-memory-vault/bin/rag_sync.py query \"your question\""
echo "    python3 ~/.ai-memory-vault/bin/ddb_sync.py bench \"your question\""
echo "═══════════════════════════════════════════════════════════"
echo ""
