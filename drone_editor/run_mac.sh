#!/usr/bin/env bash
# DJI Air 3 一鍵自動剪輯與調色啟動腳本（專為 Mac Studio M4 設計）
# 用法：
#   bash drone_editor/run_mac.sh ~/Movies/Air3_Raw [風格] [音樂檔路徑]
# 範例：
#   bash drone_editor/run_mac.sh ~/Movies/Air3_Raw cinematic
#   bash drone_editor/run_mac.sh ~/Movies/Air3_Raw golden_hour ~/Music/bgm.mp3

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# 1. 啟用虛擬環境（若存在）
if [[ -f ".venv_drone/bin/activate" ]]; then
  # shellcheck disable=SC1091
  source ".venv_drone/bin/activate"
fi

INPUT_DIR="${1:-}"
STYLE="${2:-cinematic}"
MUSIC_FILE="${3:-}"

if [[ -z "$INPUT_DIR" ]]; then
  read -r -p "請拖曳或輸入 Air 3 原始影片資料夾路徑（例如 ~/Movies/Air3_Raw）： " INPUT_DIR
  # 去除拖曳資料夾時可能帶入的引號或尾端空白
  INPUT_DIR="${INPUT_DIR//\'/}"
  INPUT_DIR="${INPUT_DIR//\"/}"
  INPUT_DIR="$(echo "$INPUT_DIR" | xargs)"
fi

if [[ ! -e "$INPUT_DIR" ]]; then
  echo "[錯誤] 找不到路徑：$INPUT_DIR"
  exit 1
fi

# 2. 檢查 DJI Air 3 官方 D-Log M LUT 是否存在
LUT_PATH="$REPO_ROOT/drone_editor/luts/DJI_Air3_DLogM_to_Rec709.cube"
if [[ ! -f "$LUT_PATH" ]]; then
  echo "============================================================"
  echo "[提示] 尚未在以下位置偵測到 DJI Air 3 官方 D-Log M LUT："
  echo "       $LUT_PATH"
  echo "       將先使用內建近似還原曲線繼續執行。"
  echo "       （之後可至 DJI 官網下載官方 .cube 放入此路徑）"
  echo "============================================================"
fi

TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
OUTPUT_DIR="${HOME}/Movies/Air3_Exports"
mkdir -p "$OUTPUT_DIR"
OUTPUT_MP4="${OUTPUT_DIR}/Air3_${STYLE}_${TIMESTAMP}.mp4"
PREVIEW_IMG="${OUTPUT_DIR}/Air3_${STYLE}_${TIMESTAMP}_color_preview.jpg"

COMMON_ARGS=(
  --input "$INPUT_DIR"
  --output "$OUTPUT_MP4"
  --profile auto
  --style "$STYLE"
)

if [[ -n "$MUSIC_FILE" && -f "$MUSIC_FILE" ]]; then
  COMMON_ARGS+=(--music "$MUSIC_FILE")
fi

# 3. 先跑 Dry-Run + 調色前後對比預覽圖
echo ""
echo "[步驟 1/2] 正在進行 AI 挑片分析並產出調色對比預覽圖..."
python3 -m drone_editor.pipeline "${COMMON_ARGS[@]}" --dry-run --preview-lut

if [[ -f "$PREVIEW_IMG" ]]; then
  echo "[預覽] 已自動開啟調色前後對比圖（左原片 / 右調色後）：$PREVIEW_IMG"
  open "$PREVIEW_IMG" || true
fi

# 4. 確認後進行硬體加速輸出（全程不休眠）
echo ""
read -r -p "色調與挑片計畫滿意嗎？按 Enter 或輸入 y 開始 4K 硬體加速輸出（輸入 n 取消）： " CONFIRM
if [[ "${CONFIRM:-y}" =~ ^[Nn]$ ]]; then
  echo "已取消渲染。你可以修改 drone_editor/config.yaml 後再重跑。"
  exit 0
fi

echo ""
echo "[步驟 2/2] 開始使用 Apple VideoToolbox 硬體加速輸出成片（已防休眠）..."
caffeinate -dims python3 -m drone_editor.pipeline "${COMMON_ARGS[@]}"

echo ""
echo "============================================================"
echo "[完成] 成片已輸出至：$OUTPUT_MP4"
echo "============================================================"
open -R "$OUTPUT_MP4" || true
