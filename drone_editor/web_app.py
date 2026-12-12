#!/usr/bin/env python3
"""DJI Air 3 本機拖曳剪輯調色網頁後端（FastAPI）。

在 Mac Studio 本機啟動後，於瀏覽器拖曳 Air 3 影片即可自動執行：
  上傳/讀取素材 -> OpenCV + MLX-VLM 挑片 -> 調色對比預覽 -> VideoToolbox 4K 輸出。
"""

from __future__ import annotations

import json
import os
import platform
import queue
import shutil
import subprocess
import sys
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from .color_grader import resolve_lut_path
from .pipeline import DEFAULT_CONFIG, PACKAGE_DIR, load_config

REPO_ROOT = PACKAGE_DIR.parent
STATIC_DIR = PACKAGE_DIR / "static"
EXPORT_ROOT = Path.home() / "Movies" / "Air3_Exports"
UPLOAD_ROOT = EXPORT_ROOT / "_web_uploads"
EXPORT_ROOT.mkdir(parents=True, exist_ok=True)
UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)

ALLOWED_VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv"}
ALLOWED_AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac"}


@dataclass
class JobState:
    job_id: str
    created_at: str
    status: str = "queued"  # queued | running | completed | failed
    stage: str = "排隊等待中"
    progress: int = 5
    input_files: List[str] = field(default_factory=list)
    input_dir: str = ""
    music_file: Optional[str] = None
    style: str = "cinematic"
    profile: str = "auto"
    aspect_ratio: str = "9:16"
    pacing_mode: str = "hook_short"
    title_text: str = ""
    subtitle_text: str = ""
    target_duration: int = 45
    use_ai: bool = True
    output_mp4: str = ""
    output_vertical_mp4: str = ""
    preview_img: str = ""
    plan_json: str = ""
    social_json: str = ""
    cleanup_uploads: bool = False
    logs: List[str] = field(default_factory=list)
    error: str = ""

    def to_public_dict(self) -> dict:
        data = asdict(self)
        data["has_preview"] = bool(self.preview_img and Path(self.preview_img).is_file())
        data["has_output"] = bool(self.output_mp4 and Path(self.output_mp4).is_file())
        data["has_vertical_output"] = bool(
            self.output_vertical_mp4 and Path(self.output_vertical_mp4).is_file()
        )
        data["has_plan"] = bool(self.plan_json and Path(self.plan_json).is_file())
        social_copy = None
        if self.social_json and Path(self.social_json).is_file():
            try:
                social_copy = json.loads(Path(self.social_json).read_text(encoding="utf-8"))
            except Exception:
                social_copy = None
        data["social_copy"] = social_copy
        return data


JOBS: Dict[str, JobState] = {}
JOB_ORDER: List[str] = []
JOB_QUEUE: "queue.Queue[str]" = queue.Queue()


def _infer_stage_and_progress(line: str, cur_stage: str, cur_prog: int) -> tuple[str, int]:
    """根據 pipeline.py 的終端輸出自動更新進度條與階段。"""
    if "[掃描]" in line:
        return "掃描與 OpenCV 運鏡分析", max(cur_prog, 18)
    if "分析：" in line:
        return "分析原始空拍畫面與構圖重心", min(42, max(cur_prog + 4, 24))
    if "[AI 挑片]" in line:
        return "本機 MLX-VLM AI 視覺挑片", max(cur_prog, 50)
    if "[音樂卡點]" in line:
        return "分析背景音樂節拍卡點", max(cur_prog, 60)
    if "[文案]" in line:
        return "已生成短影音標題與貼文文案", max(cur_prog, 65)
    if "[計畫]" in line:
        return "建立剪輯時間軸計畫", max(cur_prog, 68)
    if "[預覽]" in line:
        return "已產出調色前後對比圖", max(cur_prog, 74)
    if "[渲染]" in line and "開始" in line:
        return "Apple VideoToolbox 硬體渲染中", max(cur_prog, 80)
    if "[完成]" in line:
        return "渲染完成！", 100
    return cur_stage, cur_prog


def _worker_loop() -> None:
    """單工背景排程：確保同一時間只跑一個 GPU/MLX 任務，避免記憶體互搶。"""
    while True:
        job_id = JOB_QUEUE.get()
        job = JOBS.get(job_id)
        if job is None:
            JOB_QUEUE.task_done()
            continue

        job.status = "running"
        job.stage = "啟動剪輯管線..."
        job.progress = 12
        job.logs.append(f"[{datetime.now().strftime('%H:%M:%S')}] 開始執行任務 {job.job_id}")

        cmd = [
            sys.executable,
            "-u",
            "-m",
            "drone_editor.pipeline",
            "--input", job.input_dir,
            "--output", job.output_mp4,
            "--profile", job.profile,
            "--style", job.style,
            "--aspect", job.aspect_ratio,
            "--pacing", job.pacing_mode,
            "--target-duration", str(job.target_duration),
            "--preview-lut",
        ]
        if job.title_text.strip():
            cmd.extend(["--title", job.title_text.strip()])
        if job.subtitle_text.strip():
            cmd.extend(["--subtitle", job.subtitle_text.strip()])
        if not job.use_ai:
            cmd.append("--no-ai")
        if job.music_file:
            cmd.extend(["--music", job.music_file])

        # macOS 下自動包一層 caffeinate 防止渲染中途休眠
        if platform.system() == "Darwin" and shutil.which("caffeinate"):
            cmd = ["caffeinate", "-dims", *cmd]

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(REPO_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env,
            )
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.rstrip()
                if not line:
                    continue
                job.logs.append(line)
                if len(job.logs) > 400:
                    job.logs = job.logs[-400:]
                job.stage, job.progress = _infer_stage_and_progress(
                    line, job.stage, job.progress
                )

            rc = proc.wait()
            if rc == 0 and Path(job.output_mp4).is_file():
                job.status = "completed"
                job.stage = "全部完成！可直接在下方預覽或開啟檔案"
                job.progress = 100
            else:
                job.status = "failed"
                job.stage = "執行失敗，請查看下方日誌"
                job.error = f"管線結束碼：{rc}"
        except Exception as exc:
            job.status = "failed"
            job.stage = "執行發生例外錯誤"
            job.error = str(exc)
            job.logs.append(f"[例外] {exc}")
        finally:
            if job.cleanup_uploads and job.input_dir.startswith(str(UPLOAD_ROOT)):
                shutil.rmtree(job.input_dir, ignore_errors=True)
            JOB_QUEUE.task_done()


_worker_thread = threading.Thread(target=_worker_loop, daemon=True)
_worker_thread.start()

app = FastAPI(title="DJI Air 3 自動剪輯與調色工作站")
if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _sanitize_filename(name: str) -> str:
    safe = Path(name or "clip.mp4").name
    return safe.replace("/", "_").replace("\\", "_")


@app.get("/", response_class=HTMLResponse)
def index():
    index_file = STATIC_DIR / "index.html"
    if not index_file.is_file():
        raise HTTPException(status_code=404, detail="找不到 static/index.html")
    return HTMLResponse(index_file.read_text(encoding="utf-8"))


@app.get("/api/system")
def system_info():
    cfg = load_config(DEFAULT_CONFIG)
    luts_cfg = cfg.get("luts", {})
    dlog_lut = resolve_lut_path(luts_cfg.get("dlog_m_to_rec709", ""), PACKAGE_DIR)
    return {
        "os": platform.system(),
        "machine": platform.machine(),
        "has_ffmpeg": bool(shutil.which("ffmpeg")),
        "has_dlog_lut": dlog_lut is not None,
        "dlog_lut_expected": str(PACKAGE_DIR / "luts" / "DJI_Air3_DLogM_to_Rec709.cube"),
        "export_dir": str(EXPORT_ROOT),
        "default_model": cfg.get("ai_curator", {}).get(
            "model", "mlx-community/Qwen2.5-VL-7B-Instruct-4bit"
        ),
    }


@app.post("/api/jobs/upload")
async def create_job_from_upload(
    files: List[UploadFile] = File(...),
    music: Optional[UploadFile] = File(default=None),
    style: str = Form(default="cinematic"),
    profile: str = Form(default="auto"),
    aspect_ratio: str = Form(default="9:16"),
    pacing_mode: str = Form(default="hook_short"),
    title_text: str = Form(default=""),
    subtitle_text: str = Form(default=""),
    target_duration: int = Form(default=45),
    use_ai: bool = Form(default=True),
    cleanup_uploads: bool = Form(default=True),
):
    """接收網頁拖曳上傳的空拍機影片（串流寫入硬碟不爆記憶體），並立刻排入自動剪輯任務。"""
    if not files:
        raise HTTPException(status_code=400, detail="請至少拖曳一支影片檔案")

    job_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    job_upload_dir = UPLOAD_ROOT / job_id
    job_upload_dir.mkdir(parents=True, exist_ok=True)

    saved_videos: List[str] = []
    for f in files:
        fname = _sanitize_filename(f.filename or "")
        ext = Path(fname).suffix.lower()
        if ext not in ALLOWED_VIDEO_EXTS:
            continue
        dest = job_upload_dir / fname
        # 分塊串流寫入，支援數 GB 4K 原始檔而不佔用大量 RAM
        with open(dest, "wb") as out_f:
            while True:
                chunk = await f.read(1024 * 1024 * 4)  # 4MB chunk
                if not chunk:
                    break
                out_f.write(chunk)
        saved_videos.append(fname)

    if not saved_videos:
        shutil.rmtree(job_upload_dir, ignore_errors=True)
        raise HTTPException(
            status_code=400,
            detail="未偵測到支援的影片格式（支援 .mp4 / .mov / .m4v / .mkv）",
        )

    music_saved_path: Optional[str] = None
    if music is not None and music.filename:
        mname = _sanitize_filename(music.filename)
        if Path(mname).suffix.lower() in ALLOWED_AUDIO_EXTS:
            mdest = job_upload_dir / f"bgm_{mname}"
            with open(mdest, "wb") as mf:
                while True:
                    chunk = await music.read(1024 * 1024)
                    if not chunk:
                        break
                    mf.write(chunk)
            music_saved_path = str(mdest)

    out_stem = f"Air3_{style}_{job_id}"
    output_mp4 = EXPORT_ROOT / f"{out_stem}.mp4"
    output_vertical_mp4 = (
        EXPORT_ROOT / f"{out_stem}_9x16.mp4" if aspect_ratio == "both" else None
    )
    preview_img = EXPORT_ROOT / f"{out_stem}_color_preview.jpg"
    plan_json = EXPORT_ROOT / f"{out_stem}.plan.json"
    social_json = EXPORT_ROOT / f"{out_stem}.social.json"

    job = JobState(
        job_id=job_id,
        created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        input_files=saved_videos,
        input_dir=str(job_upload_dir),
        music_file=music_saved_path,
        style=style,
        profile=profile,
        aspect_ratio=aspect_ratio,
        pacing_mode=pacing_mode,
        title_text=title_text,
        subtitle_text=subtitle_text,
        target_duration=max(10, min(180, target_duration)),
        use_ai=use_ai,
        output_mp4=str(output_mp4),
        output_vertical_mp4=str(output_vertical_mp4) if output_vertical_mp4 else "",
        preview_img=str(preview_img),
        plan_json=str(plan_json),
        social_json=str(social_json),
        cleanup_uploads=cleanup_uploads,
    )
    JOBS[job_id] = job
    JOB_ORDER.insert(0, job_id)
    JOB_QUEUE.put(job_id)

    return job.to_public_dict()


@app.post("/api/jobs/local-path")
def create_job_from_local_path(
    folder_path: str = Form(...),
    music_path: str = Form(default=""),
    style: str = Form(default="cinematic"),
    profile: str = Form(default="auto"),
    aspect_ratio: str = Form(default="9:16"),
    pacing_mode: str = Form(default="hook_short"),
    title_text: str = Form(default=""),
    subtitle_text: str = Form(default=""),
    target_duration: int = Form(default=45),
    use_ai: bool = Form(default=True),
):
    """直接指定本機資料夾路徑（免複製大檔，0 秒開始執行）。"""
    clean_path = folder_path.strip().strip("'\"")
    p = Path(clean_path).expanduser().resolve()
    if not p.exists():
        raise HTTPException(status_code=400, detail=f"找不到本機路徑：{p}")

    mpath: Optional[str] = None
    if music_path.strip():
        mp = Path(music_path.strip().strip("'\"")).expanduser().resolve()
        if mp.is_file():
            mpath = str(mp)

    job_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    out_stem = f"Air3_{style}_{job_id}"
    output_mp4 = EXPORT_ROOT / f"{out_stem}.mp4"
    output_vertical_mp4 = (
        EXPORT_ROOT / f"{out_stem}_9x16.mp4" if aspect_ratio == "both" else None
    )
    preview_img = EXPORT_ROOT / f"{out_stem}_color_preview.jpg"
    plan_json = EXPORT_ROOT / f"{out_stem}.plan.json"
    social_json = EXPORT_ROOT / f"{out_stem}.social.json"

    job = JobState(
        job_id=job_id,
        created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        input_files=[p.name],
        input_dir=str(p),
        music_file=mpath,
        style=style,
        profile=profile,
        aspect_ratio=aspect_ratio,
        pacing_mode=pacing_mode,
        title_text=title_text,
        subtitle_text=subtitle_text,
        target_duration=max(10, min(180, target_duration)),
        use_ai=use_ai,
        output_mp4=str(output_mp4),
        output_vertical_mp4=str(output_vertical_mp4) if output_vertical_mp4 else "",
        preview_img=str(preview_img),
        plan_json=str(plan_json),
        social_json=str(social_json),
        cleanup_uploads=False,
    )
    JOBS[job_id] = job
    JOB_ORDER.insert(0, job_id)
    JOB_QUEUE.put(job_id)

    return job.to_public_dict()


@app.get("/api/jobs")
def list_jobs():
    return [JOBS[jid].to_public_dict() for jid in JOB_ORDER[:20]]


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="找不到該任務")
    return job.to_public_dict()


@app.get("/api/jobs/{job_id}/preview")
def get_job_preview(job_id: str):
    job = JOBS.get(job_id)
    if job is None or not Path(job.preview_img).is_file():
        raise HTTPException(status_code=404, detail="尚未產出調色預覽圖")
    return FileResponse(job.preview_img, media_type="image/jpeg")


@app.get("/api/jobs/{job_id}/video")
def get_job_video(job_id: str):
    job = JOBS.get(job_id)
    if job is None or not Path(job.output_mp4).is_file():
        raise HTTPException(status_code=404, detail="尚未產出成片")
    return FileResponse(
        job.output_mp4,
        media_type="video/mp4",
        filename=Path(job.output_mp4).name,
    )


@app.get("/api/jobs/{job_id}/video-vertical")
def get_job_video_vertical(job_id: str):
    job = JOBS.get(job_id)
    if job is None or not job.output_vertical_mp4 or not Path(job.output_vertical_mp4).is_file():
        raise HTTPException(status_code=404, detail="尚未產出 9:16 豎屏成片")
    return FileResponse(
        job.output_vertical_mp4,
        media_type="video/mp4",
        filename=Path(job.output_vertical_mp4).name,
    )


@app.post("/api/jobs/{job_id}/reveal")
def reveal_in_finder(job_id: str):
    """在 macOS Finder 直接開啟成品檔案所在位置。"""
    job = JOBS.get(job_id)
    if job is None or not Path(job.output_mp4).is_file():
        raise HTTPException(status_code=404, detail="找不到成品檔案")
    if platform.system() == "Darwin":
        subprocess.Popen(["open", "-R", job.output_mp4])
        return {"ok": True, "path": job.output_mp4}
    return {"ok": False, "message": "僅支援在 macOS 開啟 Finder", "path": job.output_mp4}
