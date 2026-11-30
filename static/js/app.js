(() => {
  const urlTab = document.getElementById("url-tab");
  const uploadTab = document.getElementById("upload-tab");
  const urlPanel = document.getElementById("url-panel");
  const uploadPanel = document.getElementById("upload-panel");
  const fileInput = document.getElementById("video-file");
  const fileLabel = document.getElementById("file-label");
  const dropZone = document.getElementById("drop-zone");
  const durationSelect = document.getElementById("clip-duration");
  const customDurationWrap = document.getElementById("custom-duration-wrap");
  const customDuration = document.getElementById("custom-duration");
  const modeSelect = document.getElementById("processing-mode");
  const modeNote = document.getElementById("mode-note");
  const segmentMode = document.getElementById("segment-mode");
  const segmentStartWrap = document.getElementById("segment-start-wrap");
  const segmentEndWrap = document.getElementById("segment-end-wrap");
  const segmentControls = [segmentStartWrap, segmentEndWrap];
  const clipDurationSetting = document.getElementById("clip-duration-setting");
  const qualitySetting = document.getElementById("download-quality-setting");
  const aspectSelect = document.getElementById("aspect-ratio");
  const qualitySelect = document.getElementById("download-quality");
  const staleNote = document.getElementById("stale-note");
  const startButton = document.getElementById("start-button");
  const progressCard = document.getElementById("progress-card");
  const clearButton = document.getElementById("clear-button");
  const toast = document.getElementById("toast");
  let sourceMode = "url";
  let selectedFile = null;
  let currentJobId = null;
  let pollTimer = null;
  let toastTimer = null;

  function fieldValue(id, fallback = "") {
    return document.getElementById(id)?.value ?? fallback;
  }

  function markResultsStale() {
    if (startButton.disabled || document.getElementById("result-heading").textContent !== "Your clips are ready") return;
    document.getElementById("result-heading").textContent = "Settings changed";
    staleNote.classList.remove("hidden");
    document.getElementById("video-info").classList.add("hidden");
    document.getElementById("clips-section").classList.add("hidden");
  }

  [durationSelect, customDuration, modeSelect, segmentMode, aspectSelect, qualitySelect,
    document.getElementById("start-time"), document.getElementById("end-time"),
    document.getElementById("video-url")].forEach((control) => {
    control?.addEventListener("change", markResultsStale);
  });

  function showToast(message) {
    toast.textContent = message;
    toast.classList.add("visible");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toast.classList.remove("visible"), 3200);
  }

  function setSource(mode) {
    markResultsStale();
    sourceMode = mode;
    const urlActive = mode === "url";
    urlTab.classList.toggle("active", urlActive);
    uploadTab.classList.toggle("active", !urlActive);
    urlTab.setAttribute("aria-selected", String(urlActive));
    uploadTab.setAttribute("aria-selected", String(!urlActive));
    urlPanel.classList.toggle("hidden", !urlActive);
    uploadPanel.classList.toggle("hidden", urlActive);
    qualitySetting.classList.toggle("hidden", !urlActive);
  }
  urlTab.addEventListener("click", () => setSource("url"));
  uploadTab.addEventListener("click", () => setSource("upload"));
  urlPanel.addEventListener("submit", (event) => {
    event.preventDefault();
    startJob();
  });

  durationSelect.addEventListener("change", () => {
    customDurationWrap.classList.toggle("hidden", durationSelect.value !== "custom");
  });
  function updateModeNote() {
    if (segmentMode.value !== "split") {
      modeNote.textContent = "Selected ranges are re-encoded for accurate timing. Portrait 9:16 also re-encodes.";
    } else if (aspectSelect?.value === "9:16") {
      modeNote.textContent = "Portrait 9:16 is cropped and re-encoded. Fast mode applies to original-shape whole-video splits.";
    } else {
      modeNote.textContent = modeSelect.value === "fast"
        ? "Fast copies video without re-encoding. Clip boundaries may align to nearby keyframes."
        : "Precise re-encodes clips for accurate boundaries and broadly compatible MP4 playback.";
    }
  }
  modeSelect.addEventListener("change", updateModeNote);
  aspectSelect?.addEventListener("change", updateModeNote);
  segmentMode.addEventListener("change", () => {
    const selected = segmentMode.value === "selected";
    const rangeExport = segmentMode.value === "range";
    segmentControls.forEach((control) => control.classList.toggle("hidden", !(selected || rangeExport)));
    clipDurationSetting.classList.toggle("hidden", selected);
    document.getElementById("segment-note").textContent = selected
      ? "One clip will be exported from your start time to your end time."
      : rangeExport
        ? "Split only this time range into clips using the duration below; the last clip may be shorter."
        : "Split the complete video into clips using the duration below.";
    updateModeNote();
  });

  function useFile(file) {
    if (!file) return;
    markResultsStale();
    selectedFile = file;
    fileLabel.textContent = file.name;
    fileLabel.classList.add("selected-file");
  }
  dropZone.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => useFile(fileInput.files[0]));
  ["dragenter", "dragover"].forEach((eventName) => {
    dropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dropZone.classList.add("dragging");
    });
  });
  ["dragleave", "drop"].forEach((eventName) => {
    dropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dropZone.classList.remove("dragging");
    });
  });
  dropZone.addEventListener("drop", (event) => useFile(event.dataTransfer.files[0]));

  function selectedDuration() {
    const value = durationSelect.value === "custom" ? customDuration.value : durationSelect.value;
    const duration = Number(value);
    if (!Number.isInteger(duration) || duration < 1 || duration > 3600) {
      throw new Error("Choose a whole-number clip duration between 1 and 3600 seconds.");
    }
    return duration;
  }

  function unexpectedResponseMessage(status) {
    return `ClipForge received a non-JSON response (HTTP ${status}). The server may be restarting or its deployment may have failed. Check the Render deploy and runtime logs, then try again.`;
  }

  async function readResponse(response) {
    let data;
    try {
      data = JSON.parse(await response.text());
    } catch {
      throw new Error(unexpectedResponseMessage(response.status));
    }
    if (!response.ok) throw new Error(data.error || "The request could not be completed.");
    return data;
  }

  function uploadFile(formData) {
    return new Promise((resolve, reject) => {
      const request = new XMLHttpRequest();
      request.open("POST", "/api/jobs/upload");
      request.upload.addEventListener("progress", (event) => {
        if (!event.lengthComputable) return;
        const progress = Math.min(19, Math.round((event.loaded / event.total) * 19));
        document.getElementById("status-message").textContent = "Uploading video…";
        document.getElementById("progress-value").textContent = `${progress}%`;
        document.getElementById("progress-bar").style.width = `${progress}%`;
      });
      request.addEventListener("load", () => {
        let data;
        try {
          data = JSON.parse(request.responseText);
        } catch {
          reject(new Error(unexpectedResponseMessage(request.status)));
          return;
        }
        if (request.status < 200 || request.status >= 300) {
          reject(new Error(data.error || "The upload could not be completed."));
          return;
        }
        resolve(data);
      });
      request.addEventListener("error", () => {
        reject(new Error("The upload failed. Check your connection and try again."));
      });
      request.addEventListener("abort", () => {
        reject(new Error("The upload was cancelled."));
      });
      request.send(formData);
    });
  }

  async function startJob() {
    let clipDuration;
    const startTime = Number(fieldValue("start-time", "0"));
    const endTime = Number(fieldValue("end-time", "15"));
    try {
      clipDuration = selectedDuration();
      if (segmentMode.value !== "split" && (!Number.isFinite(startTime) || !Number.isFinite(endTime) || startTime < 0 || endTime <= startTime)) {
        throw new Error("End time must be greater than start time, and start cannot be negative.");
      }
    } catch (error) {
      showToast(error.message);
      return;
    }

    startButton.disabled = true;
    startButton.querySelector("span").textContent = "Starting…";
    document.getElementById("error-message").classList.add("hidden");
    progressCard.classList.remove("hidden");
    document.getElementById("result-heading").textContent = "Preparing your video";
    staleNote.classList.add("hidden");
    document.getElementById("video-info").classList.add("hidden");
    document.getElementById("clips-section").classList.add("hidden");
    document.getElementById("progress-area").classList.remove("hidden");
    document.getElementById("progress-bar").style.width = "0%";
    document.getElementById("progress-value").textContent = "0%";
    document.getElementById("status-message").textContent = "Starting…";

    try {
      let job;
      if (sourceMode === "url") {
        const url = fieldValue("video-url").trim();
        if (!url) throw new Error("Enter a video URL.");
        document.getElementById("status-message").textContent = "Connecting to ClipForge…";
        const controller = new AbortController();
        const requestTimer = window.setTimeout(() => controller.abort(), 45000);
        try {
          const response = await fetch("/api/jobs/url", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            signal: controller.signal,
            body: JSON.stringify({
              url,
              clip_duration: clipDuration,
              mode: modeSelect.value,
              aspect: aspectSelect?.value || "original",
              segment_mode: segmentMode.value,
              start_time: startTime,
              end_time: endTime,
              download_quality: qualitySelect?.value || "faster",
            }),
          });
          job = await readResponse(response);
        } catch (error) {
          if (error.name === "AbortError") {
            throw new Error("ClipForge did not accept the job within 45 seconds. Restart the local server and check its terminal for errors.");
          }
          throw error;
        } finally {
          window.clearTimeout(requestTimer);
        }
      } else {
        if (!selectedFile) throw new Error("Choose a video file to upload.");
        const formData = new FormData();
        formData.append("video", selectedFile);
        formData.append("clip_duration", clipDuration);
        formData.append("mode", modeSelect.value);
        formData.append("aspect", aspectSelect?.value || "original");
        formData.append("segment_mode", segmentMode.value);
        formData.append("start_time", fieldValue("start-time", "0"));
        formData.append("end_time", fieldValue("end-time", "15"));
        job = await uploadFile(formData);
      }
      currentJobId = job.id;
      startPolling();
    } catch (error) {
      startButton.disabled = false;
      startButton.querySelector("span").textContent = "Split my video";
      document.getElementById("result-heading").textContent = "Couldn’t start";
      showError(error.message);
    }
  }

  function showError(message) {
    const errorBox = document.getElementById("error-message");
    errorBox.textContent = message;
    errorBox.classList.remove("hidden");
    document.getElementById("progress-area").classList.add("hidden");
  }

  function formatDuration(seconds) {
    if (!Number.isFinite(seconds)) return "—";
    const whole = Math.max(0, Math.round(seconds));
    const hours = Math.floor(whole / 3600);
    const minutes = Math.floor((whole % 3600) / 60);
    const remaining = whole % 60;
    if (hours) return `${hours}h ${String(minutes).padStart(2, "0")}m`;
    return `${minutes}m ${String(remaining).padStart(2, "0")}s`;
  }

  function renderClips(clips) {
    const list = document.getElementById("clip-list");
    list.replaceChildren();
    clips.forEach((clip) => {
      const row = document.createElement("div");
      row.className = "clip-row";
      const number = document.createElement("span");
      number.className = "clip-number";
      number.textContent = String(clip.number).padStart(3, "0");
      const details = document.createElement("div");
      details.className = "clip-details";
      const filename = document.createElement("strong");
      filename.textContent = clip.filename;
      const metadata = document.createElement("span");
      metadata.textContent = `${formatDuration(clip.duration)} · ${clip.mode === "fast" ? "Fast" : "Precise"} · MP4`;
      details.append(filename, metadata);
      const download = document.createElement("a");
      download.className = "clip-download";
      download.href = clip.download_url;
      download.download = clip.filename;
      download.innerHTML = '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M8 2v7m0 0 2.5-2.5M8 9 5.5 6.5M3 10v2.5A1.5 1.5 0 0 0 4.5 14h7a1.5 1.5 0 0 0 1.5-1.5V10" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"/></svg> Download';
      row.append(number, details, download);
      list.append(row);
    });
  }

  function updateJob(job) {
    document.getElementById("status-message").textContent = job.status_message;
    document.getElementById("progress-value").textContent = `${job.progress}%`;
    document.getElementById("progress-bar").style.width = `${job.progress}%`;
    if (job.title && job.duration !== null) {
      document.getElementById("video-info").classList.remove("hidden");
      document.getElementById("video-title").textContent = job.title;
      const expected = job.clips_total ? ` · ${job.clips_total} clips` : "";
      const rangeInfo = job.segment
        ? ` · ${job.segment[0]}–${job.segment[1]} sec selected`
        : "";
      document.getElementById("video-meta").textContent = `${formatDuration(job.duration)}${expected}`;
      document.getElementById("video-meta").textContent += rangeInfo;
    }
    if (job.clips && job.clips.length) renderClips(job.clips);
    if (job.status === "completed") {
      stopPolling();
      startButton.disabled = false;
      startButton.querySelector("span").textContent = "Split my video";
      document.getElementById("result-heading").textContent = "Your clips are ready";
      staleNote.classList.add("hidden");
      document.getElementById("progress-area").classList.add("hidden");
      document.getElementById("clips-section").classList.remove("hidden");
      document.getElementById("clip-count-label").textContent = `${job.clips.length} clips · ${formatDuration(job.export_duration ?? job.duration)} exported`;
      document.getElementById("download-zip").href = job.zip_url;
    } else if (job.status === "error") {
      stopPolling();
      startButton.disabled = false;
      startButton.querySelector("span").textContent = "Split my video";
      document.getElementById("result-heading").textContent = "Something went wrong";
      showError(job.error || "Processing failed.");
    }
  }

  async function poll() {
    if (!currentJobId) return;
    try {
      const response = await fetch(`/api/jobs/${currentJobId}`);
      const job = await readResponse(response);
      updateJob(job);
      if (job.status === "completed" || job.status === "error") return;
    } catch (error) {
      stopPolling();
      startButton.disabled = false;
      startButton.querySelector("span").textContent = "Split my video";
      showError(error.message);
      return;
    }
    pollTimer = window.setTimeout(poll, 850);
  }

  function startPolling() {
    stopPolling();
    poll();
  }
  function stopPolling() {
    window.clearTimeout(pollTimer);
    pollTimer = null;
  }

  startButton.addEventListener("click", startJob);
  clearButton.addEventListener("click", async () => {
    if (!currentJobId) {
      progressCard.classList.add("hidden");
      staleNote.classList.add("hidden");
      return;
    }
    clearButton.disabled = true;
    try {
      const response = await fetch(`/api/jobs/${currentJobId}`, { method: "DELETE" });
      await readResponse(response);
      stopPolling();
      currentJobId = null;
      progressCard.classList.add("hidden");
      selectedFile = null;
      fileInput.value = "";
      fileLabel.innerHTML = 'Drop your video here, or <span>browse files</span>';
      showToast("Session and generated files cleared.");
    } catch (error) {
      showToast(error.message);
    } finally {
      clearButton.disabled = false;
    }
  });
})();
