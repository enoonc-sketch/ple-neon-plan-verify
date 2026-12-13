#!/bin/bash
# Local dev run of the PLE harness with a FREE Gemini model.
# The submitted submission.yaml names google-cloud/gemini-4-neon (sponsored
# proxy only, no free-tier quota). This script stages a copy with the model
# swapped to a free local model and runs eval/run.py on it.
# Usage: bash run-local.sh [flash-lite|flash-lite-31] [task-id,...]
#   flash-lite    -> gemini/gemini-3.5-flash-lite (default, verified working)
#   flash-lite-31 -> gemini/gemini-3.1-flash-lite (cross-model check)
# The GEMINI_API_KEY is read from ~/.gemini_api_key at runtime and written
# only to a throwaway env file outside the repo. Never commit it.
set -euo pipefail
MODEL="${1:-flash-lite}"
TASKS="${2:-}"
case "$MODEL" in
  flash-lite)    API="gemini/gemini-3.5-flash-lite" ;;
  flash-lite-31) API="gemini/gemini-3.1-flash-lite" ;;
  *) echo "unknown model: $MODEL (use flash-lite or flash-lite-31)"; exit 1 ;;
esac
ROOT="$(cd "$(dirname "$0")" && pwd)"
KIT="${PLE_KIT:-$HOME/workspace/goals/goal-2/files/ple-agent-harness/kit-upstream}"
STAGE="$(mktemp -d /tmp/ple-stage-XXXXXX)"
cp -r "$ROOT/." "$STAGE/"
sed -i "s|^model_api: .*|model_api: $API|" "$STAGE/submission.yaml"
ENVFILE="$(mktemp /tmp/ple-local-env-XXXXXX)"
printf 'GEMINI_API_KEY=%s\n' "$(cat ~/.gemini_api_key)" > "$ENVFILE"
chmod 600 "$ENVFILE"
echo "staging dir: $STAGE"
echo "local model_api: $API"
echo "env file: $ENVFILE (throwaway, not in repo)"
cd "$KIT"
export PATH="$HOME/.local/bin:$PATH"
if [ -n "$TASKS" ]; then
  uv run python eval/run.py "$STAGE" --tasks "$TASKS" --env-file "$ENVFILE"
else
  uv run python eval/run.py "$STAGE" --env-file "$ENVFILE"
fi
