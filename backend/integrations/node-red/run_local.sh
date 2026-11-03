#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/../../.." && pwd)"
cd "$ROOT_DIR"
ENV_FILE="backend/env/.env.dev"
if [[ ! -f "$ENV_FILE" ]]; then
  echo "缺少 $ENV_FILE；请先完成本地运行环境配置" >&2
  exit 1
fi
set -a
# shellcheck disable=SC1091
. "$ENV_FILE"
set +a

USER_DIR="${NODERED_USER_DIR:-/tmp/bozhong-node-red}"
mkdir -p "$USER_DIR"
USER_DIR="$USER_DIR" python - <<'PY'
import json
import os
from pathlib import Path

root = Path.cwd()
out = []
for path in (
    root / "backend/integrations/node-red/aps_production_sync_flow.json",
    root / "backend/integrations/node-red/k3cloud_to_aps_sequential_flow.json",
):
    out.extend(json.loads(path.read_text(encoding="utf-8")))
Path(os.environ["USER_DIR"], "flows.json").write_text(
    json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
)
PY

python backend/integrations/node-red/k3cloud_source_adapter.py &
ADAPTER_PID=$!
trap 'kill "$ADAPTER_PID" 2>/dev/null || true' EXIT INT TERM
node-red --userDir "$USER_DIR" --port "${NODERED_PORT:-1880}" "$USER_DIR/flows.json"
