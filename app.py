import os
import shutil
import subprocess
import tempfile
from pathlib import Path
import requests
from fastapi import FastAPI, BackgroundTasks, Query
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

SUPABASE_URL = os.environ["SUPABASE_URL"].rstrip("/")
SUPABASE_KEY = os.environ["SUPABASE_SERVICE_KEY"]
BUCKET = "stems"


def sb_headers():
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
    }


def get_job(video_id: str):
    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/stem_jobs?video_id=eq.{video_id}&select=*",
        headers=sb_headers(),
        timeout=15,
    )
    rows = r.json() if r.ok else []
    return rows[0] if rows else None


def upsert_job(video_id: str, status: str, urls=None, error_msg=None):
    payload = {
        "video_id": video_id,
        "status": status,
        "urls": urls,
        "error_msg": error_msg,
        "updated_at": "now()",
    }
    headers = {
        **sb_headers(),
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates",
    }
    requests.post(
        f"{SUPABASE_URL}/rest/v1/stem_jobs",
        headers=headers,
        json=payload,
        timeout=15,
    )


def upload_mp3(video_id: str, stem_name: str, file_path: Path) -> str:
    object_path = f"{video_id}/{stem_name}.mp3"
    upload_url = f"{SUPABASE_URL}/storage/v1/object/{BUCKET}/{object_path}"
    headers = {
        **sb_headers(),
        "Content-Type": "audio/mpeg",
        "x-upsert": "true",
    }
    with open(file_path, "rb") as f:
        res = requests.post(upload_url, headers=headers, data=f.read(), timeout=120)
        res.raise_for_status()

    return f"{SUPABASE_URL}/storage/v1/object/public/{BUCKET}/{object_path}"


def process_video(video_id: str):
    work_dir = Path(tempfile.mkdtemp(prefix=f"stem_{video_id}_"))
    try:
        upsert_job(video_id, "processing")

        raw_audio = work_dir / "source.mp3"
        yt_url = f"https://www.youtube.com/watch?v={video_id}"

        subprocess.run(
            [
                "yt-dlp",
                "--extractor-args", "youtube:player_client=tv,web",
                "-x",
                "--audio-format", "mp3",
                "--audio-quality", "192K",
                "-o", str(work_dir / "source.%(ext)s"),
                yt_url,
            ],
            check=True,
            timeout=180,
        )

        out_dir = work_dir / "separated"
        subprocess.run(
            ["demucs", "--mp3", "--mp3-bitrate", "128", "-o", str(out_dir), str(raw_audio)],
            check=True,
            timeout=600,
        )

        tracks_root = next(out_dir.iterdir()) / "source"
        drums_src = tracks_root / "drums.mp3"
        bass_src = tracks_root / "bass.mp3"
        vocals_src = tracks_root / "vocals.mp3"
        guitar_src = tracks_root / "other.mp3"

        urls = {
            "drums": upload_mp3(video_id, "drums", drums_src),
            "bass": upload_mp3(video_id, "bass", bass_src),
            "guitar": upload_mp3(video_id, "guitar", guitar_src),
            "vocals": upload_mp3(video_id, "vocals", vocals_src),
        }

        upsert_job(video_id, "ready", urls=urls)
    except Exception as e:
        upsert_job(video_id, "error", error_msg=str(e)[:500])
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


@app.get("/stems")
def get_stems(background_tasks: BackgroundTasks, videoId: str = Query(...)):
    video_id = videoId.strip()
    job = get_job(video_id)

    if job and job.get("status") == "ready" and job.get("urls"):
        return {"status": "ready", "urls": job["urls"]}

    if job and job.get("status") == "processing":
        return {"status": "processing"}

    background_tasks.add_task(process_video, video_id)
    return {"status": "processing"}
