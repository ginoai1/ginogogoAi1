# DJI Air 3 自動剪輯與調色工具（路線 A）

專為 **Mac Studio M4（64GB / 1TB）＋ DJI Air 3** 設計的一鍵出片管線：
- **零大型中間檔**：不轉 ProRes，直接抽樣分析並從原始檔硬體渲染，保護 1TB SSD。
- **本機 AI 視覺挑片**：使用 Apple Silicon 原生 `mlx-vlm`（Qwen2.5-VL）自動評分構圖與光線，並依「開場大景 → 中段推進 → 高潮揭露」排序。
- **DJI Air 3 專屬調色**：支援 **10-bit D-Log M**（套官方 `.cube` LUT 或內建近似曲線）、**HLG**、**Normal**，搭配三種內建風格（`cinematic` / `natural_vivid` / `golden_hour`）與自動曝光微調。
- **硬體加速輸出**：macOS 自動啟用 `hevc_videotoolbox`（10-bit `hvc1`），4K 60fps 輸出極快且可直接傳到 iPhone / Mac QuickTime 播放。

---

## 1. Mac Studio 一次安裝步驟

```bash
# 1) 安裝 FFmpeg（含 Apple VideoToolbox 硬體加速）
brew install ffmpeg

# 2) 建立獨立 Python 虛擬環境並安裝依賴
cd /path/to/ginogogoAi1
python3 -m venv .venv_drone
source .venv_drone/bin/activate
pip install -r drone_editor/requirements.txt

# 3) 安裝 Apple Silicon 本機 AI 視覺挑片引擎（推薦）
pip install mlx-vlm
```

### （強烈建議）放入 DJI Air 3 官方 D-Log M LUT
到 DJI 官網 Air 3 下載專區下載 `DJI Air 3 D-Log M to Rec.709 LUT`，將 `.cube` 檔放到：
```
drone_editor/luts/DJI_Air3_DLogM_to_Rec709.cube
```

---

## 2. 快速開始

### 一鍵全自動剪輯＋電影感調色（D-Log M）
```bash
python3 -m drone_editor.pipeline \
  --input ~/Movies/Air3_Raw \
  --output ~/Movies/Air3_Cinematic.mp4 \
  --profile dlog_m \
  --style cinematic
```

### 加入背景音樂自動卡點 ＋ 產出「調色前後對比圖」
```bash
python3 -m drone_editor.pipeline \
  --input ~/Movies/Air3_Raw \
  --output ~/Movies/Air3_MusicEdit.mp4 \
  --music ~/Music/bgm.mp3 \
  --preview-lut
```

### 只先挑片與看調色對比（不花時間渲染整支片）
```bash
python3 -m drone_editor.pipeline \
  --input ~/Movies/Air3_Raw \
  --output ~/Movies/Air3_Test.mp4 \
  --dry-run \
  --preview-lut
```

### 常用參數
- `--profile`：`dlog_m` / `hlg` / `normal` / `auto`
- `--style`：`cinematic`（電影冷暖） / `natural_vivid`（自然通透） / `golden_hour`（夕陽暖金） / `none`
- `--target-duration 60`：設定目標成片秒數（預設 45 秒）
- `--no-ai`：不載入 MLX 視覺模型，改用純 OpenCV 技術分極速挑片

---

## 3. 64GB Mac Studio 進階調優

可在 `drone_editor/config.yaml` 調整：
- 日常快速挑片：`ai_curator.model` 用預設 `mlx-community/Qwen2.5-VL-7B-Instruct-4bit`（約佔 5GB RAM，極速）。
- 追求最高審美準度：改為 `mlx-community/Qwen2.5-VL-32B-Instruct-4bit`（約佔 19GB RAM，64GB 機型輕鬆駕馭）。
