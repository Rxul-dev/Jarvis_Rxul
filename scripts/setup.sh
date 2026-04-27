#!/usr/bin/env bash
# One-command installer for the local Jarvis assistant on macOS (Apple Silicon).
#
# Idempotent: re-running upgrades dependencies and re-pulls models. The script
# never touches the network outside the explicit Homebrew, npm, pip, and
# Ollama-pull steps. No telemetry, no analytics.

set -Eeuo pipefail

BOLD="$(tput bold || echo)"; RESET="$(tput sgr0 || echo)"
log()  { printf "%s==>%s %s\n" "$BOLD" "$RESET" "$*"; }
warn() { printf "%s!! %s%s\n" "$BOLD" "$*" "$RESET"; }
fail() { printf "xx %s\n" "$*" >&2; exit 1; }

# ---- 1. Apple Silicon check --------------------------------------------------
if [[ "$(uname -s)" != "Darwin" ]]; then
  fail "Jarvis is macOS-only. Detected: $(uname -s)"
fi
ARCH="$(uname -m)"
if [[ "$ARCH" != "arm64" ]]; then
  warn "Detected $ARCH — Jarvis is tuned for Apple Silicon (M1/M2/M3/M4)."
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# ---- 2. Homebrew + Ollama ----------------------------------------------------
if ! command -v brew >/dev/null 2>&1; then
  fail "Homebrew is required. Install from https://brew.sh and rerun."
fi

if ! command -v ollama >/dev/null 2>&1; then
  log "Installing Ollama via Homebrew"
  brew install ollama
fi

# Try background service first; if launchd quietly drops it, fall back to a
# nohup'd `ollama serve`. Either way we *wait* for /api/tags to respond before
# attempting any pulls.
OLLAMA_LOG="$HOME/Library/Logs/ollama-jarvis-setup.log"
mkdir -p "$(dirname "$OLLAMA_LOG")"

start_ollama() {
  if curl -fs http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
    return 0
  fi
  log "Starting Ollama daemon"
  brew services start ollama >/dev/null 2>&1 || true
  for _ in $(seq 1 20); do
    if curl -fs http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.5
  done
  warn "brew services didn't bring Ollama up — falling back to 'ollama serve'"
  nohup ollama serve >>"$OLLAMA_LOG" 2>&1 &
  for _ in $(seq 1 40); do
    if curl -fs http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.5
  done
  return 1
}

if ! start_ollama; then
  fail "Could not reach Ollama on http://127.0.0.1:11434 (see $OLLAMA_LOG)."
fi
log "Ollama daemon is responding on :11434"

# ---- 3. Pull baseline models -------------------------------------------------
#
# Defer model selection to backend.core.hardware — it inspects total RAM,
# CPU and SoC and picks the largest tier the host can serve without
# swapping. Users can still pin individual handles through environment
# variables (those win inside the python module too).
#
# We probe with the system Python because the project venv hasn't been
# created yet at this point in the script. The hardware module has only
# stdlib imports plus an optional psutil call (with a sysctl fallback),
# so it's safe to run on whatever Python is installed.
log "Auto-detecting Ollama model tier for this Mac"
if ! HW_ENV="$(/usr/bin/env python3 -m backend.core.hardware --format=shell 2>/dev/null)" \
   || [[ -z "$HW_ENV" ]]; then
  warn "Hardware probe failed — falling back to balanced 16 GB defaults."
  HW_ENV=$'JARVIS_PRIMARY_MODEL=llama3.2:3b\nJARVIS_SMART_MODEL=qwen2.5:7b\nJARVIS_JUDGE_MODEL=gemma3:1b\nJARVIS_EMBED_MODEL=nomic-embed-text\nJARVIS_TIER=balanced\nJARVIS_TOTAL_RAM_GB=16'
fi
# shellcheck disable=SC2046
export $(echo "$HW_ENV" | xargs)

# Per-handle env overrides take precedence over the auto-pick.
PRIMARY="${JARVIS_PRIMARY_MODEL}"
SMART="${JARVIS_SMART_MODEL}"
JUDGE="${JARVIS_JUDGE_MODEL}"
EMBED="${JARVIS_EMBED_MODEL}"

# Persist the recommendation so launch.sh and the FastAPI process pick the
# same models — without this, two parallel detections could disagree if the
# user is mid-installing more RAM (rare, but cheap to defend against).
APP_SUPPORT_EARLY="$HOME/Library/Application Support/Jarvis"
mkdir -p "$APP_SUPPORT_EARLY"
cat > "$APP_SUPPORT_EARLY/.env" <<EOF
JARVIS_TIER=$JARVIS_TIER
JARVIS_TOTAL_RAM_GB=$JARVIS_TOTAL_RAM_GB
JARVIS_PRIMARY_MODEL=$PRIMARY
JARVIS_SMART_MODEL=$SMART
JARVIS_JUDGE_MODEL=$JUDGE
JARVIS_EMBED_MODEL=$EMBED
EOF

log "Hardware tier: $JARVIS_TIER (${JARVIS_TOTAL_RAM_GB} GB RAM)"
log "  primary=$PRIMARY  smart=$SMART  judge=$JUDGE  embed=$EMBED"

for model in "$PRIMARY" "$SMART" "$JUDGE" "$EMBED"; do
  # de-duplicate (tiny/compact tiers reuse the same handle for primary+smart)
  case " $PULLED " in *" $model "*) continue ;; esac
  PULLED="${PULLED:-} $model"
  log "Pulling $model"
  if ! ollama pull "$model"; then
    warn "ollama pull $model failed; you can retry with: ollama pull $model"
  fi
done

# ---- 4. Pick a working Python (3.11–3.13) -----------------------------------
#
# macOS Tahoe + Homebrew's brand-new python@3.14 currently ships a pyexpat
# that references a symbol the system libexpat does not export, so even
# `pip --version` segfaults on a fresh install. We deliberately avoid 3.14
# until the bottle is rebuilt.
pick_python() {
  local candidates=(
    "${JARVIS_PYTHON:-}"
    "python3.13"
    "/opt/homebrew/bin/python3.13"
    "python3.12"
    "/opt/homebrew/bin/python3.12"
    "python3.11"
    "/opt/homebrew/bin/python3.11"
    "python3"
  )
  for c in "${candidates[@]}"; do
    [[ -z "$c" ]] && continue
    if command -v "$c" >/dev/null 2>&1; then
      # Reject 3.14 — it's broken on macOS Tahoe right now.
      ver="$("$c" -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null || echo "")"
      case "$ver" in
        3.11|3.12|3.13) command -v "$c"; return 0 ;;
        3.14) continue ;;
        3.10) command -v "$c"; return 0 ;;  # acceptable lower bound
      esac
    fi
  done
  return 1
}

if ! PY="$(pick_python)"; then
  log "No usable Python (3.10–3.13) found. Installing python@3.13 via Homebrew."
  brew install python@3.13
  PY="$(pick_python)" || fail "Could not locate a working Python after install."
fi
log "Using Python: $PY ($("$PY" --version 2>&1))"

# ---- 5. Project virtualenv ---------------------------------------------------
#
# macOS Tahoe (macOS 26) ships an older /usr/lib/libexpat.1.dylib whose
# symbol set predates Homebrew's freshly-built python@3.13/3.14. The first
# thing `python -m venv` does after extracting site-packages is run
# `ensurepip`, which imports `xml.parsers.expat`, which dlopens pyexpat,
# which fails to resolve `_XML_SetAllocTrackerActivationThreshold` against
# the system libexpat — so the entire venv creation aborts.
#
# We solve this in three layers:
#   1. Try the normal `python -m venv` (works on Sonoma/Sequoia).
#   2. If that fails, automatically fall back to `uv` (Astral). uv ships
#      statically-built python-build-standalone interpreters that do not
#      depend on the system libexpat at all.
#   3. If `uv` is missing, brew-install it and retry.
VENV="$ROOT/.venv"
VENV_PY="$VENV/bin/python"
VENV_LOG="$ROOT/.venv-create.log"

venv_is_healthy() {
  [[ -x "$VENV_PY" ]] && "$VENV_PY" -m pip --version >/dev/null 2>&1
}

create_venv_via_uv() {
  if ! command -v uv >/dev/null 2>&1; then
    log "Installing 'uv' (single-binary Python toolchain) via Homebrew"
    brew install uv
  fi
  rm -rf "$VENV"
  log "Creating virtualenv with uv (bundles its own CPython)"
  # --seed installs pip/setuptools/wheel into the venv so the rest of the
  # script can keep using `python -m pip` exactly as before.
  uv venv "$VENV" --python 3.13 --seed
}

if venv_is_healthy; then
  log "Reusing healthy virtualenv at $VENV"
else
  if [[ -e "$VENV" ]]; then
    warn "Existing venv at $VENV is broken — recreating."
    rm -rf "$VENV"
  fi
  log "Creating virtualenv at $VENV"
  if "$PY" -m venv "$VENV" >"$VENV_LOG" 2>&1; then
    : # success
  else
    echo "----- python -m venv stderr ($VENV_LOG) -----" >&2
    sed 's/^/    /' "$VENV_LOG" >&2 || true
    echo "----------------------------------------------" >&2
    warn "Standard venv creation failed (typical on macOS Tahoe + Homebrew Python)."
    create_venv_via_uv
  fi
  if ! venv_is_healthy; then
    warn "Venv has no working pip — recreating with uv."
    create_venv_via_uv
  fi
fi

if ! venv_is_healthy; then
  fail "Could not produce a working venv. See $VENV_LOG and try: brew install uv && uv venv $VENV --python 3.13 --seed"
fi

log "Upgrading pip toolchain inside the venv"
"$VENV_PY" -m pip install --upgrade pip wheel setuptools >/dev/null

log "Installing backend Python dependencies into the venv"
"$VENV_PY" -m pip install -r backend/requirements.txt

# ---- 6. CVE audit ------------------------------------------------------------
#
# We audit the *installed* venv (`pip-audit` with no `-r`) instead of the
# requirements file. With `-r`, pip-audit silently spawns a temporary venv
# and runs `ensurepip` inside it, which on macOS Tahoe crashes with
# SIGABRT through the same libexpat path that already bit us at the
# top-level venv. Auditing the existing site-packages bypasses that flow
# entirely and gives us the same coverage.
log "Running pip-audit against the installed venv (warnings only)"
"$VENV_PY" -m pip_audit --vulnerability-service osv || \
  warn "pip-audit reported issues — review above before running in production."

# ---- 7. Whisper warm-up ------------------------------------------------------
# `base` is the multilingual checkpoint (English + Spanish + ~98 others).
# The user can override with JARVIS_WHISPER_MODEL=base.en for a tiny speed
# bump on English-only hosts.
WHISPER_MODEL_NAME="${JARVIS_WHISPER_MODEL:-base}"
log "Warming up faster-whisper ($WHISPER_MODEL_NAME, multilingual)"
JARVIS_REQUIRE_AUTH_TOKEN=false "$VENV_PY" - <<PY
from faster_whisper import WhisperModel
WhisperModel("$WHISPER_MODEL_NAME", device="auto", compute_type="int8")
print("whisper ready")
PY

# ---- 8. Frontend -------------------------------------------------------------
if ! command -v npm >/dev/null 2>&1; then
  log "Installing Node.js via Homebrew (npm was not found)"
  brew install node
fi
if ! command -v npm >/dev/null 2>&1; then
  fail "npm still not found after 'brew install node'. Install Node.js manually and rerun."
fi
log "Installing frontend npm dependencies"
( cd frontend && npm install --no-fund --audit=false )
log "Running npm audit (informational)"
( cd frontend && npm audit --omit=dev || true )

# ---- 9. State directories ---------------------------------------------------
APP_SUPPORT="$HOME/Library/Application Support/Jarvis"
mkdir -p "$APP_SUPPORT/logs" "$APP_SUPPORT/chroma" "$APP_SUPPORT/whisper" "$APP_SUPPORT/tts_cache"
log "Created $APP_SUPPORT"

# ---- 10. Generate auth token in Keychain ------------------------------------
log "Provisioning Keychain bearer token"
( cd "$ROOT" && "$VENV_PY" -m backend.scripts.print_token > /dev/null )

# ---- 11. macOS Application Firewall -----------------------------------------
SOCKETFW="/usr/libexec/ApplicationFirewall/socketfilterfw"
if [[ -x "$SOCKETFW" ]]; then
  log "Adding firewall rule (loopback only) — may prompt for sudo"
  sudo "$SOCKETFW" --add "$VENV_PY" >/dev/null 2>&1 || true
  sudo "$SOCKETFW" --block "$VENV_PY" >/dev/null 2>&1 || true
fi

# ---- 12. LaunchAgent (optional) ---------------------------------------------
PLIST="$HOME/Library/LaunchAgents/com.jarvis.local.plist"
if [[ "${JARVIS_REGISTER_LAUNCH_AGENT:-0}" == "1" ]]; then
  log "Writing LaunchAgent to $PLIST"
  cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.jarvis.local</string>
  <key>ProgramArguments</key>
  <array>
    <string>$VENV_PY</string>
    <string>-m</string><string>uvicorn</string>
    <string>backend.main:app</string>
    <string>--host</string><string>127.0.0.1</string>
    <string>--port</string><string>8000</string>
  </array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>KeepAlive</key><true/>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$APP_SUPPORT/logs/uvicorn.out.log</string>
  <key>StandardErrorPath</key><string>$APP_SUPPORT/logs/uvicorn.err.log</string>
</dict></plist>
EOF
  launchctl unload "$PLIST" >/dev/null 2>&1 || true
  launchctl load "$PLIST"
fi

cat <<EOF

$BOLD==> Jarvis ready$RESET

  Backend Python: $VENV_PY
  Backend deps:   ok
  Ollama:         online (http://127.0.0.1:11434)
  Tier:           $JARVIS_TIER (${JARVIS_TOTAL_RAM_GB} GB RAM)
  Models:         primary=$PRIMARY  smart=$SMART  judge=$JUDGE  embed=$EMBED
  Languages:      English + Español (auto-detect)

Next:
  ./scripts/launch.sh           # start backend + holographic HUD
  $VENV_PY -m backend.scripts.print_token   # show your bearer token

EOF
