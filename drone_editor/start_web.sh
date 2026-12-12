#!/usr/bin/env bash
# 一鍵啟動 DJI Air 3 拖曳剪輯調色網頁工作站（Mac Studio M4）
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [[ -f ".venv_drone/bin/activate" ]]; then
  # shellcheck disable=SC1091
  source ".venv_drone/bin/activate"
fi

# 若尚未安裝 FastAPI / Uvicorn，自動補裝
if ! python3 -c "import fastapi, uvicorn; import python_multipart" 2>/dev/null; then
  echo "[安裝] 正在補裝網頁伺服器套件（fastapi, uvicorn, python-multipart）..."
  pip install -q fastapi uvicorn python-multipart
fi

PORT="${PORT:-8787}"
URL="http://127.0.0.1:${PORT}"

echo "============================================================"
echo "🎬 DJI Air 3 拖曳剪輯調色工作站啟動中..."
echo "   網頁網址：$URL"
echo "   （按 Ctrl+C 可關閉伺服器）"
echo "============================================================"

# 延遲 1.5 秒後自動用 Mac 預設瀏覽器打開
(sleep 1.5 && open "$URL" 2>/dev/null || true) &

exec python3 -m uvicorn drone_editor.web_app:app --host 127.0.0.1 --port "$PORT"
