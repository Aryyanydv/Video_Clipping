import io
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import app as clipforge


class ClipForgeApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.upload_dir = Path(self.temp.name) / "uploads"
        self.output_dir = Path(self.temp.name) / "output"
        self.upload_dir.mkdir()
        self.output_dir.mkdir()
        self.original_upload_dir = clipforge.UPLOAD_DIR
        self.original_output_dir = clipforge.OUTPUT_DIR
        clipforge.UPLOAD_DIR = self.upload_dir
        clipforge.OUTPUT_DIR = self.output_dir
        with clipforge.jobs_lock:
            clipforge.jobs.clear()
        clipforge.app.config.update(TESTING=True, MAX_CONTENT_LENGTH=10 * 1024 * 1024)
        self.client = clipforge.app.test_client()

    def tearDown(self):
        with clipforge.jobs_lock:
            clipforge.jobs.clear()
        clipforge.UPLOAD_DIR = self.original_upload_dir
        clipforge.OUTPUT_DIR = self.original_output_dir
        self.temp.cleanup()

    def test_rejects_unsupported_upload_and_non_youtube_url(self):
        bad_file = self.client.post(
            "/api/jobs/upload",
            data={"video": (io.BytesIO(b"data"), "notes.txt"),
                  "clip_duration": "30", "mode": "fast"},
        )
        self.assertEqual(bad_file.status_code, 400)
        self.assertIn("Unsupported file type", bad_file.json["error"])

        bad_url = self.client.post(
            "/api/jobs/url",
            json={"url": "https://example.com/video.mp4",
                  "clip_duration": 30, "mode": "fast"},
        )
        self.assertEqual(bad_url.status_code, 400)
        self.assertIn("YouTube", bad_url.json["error"])
        self.assertEqual(
            self.client.post("/api/jobs/url", json=[]).status_code, 400
        )
        self.assertEqual(
            self.client.post(
                "/api/jobs/url",
                json={"url": "https://youtu.be/example",
                      "clip_duration": 30, "mode": []},
            ).status_code,
            400,
        )

    def test_upload_splits_and_serves_clips_and_zip(self):
        finished = threading.Event()

        def fake_process(job, source, _title, clip_duration):
            try:
                source.write_bytes(b"source video")
                clipforge.update_job(
                    job["id"],
                    title="Demo",
                    duration=65,
                    clips_total=3,
                    progress=20,
                    status="processing",
                )
                clips = []
                for number, length in enumerate((30, 30, 5), start=1):
                    filename = f"{job['stem']}_Clip_{number:03d}.mp4"
                    (job["output_dir"] / filename).write_bytes(f"clip {number}".encode())
                    clips.append({
                        "number": number,
                        "filename": filename,
                        "duration": length,
                        "mode": "fast",
                        "size": 6,
                    })
                archive = clipforge.create_archive(job, clips)
                clipforge.update_job(
                    job["id"], clips=clips, archive=archive, status="completed",
                    progress=100, status_message="Done",
                )
            finally:
                finished.set()

        with patch.object(clipforge, "process_job", side_effect=fake_process):
            response = self.client.post(
                "/api/jobs/upload",
                data={"video": (io.BytesIO(b"sample"), "lecture.mp4"),
                      "clip_duration": "30", "mode": "fast"},
            )
        self.assertTrue(finished.wait(3), "background processing did not finish")
        self.assertEqual(response.status_code, 202)
        job_id = response.json["id"]
        self.assertIn(response.json["status"], {"queued", "processing"})

        status = self.client.get(f"/api/jobs/{job_id}")
        self.assertEqual(status.json["status"], "completed")
        self.assertEqual(status.json["clips_total"], 3)
        self.assertEqual([clip["duration"] for clip in status.json["clips"]], [30, 30, 5])
        clip_response = self.client.get(f"/api/jobs/{job_id}/clips/2")
        self.assertEqual(clip_response.status_code, 200)
        self.assertIn("lecture_Clip_002.mp4", clip_response.headers["Content-Disposition"])
        clip_response.close()

        zip_response = self.client.get(f"/api/jobs/{job_id}/zip")
        self.assertEqual(zip_response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(zip_response.data)) as archive:
            self.assertEqual(len(archive.namelist()), 3)
            self.assertIn("lecture_Clip_003.mp4", archive.namelist())
        zip_response.close()

        deleted = self.client.delete(f"/api/jobs/{job_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertFalse((self.upload_dir / job_id).exists())
        self.assertFalse((self.output_dir / job_id).exists())
        self.assertEqual(self.client.get(f"/api/jobs/{job_id}").status_code, 404)

    def test_duration_validation_and_processing_errors_are_reported(self):
        response = self.client.post(
            "/api/jobs/upload",
            data={"video": (io.BytesIO(b"sample"), "clip.mp4"),
                  "clip_duration": "0", "mode": "fast"},
        )
        self.assertEqual(response.status_code, 400)

        job = clipforge.create_job("sample.mp4", 30, "precise")
        with patch.object(
            clipforge, "probe_video",
            side_effect=clipforge.ProcessingError("ffprobe was not found"),
        ), patch.object(clipforge.logger, "exception"):
            source = job["workdir"] / "source.mp4"
            source.write_bytes(b"video")
            clipforge.process_job(job, source, None, 30)
        status = self.client.get(f"/api/jobs/{job['id']}")
        self.assertEqual(status.json["status"], "error")
        self.assertIn("ffprobe was not found", status.json["error"])

    def test_youtube_runtime_detection_and_download_error_redaction(self):
        with patch.object(
            clipforge.shutil,
            "which",
            side_effect=lambda name: "C:\\tools\\node.exe" if name == "node" else None,
        ), \
             patch.object(
                 clipforge.subprocess,
                 "run",
                 return_value=subprocess.CompletedProcess(
                     ["node", "--version"], 0, stdout="v24.13.1", stderr=""
                 ),
             ):
            self.assertEqual(clipforge.youtube_js_runtime(), {"node": {}})

        with patch.object(clipforge.shutil, "which", return_value=None):
            with self.assertRaisesRegex(clipforge.ProcessingError, "Node.js 22"):
                clipforge.youtube_js_runtime()

        detail = clipforge.describe_download_error(
            RuntimeError(
                "ERROR: HTTP Error 403 for "
                "https://rr.example/video?signature=secret-token"
            )
        )
        self.assertIn("HTTP Error 403", detail)
        self.assertIn("https://rr.example/video", detail)
        self.assertNotIn("secret-token", detail)

        job = clipforge.create_job("remote.mp4", 30, "fast")
        with patch.object(clipforge, "youtube_js_runtime", return_value={"node": {}}), \
             patch.object(
                 clipforge.yt_dlp,
                 "YoutubeDL",
                 side_effect=RuntimeError("HTTP Error 403 while fetching format"),
             ) as youtube_dl:
            with self.assertRaisesRegex(
                clipforge.ProcessingError, "HTTP Error 403"
            ):
                clipforge.download_video(job, "https://youtu.be/example")
        options = youtube_dl.call_args.args[0]
        self.assertIsInstance(options["impersonate"], clipforge.ImpersonateTarget)
        self.assertEqual(str(options["impersonate"]), "chrome")

    def test_unknown_job_and_busy_job_cleanup_are_rejected(self):
        self.assertEqual(self.client.get("/api/jobs/not-a-job").status_code, 404)
        job = clipforge.create_job("sample.mp4", 30, "fast")
        response = self.client.delete(f"/api/jobs/{job['id']}")
        self.assertEqual(response.status_code, 409)

    def test_health_check_and_expired_session_cleanup(self):
        health = self.client.get("/healthz")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json["status"], "ok")
        self.assertEqual(health.json["commit"], "local")
        self.assertEqual(health.json["yt_dlp"], clipforge.yt_dlp.version.__version__)

        job = clipforge.create_job("old.mp4", 30, "fast")
        job["created_at"] -= clipforge.SESSION_TTL_SECONDS + 1
        previous_cleanup = clipforge.last_cleanup_at
        try:
            clipforge.last_cleanup_at = 0
            clipforge.cleanup_expired_sessions()
            self.assertIn(job["id"], clipforge.jobs)

            clipforge.update_job(job["id"], status="completed")
            clipforge.last_cleanup_at = 0
            clipforge.cleanup_expired_sessions()
        finally:
            clipforge.last_cleanup_at = previous_cleanup

        self.assertNotIn(job["id"], clipforge.jobs)
        self.assertFalse((self.upload_dir / job["id"]).exists())
        self.assertFalse((self.output_dir / job["id"]).exists())

    def test_url_job_preserves_selected_range_settings(self):
        def capture_job(job, _worker, *_args):
            from flask import jsonify
            return jsonify(
                segment_mode=job["segment_mode"],
                segment=job["segment"],
                aspect=job["aspect"],
            ), 202

        with patch.object(clipforge, "submit_job", side_effect=capture_job):
            response = self.client.post(
                "/api/jobs/url",
                json={
                    "url": "https://youtu.be/example",
                    "clip_duration": 10,
                    "mode": "fast",
                    "aspect": "9:16",
                    "segment_mode": "range",
                    "start_time": 3,
                    "end_time": 40,
                    "download_quality": "faster",
                },
            )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json["segment_mode"], "range")
        self.assertEqual(response.json["segment"], [3.0, 40.0])
        self.assertEqual(response.json["aspect"], "9:16")

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"),
        "FFmpeg and FFprobe are required for the end-to-end test",
    )
    def test_real_video_split_download_archive_and_cleanup(self):
        sample = Path(self.temp.name) / "sample.mp4"
        subprocess.run(
            [
                shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25",
                "-f", "lavfi", "-i", "sine=frequency=900:sample_rate=44100",
                "-t", "4.2", "-c:v", "libx264", "-preset", "ultrafast",
                "-pix_fmt", "yuv420p", "-c:a", "aac", str(sample),
            ],
            check=True,
            capture_output=True,
        )
        with sample.open("rb") as video:
            response = self.client.post(
                "/api/jobs/upload",
                data={"video": (video, "sample.mp4"),
                      "clip_duration": "2", "mode": "precise"},
            )
        self.assertEqual(response.status_code, 202)
        job_id = response.json["id"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            status = self.client.get(f"/api/jobs/{job_id}").json
            if status["status"] in {"completed", "error"}:
                break
            time.sleep(0.1)
        self.assertEqual(status["status"], "completed", status.get("error"))
        self.assertEqual(status["clips_total"], 3)
        self.assertEqual(len(status["clips"]), 3)
        self.assertAlmostEqual(status["clips"][-1]["duration"], 0.2, delta=0.15)
        for clip in status["clips"]:
            downloaded = self.client.get(clip["download_url"])
            self.assertEqual(downloaded.status_code, 200)
            self.assertGreater(len(downloaded.data), 0)
            downloaded.close()
        archive = self.client.get(status["zip_url"])
        self.assertEqual(archive.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(archive.data)) as zipped:
            self.assertEqual(len(zipped.namelist()), 3)
        archive.close()
        self.assertEqual(self.client.delete(f"/api/jobs/{job_id}").status_code, 200)

        fast_job = clipforge.create_job("fast-sample.mp4", 2, "fast")
        fast_clips = clipforge.split_video(
            fast_job, sample, duration=4.2, clip_duration=2, mode="fast"
        )
        self.assertEqual(len(fast_clips), 3)
        self.assertTrue(all(clip["duration"] > 0 for clip in fast_clips))

        range_job = clipforge.create_job("range-sample.mp4", 1, "fast")
        range_clips = clipforge.split_video(
            range_job, sample, duration=4.2, clip_duration=1, mode="fast",
            segment=(0.7, 3.2), segment_mode="range",
        )
        self.assertEqual(len(range_clips), 3)
        self.assertAlmostEqual(range_clips[0]["duration"], 1, delta=0.1)
        self.assertAlmostEqual(range_clips[1]["duration"], 1, delta=0.1)
        self.assertAlmostEqual(range_clips[2]["duration"], 0.5, delta=0.1)

        portrait_job = clipforge.create_job("portrait-sample.mp4", 10, "fast")
        portrait_clips = clipforge.split_video(
            portrait_job, sample, duration=4.2, clip_duration=10, mode="fast",
            aspect="9:16", segment=(1.1, 3.6), segment_mode="selected",
        )
        self.assertEqual(len(portrait_clips), 1)
        self.assertAlmostEqual(portrait_clips[0]["duration"], 2.5, delta=0.1)
        dimensions = subprocess.run(
            [
                clipforge.executable_path("ffprobe"), "-v", "error",
                "-select_streams", "v:0", "-show_entries", "stream=width,height",
                "-of", "csv=p=0", str(portrait_job["output_dir"] / portrait_clips[0]["filename"]),
            ],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        self.assertEqual(dimensions, "1080,1920")


if __name__ == "__main__":
    unittest.main()
