#!/usr/bin/env python3
"""
Tanmay Tube — Instagram & YouTube downloader website.

Backend: Flask + yt-dlp + ffmpeg (merge only, never re-encode = fast).
Use it only for content you own or have permission to download.
"""
import os
import re
import shutil
import tempfile
import threading
import time
from collections import defaultdict, deque
from urllib.parse import urlparse

from flask import (Flask, after_this_request, jsonify, request, send_file,
                   send_from_directory)
import yt_dlp

BASE = os.path.dirname(os.path.abspath(__file__))
_static_dir = os.path.join(BASE, "static")
PAGE_DIR = _static_dir if os.path.isfile(os.path.join(_static_dir, "index.html")) else BASE
app = Flask(__name__, static_folder=None)

ALLOWED_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
    "youtu.be", "www.youtu.be",
    "instagram.com", "www.instagram.com",
}
MAX_DURATION = int(os.environ.get("MAX_DURATION_SECONDS", str(3 * 60 * 60)))
COOKIES_FILE = os.environ.get("COOKIES_FILE") or (
    "/etc/secrets/cookies.txt" if os.path.isfile("/etc/secrets/cookies.txt")
    else os.path.join(BASE, "cookies.txt"))

_info_cache = {}
_cache_lock = threading.Lock()
_hits = defaultdict(deque)


def rate_limited(bucket, limit, window=60):
    now = time.time()
    key = (bucket, request.headers.get("X-Forwarded-For", request.remote_addr or "?"))
    q = _hits[key]
    while q and q[0] < now - window:
        q.popleft()
    if len(q) >= limit:
        return True
    q.append(now)
    return False


def validate_url(url):
    if not url or len(url) > 2048:
        return None, "Paste a valid Instagram or YouTube link."
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    host = (urlparse(url).hostname or "").lower()
    if host not in ALLOWED_HOSTS:
        return None, "Only Instagram and YouTube links are supported."
    platform = "instagram" if "instagram" in host else "youtube"
    return (url, platform), None


def ydl_opts(extra=None, player_client=None):
    opts = {
        "quiet": True,
        "noprogress": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "retries": 5,
        "fragment_retries": 10,
        # Speed: parallel fragments + big HTTP chunks, no re-encoding.
        "concurrent_fragment_downloads": 8,
        "http_chunk_size": 10 * 1024 * 1024,
        "extractor_retries": 3,
    }
    if os.path.isfile(COOKIES_FILE):
        opts["cookiefile"] = COOKIES_FILE
    if player_client:
        opts["extractor_args"] = {"youtube": {"player_client": player_client}}
    if extra:
        opts.update(extra)
    return opts


def human_size(n):
    if not n:
        return None
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"


def quality_name(height):
    if not height:
        return "Video"
    if height >= 2160:
        return "4K Ultra HD"
    if height >= 1440:
        return "2K QHD"
    if height >= 1080:
        return "Full HD"
    if height >= 720:
        return "HD"
    return "SD"


def normalise_entry(info, platform):
    formats = info.get("formats") or []
    videos, audios, images = {}, [], []

    for f in formats:
        ext = (f.get("ext") or "").lower()
        vcodec = f.get("vcodec") or "none"
        acodec = f.get("acodec") or "none"
        if ext == "mhtml" or "storyboard" in (f.get("format_note") or "").lower():
            continue
        size = f.get("filesize") or f.get("filesize_approx")
        if not size and f.get("tbr") and info.get("duration"):
            size = int(f["tbr"] * 1000 / 8 * info["duration"])  # estimate
        if vcodec != "none":
            height = f.get("height")
            fps = round(f["fps"]) if f.get("fps") else None
            has_audio = acodec != "none"
            key = (height, fps, ext, has_audio)
            item = {
                "format_id": str(f["format_id"]),
                "ext": ext,
                "height": height,
                "width": f.get("width"),
                "fps": fps,
                "label": (f"{height}p" + (str(fps) if fps and fps > 30 else ""))
                         if height else (f.get("format_note") or "Video"),
                "quality": quality_name(height),
                "has_audio": has_audio,
                "needs_merge": not has_audio,
                "filesize": size,
                "filesize_text": human_size(size),
                "tbr": f.get("tbr"),
            }
            old = videos.get(key)
            if old is None or (item["tbr"] or 0) > (old["tbr"] or 0):
                videos[key] = item
        elif acodec != "none":
            audios.append({
                "format_id": str(f["format_id"]),
                "ext": ext,
                "abr": round(f["abr"]) if f.get("abr") else None,
                "label": f"{round(f['abr'])} kbps" if f.get("abr") else ext.upper(),
                "filesize": size,
                "filesize_text": human_size(size),
            })
        elif ext in ("jpg", "jpeg", "png", "webp") and f.get("url"):
            images.append({
                "format_id": str(f["format_id"]),
                "ext": ext,
                "width": f.get("width"),
                "height": f.get("height"),
                "label": f"{f.get('width') or '?'}×{f.get('height') or '?'}",
                "filesize": size,
                "filesize_text": human_size(size),
            })

    # Instagram photo posts often expose a single direct image URL.
    if platform == "instagram" and not videos and not images and info.get("url"):
        ext = os.path.splitext(urlparse(info["url"]).path)[1].lstrip(".").lower() or "jpg"
        if ext in ("jpg", "jpeg", "png", "webp"):
            images.append({
                "format_id": "best", "ext": ext,
                "width": info.get("width"), "height": info.get("height"),
                "label": f"{info.get('width') or '?'}×{info.get('height') or '?'}",
                "filesize": None, "filesize_text": None,
            })

    # Collapse same label+container duplicates, keeping the best bitrate.
    by_label = {}
    for v in videos.values():
        k = (v["label"], v["ext"], v["has_audio"])
        if k not in by_label or (v["tbr"] or 0) > (by_label[k]["tbr"] or 0):
            by_label[k] = v
    video_list = sorted(
        by_label.values(),
        key=lambda v: (-(v["height"] or 0), -(v["fps"] or 0),
                       0 if v["ext"] == "mp4" else 1, -(v["tbr"] or 0)),
    )
    # Keep best audio per bitrate/ext, highest first.
    seen, audio_list = set(), []
    for a in sorted(audios, key=lambda a: -(a["abr"] or 0)):
        k = (a["abr"], a["ext"])
        if k not in seen:
            seen.add(k)
            audio_list.append(a)

    return {
        "id": info.get("id"),
        "title": info.get("title") or "Untitled",
        "thumbnail": info.get("thumbnail"),
        "duration": info.get("duration"),
        "uploader": info.get("uploader") or info.get("channel"),
        "videos": video_list,
        "audios": audio_list[:6],
        "images": images,
    }


def extract(url, platform):
    with _cache_lock:
        hit = _info_cache.get(url)
        if hit and time.time() - hit[0] < 300:
            return hit[1]
    clients = [None, ["tv"], ["android_vr"], ["ios"]] if platform == "youtube" else [None]
    info, last_exc = None, None
    for client in clients:
        try:
            with yt_dlp.YoutubeDL(ydl_opts({"skip_download": True}, client)) as ydl:
                info = ydl.extract_info(url, download=False)
            if info and (info.get("formats") or info.get("entries")):
                break
            info = None
        except Exception as exc:
            last_exc = exc
    if info is None and last_exc is not None:
        raise last_exc
    if info is None:
        raise ValueError("Could not read this link. It may be private or removed.")
    entries = [e for e in (info.get("entries") or []) if e] or [info]
    items = [normalise_entry(e, platform) for e in entries[:10]]
    if not any(i["videos"] or i["audios"] or i["images"] for i in items):
        raise ValueError("No downloadable media found at this link.")
    result = {
        "platform": platform,
        "title": info.get("title") or items[0]["title"],
        "thumbnail": info.get("thumbnail") or items[0]["thumbnail"],
        "duration": info.get("duration") or items[0]["duration"],
        "uploader": info.get("uploader") or items[0]["uploader"],
        "items": items,
    }
    with _cache_lock:
        _info_cache[url] = (time.time(), result)
    return result


@app.after_request
def cors(resp):
    # Allow the htdocs-hosted frontend to call this backend.
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    resp.headers["Access-Control-Expose-Headers"] = "Content-Disposition, Content-Length"
    return resp


@app.get("/")
def index():
    return send_from_directory(PAGE_DIR, "index.html")


@app.get("/config.js")
def config_js():
    return send_from_directory(PAGE_DIR, "config.js")


@app.get("/health")
def health():
    return jsonify(ok=True, ffmpeg=bool(shutil.which("ffmpeg")))


@app.post("/api/info")
def api_info():
    if rate_limited("info", 30):
        return jsonify(error="Too many requests. Wait a minute and try again."), 429
    parsed, err = validate_url((request.get_json(silent=True) or {}).get("url", ""))
    if err:
        return jsonify(error=err), 400
    url, platform = parsed
    try:
        return jsonify(extract(url, platform))
    except Exception as exc:  # yt-dlp raises many error types
        msg = str(exc)
        if "login" in msg.lower() or "cookies" in msg.lower() or "private" in msg.lower():
            msg = ("Instagram is asking for login for this post. Public posts work "
                   "directly; for login-walled posts the site owner can add a "
                   "cookies.txt file on the server (see README).")
        elif "sign in to confirm" in msg.lower() or "bot" in msg.lower():
            msg = ("YouTube is rate-limiting this server right now. Try again in a "
                   "few minutes, or add cookies.txt on the server (see README).")
        else:
            msg = "Could not fetch this link. Check it is public and try again."
        return jsonify(error=msg, detail=str(exc).splitlines()[0][:220]), 502


@app.post("/api/download")
def api_download():
    if rate_limited("download", 20):
        return jsonify(error="Too many downloads. Wait a minute and try again."), 429
    data = request.get_json(silent=True) or {}
    parsed, err = validate_url(data.get("url", ""))
    if err:
        return jsonify(error=err), 400
    url, platform = parsed
    format_id = str(data.get("format_id") or "best")
    kind = data.get("kind") or "video"          # video | audio | image | mp3
    needs_merge = bool(data.get("needs_merge"))
    ext = re.sub(r"[^a-z0-9]", "", str(data.get("ext") or "mp4").lower()) or "mp4"
    if not re.fullmatch(r"[A-Za-z0-9_+\-.]{1,64}", format_id):
        return jsonify(error="Invalid quality selected."), 400

    tmp = tempfile.mkdtemp(prefix="tanmay-tube-")
    try:
        if kind == "mp3":
            selector = "bestaudio/best"
            post = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                     "preferredquality": "192"}]
            merge_fmt = None
        elif kind == "audio" or kind == "image":
            selector, post, merge_fmt = format_id, [], None
        elif needs_merge:
            # Video-only stream (1080p+) + best audio, merged without re-encoding.
            selector = f"{format_id}+bestaudio[ext=m4a]/{format_id}+bestaudio/best"
            post, merge_fmt = [], ("mp4" if ext == "mp4" else "mkv")
        else:
            selector, post, merge_fmt = format_id, [], None

        opts = ydl_opts({
            "format": selector,
            "outtmpl": os.path.join(tmp, "%(title).80s [%(id)s].%(ext)s"),
            "merge_output_format": merge_fmt,
            "postprocessors": post,
            "match_filter": yt_dlp.utils.match_filter_func(
                f"duration < {MAX_DURATION}"),
        })
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
        if info is None:
            raise ValueError("Download was blocked (video too long or unavailable).")
        files = [os.path.join(tmp, f) for f in os.listdir(tmp)
                 if os.path.isfile(os.path.join(tmp, f))]
        if not files:
            raise ValueError("Download produced no file. Try another quality.")
        path = max(files, key=os.path.getsize)

        @after_this_request
        def _cleanup(resp):
            shutil.rmtree(tmp, ignore_errors=True)
            return resp

        return send_file(path, as_attachment=True,
                         download_name=os.path.basename(path),
                         conditional=True)  # Range support = resumable, fast
    except Exception as exc:
        shutil.rmtree(tmp, ignore_errors=True)
        msg = str(exc)
        if "too long" in msg.lower() or "duration" in msg.lower():
            msg = f"This video is longer than the {MAX_DURATION // 3600} hour limit."
        else:
            msg = "Download failed. Try another quality, or try again in a minute."
        return jsonify(error=msg), 502


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), threaded=True)
