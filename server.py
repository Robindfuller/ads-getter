#!/usr/bin/env python3
"""Classic TV Ads downloader - local web UI with filtering, preview, download + auto-process."""

import json
import re
import subprocess
import threading
import time
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse

HOST = "127.0.0.1"
PORT = 8888
ADS_JSON = Path("./ads.json")
SETTINGS_JSON = Path("./settings.json")

DEFAULT_SETTINGS = {
    "download_dir": str(Path("./videos").resolve()),
    "processed_dir": str(Path("./processed").resolve()),
    "trim_start": 7.0,
    "trim_end": 0.0,
    "crop_top": 0,
    "crop_bottom": 0,
    "crop_left": 0,
    "crop_right": 0,
    "output_width": 0,
    "output_height": 0,
    "crf": 23,
    "preset": "medium",
    "audio_bitrate": "128k",
    "freeze_end": 0.0,
    "auto_process": True,
}


def get_download_dir() -> Path:
    return Path(load_settings().get("download_dir", DEFAULT_SETTINGS["download_dir"]))


def get_processed_dir() -> Path:
    return Path(load_settings().get("processed_dir", DEFAULT_SETTINGS["processed_dir"]))

# ── Single unified queue ─────────────────────────────────────────────────────
# Statuses: queued -> downloading -> downloaded -> processing -> complete
#           (or "error" at any point)
lock = threading.Lock()
queue: list[dict] = []  # [{url, name, filename, status, error?}]
queue_running = False
queue_paused = False


def filename_from_url(url: str) -> str:
    return Path(urlparse(url).path).name


def load_settings() -> dict:
    if SETTINGS_JSON.exists():
        try:
            return {**DEFAULT_SETTINGS, **json.loads(SETTINGS_JSON.read_text())}
        except Exception:
            pass
    return dict(DEFAULT_SETTINGS)


def save_settings(settings: dict):
    SETTINGS_JSON.write_text(json.dumps(settings, indent=2))


def get_duration(filepath: Path) -> float:
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(filepath)],
            capture_output=True, text=True, timeout=10,
        )
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def build_ffmpeg_cmd(input_path: Path, output_path: Path, settings: dict) -> list[str]:
    cmd = ["ffmpeg", "-y"]
    trim_start = float(settings.get("trim_start", 0))
    if trim_start > 0:
        cmd += ["-ss", str(trim_start)]
    cmd += ["-i", str(input_path)]

    vf = []
    ct = int(settings.get("crop_top", 0))
    cb = int(settings.get("crop_bottom", 0))
    cl = int(settings.get("crop_left", 0))
    cr = int(settings.get("crop_right", 0))
    if ct or cb or cl or cr:
        vf.append(f"crop=iw-{cl}-{cr}:ih-{ct}-{cb}:{cl}:{ct}")

    ow = int(settings.get("output_width", 0))
    oh = int(settings.get("output_height", 0))
    if ow > 0 or oh > 0:
        w = str(ow) if ow > 0 else "-2"
        h = str(oh) if oh > 0 else "-2"
        vf.append(f"scale={w}:{h}")

    freeze = float(settings.get("freeze_end", 0))
    if freeze > 0:
        # tpad: freeze last frame for N seconds, also pad audio with silence
        vf.append(f"tpad=stop_mode=clone:stop_duration={freeze}")
        af = [f"apad=pad_dur={freeze}"]

    if vf:
        cmd += ["-vf", ",".join(vf)]
    if freeze > 0:
        cmd += ["-af", ",".join(af)]

    cmd += [
        "-c:v", "libx264",
        "-crf", str(int(settings.get("crf", 23))),
        "-preset", settings.get("preset", "medium"),
        "-c:a", "aac",
        "-b:a", settings.get("audio_bitrate", "128k"),
        "-movflags", "+faststart",
    ]
    cmd.append(str(output_path))
    return cmd


def worker():
    """Single worker: picks up items, downloads them, then processes them."""
    global queue_running

    while queue_running:
        if queue_paused:
            time.sleep(0.5)
            continue

        item = None
        with lock:
            for entry in queue:
                if entry["status"] == "queued":
                    entry["status"] = "downloading"
                    item = entry
                    break
                elif entry["status"] == "downloaded":
                    # Ready for processing
                    settings = load_settings()
                    if settings.get("auto_process", True):
                        entry["status"] = "processing"
                        item = entry
                        break
                    else:
                        entry["status"] = "complete"

        if item is None:
            time.sleep(0.5)
            continue

        if item["status"] == "downloading":
            do_download(item)
        elif item["status"] == "processing":
            do_process(item)


def do_download(item: dict):
    get_download_dir().mkdir(parents=True, exist_ok=True)
    dest = get_download_dir() / item["filename"]
    if dest.exists():
        with lock:
            item["status"] = "downloaded"
        return

    try:
        proc = subprocess.Popen(
            ["wget", "--no-verbose", "-O", str(dest), item["url"]],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        proc.wait()
        with lock:
            if proc.returncode == 0:
                item["status"] = "downloaded"
            else:
                item["status"] = "error"
                item["error"] = "Download failed"
                # Clean up partial file
                if dest.exists():
                    dest.unlink()
    except Exception as e:
        with lock:
            item["status"] = "error"
            item["error"] = str(e)


def do_process(item: dict):
    settings = load_settings()
    get_processed_dir().mkdir(parents=True, exist_ok=True)
    src = get_download_dir() / item["filename"]
    dest = get_processed_dir() / item["filename"]

    if dest.exists():
        with lock:
            item["status"] = "complete"
        return

    if not src.exists():
        with lock:
            item["status"] = "error"
            item["error"] = "Source file missing"
        return

    try:
        trim_start = float(settings.get("trim_start", 0))
        trim_end = float(settings.get("trim_end", 0))
        cmd = build_ffmpeg_cmd(src, dest, settings)

        if trim_end > 0:
            duration = get_duration(src)
            if duration > 0:
                effective = duration - trim_start - trim_end
                if effective > 0:
                    idx = cmd.index(str(src)) + 1
                    cmd[idx:idx] = ["-t", f"{effective:.3f}"]

        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        proc.wait()
        with lock:
            if proc.returncode == 0:
                item["status"] = "complete"
            else:
                item["status"] = "error"
                item["error"] = "Processing failed"
                if dest.exists():
                    dest.unlink()
    except Exception as e:
        with lock:
            item["status"] = "error"
            item["error"] = str(e)


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", len(body))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(n)) if n else {}

    def _serve_video(self, directory: Path, prefix: str):
        filename = self.path[len(prefix):]
        filepath = directory / filename
        if not (filepath.exists() and filepath.suffix == ".mp4"):
            self.send_error(404)
            return
        size = filepath.stat().st_size
        rh = self.headers.get("Range")
        if rh:
            m = re.match(r"bytes=(\d+)-(\d*)", rh)
            if m:
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
                length = end - start + 1
                self.send_response(206)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Content-Length", length)
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                with open(filepath, "rb") as f:
                    f.seek(start)
                    self.wfile.write(f.read(length))
                return
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", size)
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        with open(filepath, "rb") as f:
            self.wfile.write(f.read())

    def do_GET(self):
        if self.path == "/":
            self.path = "/index.html"
            return super().do_GET()
        if self.path == "/api/ads":
            return self._json(json.loads(ADS_JSON.read_text()))
        if self.path == "/api/queue":
            with lock:
                return self._json({"items": queue, "paused": queue_paused})
        if self.path == "/api/downloaded":
            files = {f.name for f in get_download_dir().iterdir() if f.suffix == ".mp4"} if get_download_dir().exists() else set()
            return self._json(sorted(files))
        if self.path == "/api/processed":
            files = {f.name for f in get_processed_dir().iterdir() if f.suffix == ".mp4"} if get_processed_dir().exists() else set()
            return self._json(sorted(files))
        if self.path == "/api/settings":
            return self._json(load_settings())
        if self.path.startswith("/api/video-info/"):
            filename = self.path[len("/api/video-info/"):]
            filepath = get_download_dir() / filename
            if filepath.exists():
                try:
                    r = subprocess.run(
                        ["ffprobe", "-v", "error", "-select_streams", "v:0",
                         "-show_entries", "stream=width,height,duration",
                         "-show_entries", "format=duration,size",
                         "-of", "json", str(filepath)],
                        capture_output=True, text=True, timeout=10,
                    )
                    info = json.loads(r.stdout)
                    stream = info.get("streams", [{}])[0]
                    fmt = info.get("format", {})
                    return self._json({
                        "width": stream.get("width", 0),
                        "height": stream.get("height", 0),
                        "duration": float(fmt.get("duration", stream.get("duration", 0))),
                        "size": int(fmt.get("size", 0)),
                    })
                except Exception:
                    pass
            self.send_error(404)
            return
        if self.path.startswith("/videos/"):
            return self._serve_video(get_download_dir(), "/videos/")
        if self.path.startswith("/processed/"):
            return self._serve_video(get_processed_dir(), "/processed/")
        return super().do_GET()

    def do_POST(self):
        if self.path == "/api/download":
            body = self._body()
            items = body.get("items", [])
            added = 0
            with lock:
                existing = {e["url"] for e in queue}
                for it in items:
                    if it["url"] not in existing:
                        queue.append({
                            "url": it["url"],
                            "name": it["name"],
                            "filename": filename_from_url(it["url"]),
                            "status": "queued",
                        })
                        added += 1
            return self._json({"added": added})

        if self.path == "/api/process":
            # Manually re-process: reset downloaded items back to "downloaded" so worker picks them up
            body = self._body()
            items = body.get("items", [])
            count = 0
            with lock:
                existing_urls = {e["url"] for e in queue}
                for it in items:
                    fn = filename_from_url(it["url"])
                    src = get_download_dir() / fn
                    if not src.exists():
                        continue
                    # Remove processed file so it re-processes
                    dest = get_processed_dir() / fn
                    if dest.exists():
                        dest.unlink()
                    # If already in queue, reset status
                    found = False
                    for entry in queue:
                        if entry["url"] == it["url"]:
                            entry["status"] = "downloaded"
                            entry.pop("error", None)
                            found = True
                            count += 1
                            break
                    if not found:
                        queue.append({
                            "url": it["url"],
                            "name": it["name"],
                            "filename": fn,
                            "status": "downloaded",
                        })
                        count += 1
            return self._json({"processed": count})

        if self.path == "/api/clear-done":
            with lock:
                queue[:] = [e for e in queue if e["status"] not in ("complete", "error")]
            return self._json({"ok": True})

        if self.path == "/api/cancel":
            body = self._body()
            url = body.get("url")
            with lock:
                queue[:] = [e for e in queue if not (e["url"] == url and e["status"] == "queued")]
            return self._json({"ok": True})

        if self.path == "/api/settings":
            body = self._body()
            settings = {**DEFAULT_SETTINGS, **body}
            save_settings(settings)
            return self._json(settings)

        if self.path == "/api/pause":
            global queue_paused
            queue_paused = True
            return self._json({"paused": True})

        if self.path == "/api/resume":
            queue_paused = False
            return self._json({"paused": False})

        self.send_error(404)


def main():
    global queue_running

    if not ADS_JSON.exists():
        print("ads.json not found - run: python3 scrape.py")
        return

    get_download_dir().mkdir(parents=True, exist_ok=True)
    get_processed_dir().mkdir(parents=True, exist_ok=True)
    if not SETTINGS_JSON.exists():
        save_settings(DEFAULT_SETTINGS)

    queue_running = True
    threading.Thread(target=worker, daemon=True).start()

    server = HTTPServer((HOST, PORT), Handler)
    print(f"Server running at http://{HOST}:{PORT}")
    print(f"Downloads: {get_download_dir().resolve()}")
    print(f"Processed: {get_processed_dir().resolve()}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        queue_running = False
        print("\nShutting down.")
        server.server_close()


if __name__ == "__main__":
    main()
