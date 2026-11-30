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
The `yt-dlp[default]` requirement installs yt-dlp's companion challenge scripts. ClipForge detects a supported Node.js or Deno runtime for YouTube extraction; restart the app after installing either runtime.

## Use

- Select **Video URL** for a public HTTPS YouTube or youtu.be URL, or **Upload a file** for a local MP4, MOV, MKV, AVI, or WebM file.
- Choose a preset clip length (30 seconds by default) or a custom whole number of seconds from 1 to 3600.
- Choose to split the whole video, export one start/end segment, or split only a selected range into clips of the chosen length. For example, a 3–40 second range with a 10-second clip length creates four clips, with the last clip shorter.
- Choose **Portrait 9:16** to crop the center of the video for vertical output.
- For YouTube URLs, choose **Faster · up to 720p** to limit download size or **Best available** to keep the highest available resolution. Fragmented downloads use up to four concurrent requests.
- Choose **Fast** for stream-copy splitting, which is quick but may align clip boundaries to keyframes. Choose **Precise** to re-encode with H.264/AAC for more accurate boundaries and broad MP4 compatibility. Fast mode automatically re-encodes a clip if stream-copy output fails.
- When processing finishes, download clips individually or use **Download all (.zip)**. Use **Clear session** to remove the job's source, clips, and archive.

The upload limit defaults to 2048 MB. Set `CLIPFORGE_MAX_UPLOAD_MB` to a positive number before starting the server to change it. `PORT` changes the local HTTP port (default `5000`).

## Troubleshooting

- **FFmpeg/FFprobe not found:** Install FFmpeg, add its `bin` directory to `PATH`, and restart the terminal and app. Verify both `ffmpeg -version` and `ffprobe -version`.
- **Python or pip not found:** Reinstall Python 3.10+ with the PATH option enabled, then reopen the terminal.
- **URL download fails:** Only public YouTube and youtu.be URLs are accepted. Check that the video is accessible without signing in and that downloading is permitted. Some videos may be unavailable to yt-dlp or blocked by their publisher.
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
