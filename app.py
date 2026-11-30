import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path
from urllib.parse import urlparse

from flask import Flask, jsonify, render_template, request, send_file
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.utils import secure_filename

try:
    import yt_dlp
    from yt_dlp.networking.impersonate import ImpersonateTarget
except ImportError:
    yt_dlp = None
    ImpersonateTarget = None


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("CLIPFORGE_DATA_DIR", str(BASE_DIR)))
UPLOAD_DIR = DATA_DIR / "uploads"
OUTPUT_DIR = DATA_DIR / "output"


def add_windows_winget_tools_to_path():
    local_app_data = os.environ.get("LOCALAPPDATA")
    if os.name == "nt" and local_app_data:
        winget_links = Path(local_app_data) / "Microsoft" / "WinGet" / "Links"
        if (winget_links / "ffmpeg.exe").is_file() and (winget_links / "ffprobe.exe").is_file():
            current_paths = os.environ.get("PATH", "").split(os.pathsep)
            if str(winget_links) not in current_paths:
                os.environ["PATH"] = str(winget_links) + os.pathsep + os.environ.get("PATH", "")


add_windows_winget_tools_to_path()

ALLOWED_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm"}
ALLOWED_URL_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
}
PRESET_DURATIONS = {15, 30, 45, 60, 90, 120}
MAX_CUSTOM_DURATION = 3600
JOB_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
MAX_UPLOAD_MB = int(os.environ.get("CLIPFORGE_MAX_UPLOAD_MB", "512"))
MAX_UPLOAD_MB = max(1, MAX_UPLOAD_MB)
SESSION_TTL_HOURS = max(1, int(os.environ.get("CLIPFORGE_SESSION_TTL_HOURS", "24")))
SESSION_TTL_SECONDS = SESSION_TTL_HOURS * 60 * 60
CLEANUP_INTERVAL_SECONDS = 5 * 60

UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024
app.config["JSON_SORT_KEYS"] = False
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("clipforge")
if yt_dlp is not None:
    logger.info("yt-dlp version %s", yt_dlp.version.__version__)

jobs = {}
jobs_lock = threading.RLock()
cleanup_lock = threading.Lock()
last_cleanup_at = 0


class ProcessingError(Exception):
    pass


def executable_path(name):
    env_name = "FFMPEG_PATH" if name == "ffmpeg" else "FFPROBE_PATH"
    configured = os.environ.get(env_name)
    if configured:
        candidate = Path(configured)
        if candidate.is_file():
            return str(candidate)
        raise ProcessingError(
            f"{env_name} points to a file that does not exist: {configured}"
        )
    found = shutil.which(name)
    if found:
        return found
    raise ProcessingError(
        f"{name} was not found. Install FFmpeg (including FFprobe), add its bin "
        "folder to PATH, then restart ClipForge."
    )


def validate_clip_duration(value):
    if isinstance(value, bool):
        raise ValueError("Choose a valid clip duration.")
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        raise ValueError("Choose a valid clip duration.")
    if not math.isfinite(numeric) or not numeric.is_integer():
        raise ValueError("Clip duration must be a whole number of seconds.")
    duration = int(numeric)
    if duration not in PRESET_DURATIONS and not 1 <= duration <= MAX_CUSTOM_DURATION:
        raise ValueError(
            f"Clip duration must be between 1 and {MAX_CUSTOM_DURATION} seconds."
        )
    return duration


def validate_mode(value):
    if not isinstance(value, str) or value not in {"fast", "precise"}:
        raise ValueError("Choose either fast or precise processing mode.")
    return value


def validate_segment(start, end):
    try:
        start, end = float(start), float(end)
    except (TypeError, ValueError):
        raise ValueError("Enter valid start and end times in seconds.")
    if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
        raise ValueError("End time must be greater than start time, and start cannot be negative.")
    return start, end


def validate_aspect(value):
    if value not in {"original", "9:16"}:
        raise ValueError("Choose original or 9:16 aspect ratio.")
    return value


def validate_segment_mode(value):
    if not isinstance(value, str) or value not in {"split", "selected", "range"}:
        raise ValueError("Choose whole video, one segment, or split selected range.")
    return value


def validate_download_quality(value):
    if not isinstance(value, str) or value not in {"best", "faster"}:
        raise ValueError("Choose best available or faster download quality.")
    return value


def validate_job_id(job_id):
    if not JOB_ID_PATTERN.fullmatch(job_id or ""):
        return None
    with jobs_lock:
        return jobs.get(job_id)


def safe_stem(filename):
    stem = Path(filename).stem
    cleaned = secure_filename(stem).strip("._-")
    return (cleaned or "Video")[:80]


def probe_video(path):
    ffprobe = executable_path("ffprobe")
    command = [
        ffprobe,
        "-v", "error",
        "-show_entries", "format=duration:format_tags=title",
        "-show_entries", "stream=codec_type,codec_name",
        "-of", "json",
        str(path),
    ]
    try:
        result = subprocess.run(
            command, check=True, capture_output=True, text=True, timeout=120
        )
        metadata = json.loads(result.stdout)
        duration = float(metadata.get("format", {}).get("duration", 0))
    except subprocess.TimeoutExpired as exc:
        raise ProcessingError("FFprobe took too long to inspect this video.") from exc
    except (subprocess.CalledProcessError, ValueError, json.JSONDecodeError) as exc:
        logger.info("FFprobe could not inspect an input video: %s", exc)
        raise ProcessingError(
            "This file could not be read as a video. Check the file and try again."
        ) from exc
    if not math.isfinite(duration) or duration <= 0:
        raise ProcessingError("The video has no valid duration.")
    streams = metadata.get("streams", [])
    if not any(stream.get("codec_type") == "video" for stream in streams):
        raise ProcessingError("The selected file does not contain a video stream.")
    title = metadata.get("format", {}).get("tags", {}).get("title")
    return duration, title


def update_job(job_id, **values):
    with jobs_lock:
        job = jobs.get(job_id)
        if job is not None:
            job.update(values)


def progress_hook(job_id, data):
    if data.get("status") == "downloading":
        total = data.get("total_bytes") or data.get("total_bytes_estimate")
        downloaded = data.get("downloaded_bytes", 0)
        if total:
            percent = min(19, int(downloaded / total * 19))
            update_job(job_id, progress=percent, status_message="Downloading video…")
    elif data.get("status") == "finished":
        update_job(job_id, progress=19, status_message="Preparing video…")


def youtube_js_runtime():
    for name, minimum in (("deno", (2, 3, 0)), ("node", (22, 0, 0))):
        executable = shutil.which(name)
        if not executable:
            continue
        try:
            result = subprocess.run(
                [executable, "--version"],
                check=True,
                capture_output=True,
                text=True,
                timeout=8,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        version_match = re.search(r"v?(\d+)\.(\d+)(?:\.(\d+))?", result.stdout)
        if version_match is None:
            continue
        version = tuple(int(part or 0) for part in version_match.groups())
        if version >= minimum:
            return {name: {}}
    raise ProcessingError(
        "YouTube downloads require a JavaScript runtime. Install Node.js 22+ "
        "or Deno 2.3+, then restart ClipForge."
    )


def describe_download_error(error):
    message = str(error).strip()
    message = re.sub(
        r"""https?://[^\s"'<>]+""",
        lambda match: _redact_url(match.group(0)),
        message,
    )
    message = " ".join(message.split())
    if not message:
        message = type(error).__name__
    return message[:600]


def _redact_url(value):
    parsed = urlparse(value.rstrip(".,;:"))
    safe_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    if value.endswith((".", ",", ";", ":")):
        safe_url += value[-1]
    return safe_url


def download_video(job, url, quality="faster"):
    if yt_dlp is None:
        raise ProcessingError(
            "Video URL downloads need yt-dlp. Install dependencies with "
            "`python -m pip install -r requirements.txt`."
        )
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme != "https"
        or host not in ALLOWED_URL_HOSTS
        or parsed.port not in (None, 443)
    ):
        raise ValueError(
            "Enter a public HTTPS YouTube or youtu.be video URL. Other URL hosts "
            "are not supported."
        )
    if parsed.username or parsed.password:
        raise ValueError("URLs containing usernames or passwords are not allowed.")

    update_job(job["id"], status="downloading", status_message="Connecting to video…")
    format_selector = (
        "bestvideo*[height<=720]+bestaudio/best[height<=720]/best"
        if quality == "faster" else "bestvideo*+bestaudio/best"
    )
    options = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        # Use Chrome's TLS fingerprint where supported. Some video hosts apply
        # stricter checks to Python's default HTTP fingerprint.
        "impersonate": (
            ImpersonateTarget.from_str("chrome")
            if ImpersonateTarget is not None else None
        ),
        # A user-configured outbound proxy can route around a blocked hosting IP.
        # Keep the proxy URL in the environment so credentials never enter source.
        "proxy": os.environ.get("YTDLP_PROXY") or None,
        # YouTube connections can reset intermittently; back off and retry
        # extraction and media requests before reporting a failed download.
        "socket_timeout": 90,
        "retries": 5,
        "fragment_retries": 8,
        "extractor_retries": 5,
        "sleep_interval_requests": 1,
        "concurrent_fragment_downloads": 4,
        "ffmpeg_location": str(Path(executable_path("ffmpeg")).parent),
        "js_runtimes": youtube_js_runtime(),
        "merge_output_format": "mkv",
        "progress_hooks": [lambda data: progress_hook(job["id"], data)],
    }
    attempts = [(format_selector, "source")]
    if quality == "faster":
        attempts.append((
            "bestvideo*[height<=480]+bestaudio/best[height<=480]/best",
            "source_fallback_480p",
        ))
    last_error = None
    successful_prefix = None
    info = None
    for attempt_index, (attempt_format, filename_prefix) in enumerate(attempts):
        attempt_options = {
            **options,
            "format": attempt_format,
            "outtmpl": str(job["workdir"] / f"{filename_prefix}.%(ext)s"),
        }
        try:
            with yt_dlp.YoutubeDL(attempt_options) as downloader:
                info = downloader.extract_info(url, download=True)
            successful_prefix = filename_prefix
            break
        except Exception as exc:
            last_error = exc
            detail = describe_download_error(exc)
            logger.warning("Video URL download attempt failed for job %s: %s", job["id"], detail)
            if (
                "failed to extract any player response" in detail.lower()
                or "http error 403" in detail.lower()
                or "http error 429" in detail.lower()
            ):
                detail += (
                    " YouTube is not returning a player response to this server. "
                    "This is commonly caused by YouTube blocking or rate-limiting "
                    "the server's network, and updating yt-dlp cannot bypass that. "
                    "Try ClipForge on your own computer, or download the video "
                    "there and upload the file here."
                )
            retryable_stream_error = any(
                marker in detail.lower()
                for marker in ("timed out", "connectionreseterror", "connection broken")
            )
            if attempt_index + 1 >= len(attempts) or not retryable_stream_error:
                raise ProcessingError(
                    f"yt-dlp {yt_dlp.version.__version__} could not download this video: {detail}"
                ) from exc
            update_job(
                job["id"],
                status_message="The 720p stream stalled. Retrying at 480p…",
            )

    candidates = [
        path for path in (job["workdir"]).glob(f"{successful_prefix}.*")
        if path.is_file() and not path.name.endswith((".part", ".ytdl"))
    ]
    if not candidates:
        detail = describe_download_error(last_error) if last_error else "No output file was created."
        raise ProcessingError(f"The video download did not produce a usable file: {detail}")
    source = max(candidates, key=lambda path: path.stat().st_size)
    title = info.get("title") or source.stem
    return source, title


def run_ffmpeg(command):
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        message = (result.stderr or "FFmpeg failed.").strip()
        raise subprocess.CalledProcessError(
            result.returncode, command, output=result.stdout, stderr=message[-2400:]
        )


def split_video(job, source, duration, clip_duration, mode, aspect="original", segment=None, segment_mode="split"):
    ffmpeg = executable_path("ffmpeg")
    if segment and segment_mode == "selected":
        start, end = segment
        if end > duration:
            raise ValueError(f"End time must be within the video duration ({duration:.2f} seconds).")
        offsets = [(start, end - start)]
    elif segment and segment_mode == "range":
        start, end = segment
        if end > duration:
            raise ValueError(f"End time must be within the video duration ({duration:.2f} seconds).")
        offsets = []
        offset = start
        while offset < end:
            length = min(clip_duration, end - offset)
            offsets.append((offset, length))
            offset += length
    else:
        clip_count = math.ceil(duration / clip_duration)
        offsets = [(index * clip_duration, min(clip_duration, duration - index * clip_duration)) for index in range(clip_count)]
    clip_count = len(offsets)
    clips = []
    for index, (offset, segment_duration) in enumerate(offsets):
        filename = f"{job['stem']}_Clip_{index + 1:03d}.mp4"
        destination = job["output_dir"] / filename
        common = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{offset:.6f}", "-i", str(source),
            "-t", f"{segment_duration:.6f}",
            "-map", "0:v:0", "-map", "0:a?",
            "-movflags", "+faststart",
        ]
        needs_accurate_timing = segment_mode in {"selected", "range"}
        used_mode = "precise" if aspect == "9:16" or needs_accurate_timing else mode
        if mode == "fast" and aspect == "original" and not needs_accurate_timing:
            try:
                run_ffmpeg(common + ["-c", "copy", str(destination)])
            except subprocess.CalledProcessError:
                destination.unlink(missing_ok=True)
                used_mode = "precise"
        if used_mode == "precise" or aspect == "9:16":
            filters = ["scale=1080:1920:force_original_aspect_ratio=increase", "crop=1080:1920"] if aspect == "9:16" else []
            run_ffmpeg(
                common
                + [
                    *( ["-vf", ",".join(filters)] if filters else [] ),
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                    "-c:a", "aac", "-b:a", "160k",
                    "-max_muxing_queue_size", "2048",
                    str(destination),
                ]
            )
        if not destination.is_file() or destination.stat().st_size == 0:
            raise ProcessingError(f"FFmpeg did not create clip {index + 1}.")
        actual_duration, _ = probe_video(destination)
        clips.append(
            {
                "number": index + 1,
                "filename": filename,
                "duration": actual_duration,
                "mode": used_mode,
                "size": destination.stat().st_size,
            }
        )
        update_job(
            job["id"],
            clips=clips.copy(),
            progress=20 + int((index + 1) / clip_count * 75),
            status_message=f"Creating clip {index + 1} of {clip_count}…",
        )
    return clips


def create_archive(job, clips):
    archive_path = job["output_dir"] / "clips.zip"
    with zipfile.ZipFile(
        archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1
    ) as archive:
        for clip in clips:
            archive.write(job["output_dir"] / clip["filename"], clip["filename"])
    return archive_path


def process_job(job, source, title, clip_duration, segment=None, aspect="original", segment_mode="split"):
    job_id = job["id"]
    if segment is None:
        segment = job.get("segment")
    aspect = job.get("aspect", aspect)
    segment_mode = job.get("segment_mode", segment_mode)
    try:
        update_job(job_id, status="processing", status_message="Inspecting video…")
        duration, probe_title = probe_video(source)
        title = title or probe_title or source.stem
        if segment and segment[1] > duration:
            raise ValueError(f"End time must be within the video duration ({duration:.2f} seconds).")
        if segment_mode == "selected":
            clip_count = 1
        elif segment_mode == "range":
            clip_count = math.ceil((segment[1] - segment[0]) / clip_duration)
        else:
            clip_count = math.ceil(duration / clip_duration)
        update_job(
            job_id,
            title=title,
            duration=duration,
            export_duration=(segment[1] - segment[0]) if segment else duration,
            clips_total=clip_count,
            progress=20,
            status_message="Splitting video…",
        )
        clips = split_video(job, source, duration, clip_duration, job["mode"], aspect, segment, segment_mode)
        update_job(job_id, progress=98, status_message="Preparing ZIP archive…")
        archive = create_archive(job, clips)
        update_job(
            job_id,
            status="completed",
            progress=100,
            status_message=f"Done — {len(clips)} clips are ready.",
            archive=archive,
            clips=clips,
        )
    except Exception as exc:
        logger.exception("Processing failed for job %s", job_id)
        if isinstance(exc, subprocess.CalledProcessError):
            error = (
                "FFmpeg could not process this video. Check that the file is readable "
                "and that FFmpeg supports H.264/AAC encoding."
            )
        else:
            error = (
                str(exc) if isinstance(exc, (ProcessingError, ValueError)) else
                "An unexpected processing error occurred. Check the application log."
            )
        update_job(
            job_id,
            status="error",
            status_message="Processing failed.",
            error=error,
        )


def create_job(source_name, clip_duration, mode, aspect="original", segment=None, segment_mode="split", download_quality="faster"):
    job_id = uuid.uuid4().hex
    workdir = UPLOAD_DIR / job_id
    output_dir = OUTPUT_DIR / job_id
    workdir.mkdir(parents=True)
    output_dir.mkdir(parents=True)
    job = {
        "id": job_id,
        "workdir": workdir,
        "output_dir": output_dir,
        "stem": safe_stem(source_name),
        "source_name": source_name,
        "clip_duration": clip_duration,
        "mode": mode,
        "aspect": aspect,
        "segment": segment,
        "segment_mode": segment_mode,
        "download_quality": download_quality,
        "status": "queued",
        "status_message": "Waiting to start…",
        "progress": 0,
        "title": None,
        "duration": None,
        "export_duration": None,
        "clips_total": None,
        "clips": [],
        "error": None,
        "archive": None,
        "created_at": time.time(),
    }
    with jobs_lock:
        jobs[job_id] = job
    return job


def cleanup_expired_sessions(now=None):
    """Remove expired session files and abandoned directories safely."""
    global last_cleanup_at
    now = time.time() if now is None else now
    if now - last_cleanup_at < CLEANUP_INTERVAL_SECONDS:
        return
    with cleanup_lock:
        if now - last_cleanup_at < CLEANUP_INTERVAL_SECONDS:
            return
        last_cleanup_at = now

        with jobs_lock:
            active_ids = {
                job_id for job_id, job in jobs.items()
                if job["status"] in {"queued", "downloading", "processing", "deleting"}
            }
            expired_ids = {
                job_id for job_id, job in jobs.items()
                if job_id not in active_ids
                and now - job.get("created_at", now) >= SESSION_TTL_SECONDS
            }

        # Include orphaned directories left behind by a process restart. Only
        # touch direct child directories named with our generated job IDs.
        candidate_ids = set(expired_ids)
        for root in (UPLOAD_DIR, OUTPUT_DIR):
            try:
                for path in root.iterdir():
                    if (
                        path.is_dir()
                        and not path.is_symlink()
                        and JOB_ID_PATTERN.fullmatch(path.name)
                        and now - path.stat().st_mtime >= SESSION_TTL_SECONDS
                    ):
                        candidate_ids.add(path.name)
            except OSError:
                logger.exception("Could not inspect ClipForge session storage at %s", root)

        for job_id in candidate_ids - active_ids:
            for root in (UPLOAD_DIR, OUTPUT_DIR):
                path = root / job_id
                try:
                    if path.is_dir() and not path.is_symlink():
                        shutil.rmtree(path)
                except OSError:
                    logger.exception("Could not expire ClipForge session %s", job_id)
                    break
            else:
                with jobs_lock:
                    job = jobs.get(job_id)
                    if job is not None and job["status"] not in {
                        "queued", "downloading", "processing", "deleting"
                    }:
                        jobs.pop(job_id, None)


def public_job(job):
    return {
        "id": job["id"],
        "status": job["status"],
        "status_message": job["status_message"],
        "progress": job["progress"],
        "title": job["title"],
        "duration": job["duration"],
        "export_duration": job["export_duration"],
        "clip_duration": job["clip_duration"],
        "segment_mode": job["segment_mode"],
        "segment": job["segment"],
        "aspect": job["aspect"],
        "clips_total": job["clips_total"],
        "error": job["error"],
        "clips": [
            {
                **clip,
                "download_url": f"/api/jobs/{job['id']}/clips/{clip['number']}",
            }
            for clip in job["clips"]
        ],
        "zip_url": (
            f"/api/jobs/{job['id']}/zip" if job["status"] == "completed" else None
        ),
    }


def submit_job(job, worker, *args):
    thread = threading.Thread(
        target=worker, args=(job, *args), daemon=True, name=f"clipforge-{job['id'][:8]}"
    )
    thread.start()
    return jsonify(public_job(job)), 202


@app.get("/")
def index():
    return render_template("index.html", max_upload_mb=MAX_UPLOAD_MB)


@app.get("/healthz")
def health_check():
    commit = os.environ.get("RENDER_GIT_COMMIT", "local")
    return jsonify(
        status="ok",
        commit=commit[:12],
        yt_dlp=(yt_dlp.version.__version__ if yt_dlp is not None else None),
    )


@app.before_request
def expire_old_sessions():
    cleanup_expired_sessions()


@app.post("/api/jobs/upload")
def upload_job():
    video = request.files.get("video")
    if video is None or not video.filename:
        return jsonify(error="Choose a video file to upload."), 400
    original_name = Path(video.filename).name
    extension = Path(original_name).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        return jsonify(
            error="Unsupported file type. Upload an MP4, MOV, MKV, AVI, or WebM video."
        ), 400
    try:
        clip_duration = validate_clip_duration(request.form.get("clip_duration"))
        mode = validate_mode(request.form.get("mode"))
        aspect = validate_aspect(request.form.get("aspect", "original"))
        segment_mode = validate_segment_mode(request.form.get("segment_mode", "split"))
        segment = None
        if segment_mode != "split":
            segment = validate_segment(request.form.get("start_time"), request.form.get("end_time"))
        executable_path("ffmpeg")
        executable_path("ffprobe")
    except (ValueError, ProcessingError) as exc:
        return jsonify(error=str(exc)), 503 if isinstance(exc, ProcessingError) else 400

    job = create_job(original_name, clip_duration, mode, aspect, segment, segment_mode)
    source = job["workdir"] / f"source{extension}"
    try:
        video.save(source)
        if source.stat().st_size == 0:
            raise ValueError("The uploaded file is empty.")
    except Exception:
        with jobs_lock:
            jobs.pop(job["id"], None)
        shutil.rmtree(job["workdir"], ignore_errors=True)
        shutil.rmtree(job["output_dir"], ignore_errors=True)
        raise
    return submit_job(job, process_job, source, None, clip_duration)


@app.post("/api/jobs/url")
def url_job():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Send the video URL and clip settings as a JSON object."), 400
    url = data.get("url", "")
    if not isinstance(url, str) or not url.strip():
        return jsonify(error="Enter a video URL."), 400
    url = url.strip()
    try:
        clip_duration = validate_clip_duration(data.get("clip_duration"))
        mode = validate_mode(data.get("mode"))
        aspect = validate_aspect(data.get("aspect", "original"))
        segment_mode = validate_segment_mode(data.get("segment_mode", "split"))
        download_quality = validate_download_quality(data.get("download_quality", "faster"))
        segment = None
        if segment_mode != "split":
            segment = validate_segment(data.get("start_time"), data.get("end_time"))
        executable_path("ffmpeg")
        executable_path("ffprobe")
        parsed = urlparse(url)
        if (
            parsed.scheme != "https"
            or (parsed.hostname or "").lower().rstrip(".") not in ALLOWED_URL_HOSTS
            or parsed.port not in (None, 443)
            or parsed.username
            or parsed.password
        ):
            raise ValueError(
                "Enter a public HTTPS YouTube or youtu.be video URL. Other URL "
                "hosts are not supported."
            )
    except (ValueError, ProcessingError) as exc:
        return jsonify(error=str(exc)), 503 if isinstance(exc, ProcessingError) else 400

    job = create_job("Video", clip_duration, mode, aspect, segment, segment_mode, download_quality)
    logger.info("Accepted URL download job %s", job["id"])
    return submit_job(job, process_url_job, url, clip_duration, segment, aspect, segment_mode, download_quality)


def process_url_job(job, url, clip_duration, segment=None, aspect="original", segment_mode="split", download_quality="faster"):
    try:
        source, title = download_video(job, url, download_quality)
    except Exception as exc:
        logger.exception("URL processing failed for job %s", job["id"])
        update_job(
            job["id"],
            status="error",
            status_message="Video download failed.",
            error=(
                str(exc) if isinstance(exc, (ProcessingError, ValueError)) else
                f"Video download failed ({type(exc).__name__}): "
                f"{describe_download_error(exc)}"
            ),
        )
        return
    with jobs_lock:
        job["stem"] = safe_stem(title)
    process_job(job, source, title, clip_duration, segment, aspect, segment_mode)


@app.get("/api/jobs/<job_id>")
def get_job(job_id):
    job = validate_job_id(job_id)
    if job is None:
        return jsonify(error="Processing job not found."), 404
    with jobs_lock:
        return jsonify(public_job(job))


@app.get("/api/jobs/<job_id>/clips/<int:clip_number>")
def download_clip(job_id, clip_number):
    job = validate_job_id(job_id)
    if job is None:
        return jsonify(error="Processing job not found."), 404
    with jobs_lock:
        clip = next(
            (item for item in job["clips"] if item["number"] == clip_number), None
        )
    if clip is None:
        return jsonify(error="Clip not found."), 404
    path = job["output_dir"] / clip["filename"]
    if not path.is_file():
        return jsonify(error="Clip file is no longer available."), 404
    return send_file(path, as_attachment=True, download_name=clip["filename"])


@app.get("/api/jobs/<job_id>/zip")
def download_zip(job_id):
    job = validate_job_id(job_id)
    if job is None:
        return jsonify(error="Processing job not found."), 404
    with jobs_lock:
        archive = job["archive"] if job["status"] == "completed" else None
    if archive is None or not archive.is_file():
        return jsonify(error="ZIP archive is not ready."), 404
    return send_file(
        archive, as_attachment=True, download_name=f"{job['stem']}_Clips.zip"
    )


@app.delete("/api/jobs/<job_id>")
def delete_job(job_id):
    job = validate_job_id(job_id)
    if job is None:
        return jsonify(error="Processing job not found."), 404
    with jobs_lock:
        if job["status"] in {"queued", "downloading", "processing"}:
            return jsonify(error="Wait for processing to finish before clearing it."), 409
        previous_status = job["status"]
        job["status"] = "deleting"
    try:
        for directory in (job["workdir"], job["output_dir"]):
            if directory.exists():
                shutil.rmtree(directory)
    except OSError:
        logger.exception("Could not clear job %s", job_id)
        with jobs_lock:
            if jobs.get(job_id) is job:
                job["status"] = previous_status
        return jsonify(
            error="Could not remove all session files. Close any active downloads and try again."
        ), 409
    with jobs_lock:
        jobs.pop(job_id, None)
    return jsonify(message="Processing session cleared.")


@app.errorhandler(RequestEntityTooLarge)
def handle_large_upload(_error):
    return jsonify(
        error=f"That file is larger than the {MAX_UPLOAD_MB} MB upload limit."
    ), 413


@app.errorhandler(500)
def handle_server_error(_error):
    return jsonify(error="An unexpected server error occurred. Check the application log."), 500


def acquire_instance_lock():
    lock_path = BASE_DIR / ".clipforge.lock"
    handle = lock_path.open("a+b")
    handle.seek(0, os.SEEK_END)
    if handle.tell() == 0:
        handle.write(b"\0")
        handle.flush()
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, ImportError):
        handle.close()
        return None
    return handle


if __name__ == "__main__":
    _instance_lock = acquire_instance_lock()
    if _instance_lock is None:
        print("ClipForge is already running from this folder. Close the other server before starting another.", file=sys.stderr)
        raise SystemExit(1)
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), threaded=True)
