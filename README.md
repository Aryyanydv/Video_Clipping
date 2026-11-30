# ClipForge

ClipForge is a local Flask application that splits uploaded videos or permitted public YouTube videos into numbered MP4 clips. Files are processed on your computer with FFmpeg; completed clips can be downloaded individually or as a ZIP.

## Requirements

- Windows 10/11 (or another OS with Python and FFmpeg)
- Python 3.10 or newer
- FFmpeg **and FFprobe** installed and available on `PATH`
- Node.js 22+ or Deno 2.3+ for YouTube's JavaScript challenge checks
- Internet access is needed to install Python packages and to download a supported video URL

ClipForge does not bypass DRM, paywalls, login requirements, or other platform access restrictions. Only submit URLs and videos you are authorized to download and process.

## Install FFmpeg on Windows

1. Install an FFmpeg build. For example, download a current Windows build from [ffmpeg.org](https://ffmpeg.org/download.html) and extract it, or use a package manager such as `winget install Gyan.FFmpeg`.
2. Add the build's `bin` folder (the folder containing `ffmpeg.exe` and `ffprobe.exe`) to your Windows `PATH`.
3. Close and reopen Command Prompt or VS Code, then verify both commands:

   ```bat
   ffmpeg -version
   ffprobe -version
   ```

If you prefer not to edit `PATH`, set `FFMPEG_PATH` and `FFPROBE_PATH` to the full executable paths before starting ClipForge. The app displays a helpful error if either program cannot be found.

## Start the application

1. Install Python 3.10+ from [python.org](https://www.python.org/downloads/). During setup, enable **Add Python to PATH**.
2. Open this project folder in File Explorer or a terminal.
3. Double-click `start.bat`. It creates a `.venv`, installs the requirements, and starts the server. You can also run the commands below:

   ```bat
   python -m venv .venv
   .venv\Scripts\activate
   python -m pip install -r requirements.txt
   python app.py
   ```

4. Open [http://127.0.0.1:5000](http://127.0.0.1:5000) in your browser. Keep the terminal window open while using the app; press Ctrl+C to stop it.

The application binds to `127.0.0.1` and is intended for local use. It does not expose a public server.
The `yt-dlp[default,curl-cffi]` requirement installs yt-dlp's companion challenge scripts and browser-like HTTP support. ClipForge detects a supported Node.js or Deno runtime for YouTube extraction; restart the app after installing either runtime.

## Deploy to Render with Docker

The root `Dockerfile` uses the official Node.js 22 image and installs Python, FFmpeg/FFprobe, and the Python requirements. This gives yt-dlp the JavaScript runtime it requires for YouTube extraction. The image runs the Flask `app` object from `app.py` with Gunicorn. Render provides the `PORT` environment variable; the container binds Gunicorn to `0.0.0.0:$PORT` (default `10000` for local Docker runs). `/healthz` returns a JSON health response with the deployed commit and yt-dlp version, which is useful for confirming a Render deploy.

1. Push this project to your GitHub repository, including `Dockerfile`, `.dockerignore`, `requirements.txt`, and this README.
2. In Render, choose **New → Web Service**, connect the intended GitHub repository and branch, and select **Docker** as the runtime. Leave the root directory blank if `Dockerfile` is in the repository root.
3. In **Advanced**, set the health check path to `/healthz`. Render builds the image and starts Gunicorn from the Dockerfile; no `start.bat` or separate start command is needed.
4. The default upload limit is 512 MB. Set `CLIPFORGE_MAX_UPLOAD_MB` in the service environment to change it and `CLIPFORGE_SESSION_TTL_HOURS` to change session retention (default 24 hours). `PORT` is managed by Render; do not hard-code it.
5. Create the service, wait for the Docker build and deploy to finish, then open the Render-provided URL. Confirm `/healthz` returns `{"status":"ok","commit":"...","yt_dlp":"..."}` and check that the commit matches the deployed commit shown on Render.

Uploads and generated clips are stored under `CLIPFORGE_DATA_DIR` (`/tmp/clipforge` in the image). Render's container filesystem is ephemeral, so files can be lost when an instance restarts or redeploys. To retain files on Render, attach a persistent disk mounted at `/var/data` and set `CLIPFORGE_DATA_DIR=/var/data/clipforge`. **ClipForge keeps its job/session registry in process memory**, so a restart still ends active sessions and their old download links, even when a disk preserves the underlying files. Incoming requests prune completed and failed sessions older than 24 hours by default; set `CLIPFORGE_SESSION_TTL_HOURS` to change this. Use **Clear session** to remove files sooner.

Gunicorn is configured with one worker and multiple threads because job state is held in memory and processing runs in background threads. Increasing the worker count would make job status and downloads inconsistent across workers. This configuration is suitable for a single Render instance; it is not a multi-instance/shared-job architecture.

### Test the Docker image locally

```sh
docker build -t clipforge .
docker run --rm -p 10000:10000 -e PORT=10000 clipforge
```

Open [http://localhost:10000](http://localhost:10000). FFmpeg and FFprobe are installed in the image. Add `-v clipforge-data:/tmp/clipforge` to `docker run` if you want a named local volume for the session files. Check [http://localhost:10000/healthz](http://localhost:10000/healthz) for the service health response.

## Use

- Select **Video URL** for a public HTTPS YouTube or youtu.be URL, or **Upload a file** for a local MP4, MOV, MKV, AVI, or WebM file.
- Choose a preset clip length (30 seconds by default) or a custom whole number of seconds from 1 to 3600.
- Choose to split the whole video, export one start/end segment, or split only a selected range into clips of the chosen length. For example, a 3–40 second range with a 10-second clip length creates four clips, with the last clip shorter.
- Choose **Portrait 9:16** to crop the center of the video for vertical output.
- For YouTube URLs, choose **Faster · up to 720p** to limit download size or **Best available** to keep the highest available resolution. Fragmented downloads use up to four concurrent requests.
- Choose **Fast** for stream-copy splitting, which is quick but may align clip boundaries to keyframes. Choose **Precise** to re-encode with H.264/AAC for more accurate boundaries and broad MP4 compatibility. Fast mode automatically re-encodes a clip if stream-copy output fails.
- When processing finishes, download clips individually or use **Download all (.zip)**. Use **Clear session** to remove the job's source, clips, and archive.

The upload limit defaults to 512 MB. Set `CLIPFORGE_MAX_UPLOAD_MB` to a positive number before starting the server to change it. `PORT` changes the local HTTP port (default `5000`).

## Troubleshooting

- **FFmpeg/FFprobe not found:** Install FFmpeg, add its `bin` directory to `PATH`, and restart the terminal and app. Verify both `ffmpeg -version` and `ffprobe -version`.
- **Python or pip not found:** Reinstall Python 3.10+ with the PATH option enabled, then reopen the terminal.
- **URL download fails:** Only public YouTube and youtu.be URLs are accepted. Check that the video is accessible without signing in and that downloading is permitted. Some videos may be unavailable to yt-dlp or blocked by their publisher.
- **YouTube player-response error:** ClipForge installs yt-dlp's nightly build and uses browser-like TLS requests. Redeploy after changing `requirements.txt`. If YouTube still returns `Failed to extract any player response` or HTTP 403/429, the hosting provider's outbound network may be blocked or rate-limited; no extractor setting can override an IP-level restriction. For hosted URL downloads, configure `YTDLP_PROXY` in the service environment with a proxy YouTube accepts (an ISP/residential egress is more likely to work than another datacenter IP). Keep proxy credentials in the host's environment settings, never in source control. Without a proxy, run ClipForge locally for URL downloads or upload a copy of the video to the hosted app.
- **JavaScript runtime warning:** Install Node.js 22+ or Deno 2.3+, restart ClipForge, and run `python -m pip install -r requirements.txt` to install yt-dlp's default challenge-solver dependency. URL failures now include yt-dlp's specific reason (for example unavailable video, sign-in restriction, or rate limit).
- **Upload rejected:** Confirm the file extension is supported and the file is within the configured upload limit. FFprobe must be able to read a valid video stream.
- **Precise processing is slow:** Re-encoding is CPU-intensive. Choose Fast mode when approximate keyframe-based boundaries are acceptable.
- **Port is already in use:** Set a different `PORT` value before starting, for example `set PORT=5001`.

## Tests

Run the API and processing-flow tests with:

```bat
python -m unittest -v
```

End-to-end splitting and URL download additionally require working FFmpeg/FFprobe and, for URL downloads, an accessible video plus internet connectivity.
