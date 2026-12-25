import os
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Literal

import httpx
import yt_dlp
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.security import APIKeyHeader
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, HttpUrl

from .proxy import start_proxy

API_KEY = os.environ.get("API_KEY", "")
MAX_BYTES = int(os.environ.get("MAX_FILE_MB", "500")) * 1024 * 1024
MAX_SECONDS = int(os.environ.get("DOWNLOAD_TIMEOUT_SECONDS", "600"))
MAX_CONCURRENT = int(os.environ.get("MAX_CONCURRENT_DOWNLOADS", "3"))

# Nothing may bypass the public-address filter.
os.environ.pop("no_proxy", None)
os.environ.pop("NO_PROXY", None)
PROXY = start_proxy()
slots = threading.BoundedSemaphore(MAX_CONCURRENT)

# Files waiting to be saved from the website: token -> (path, folder).
LINK_MINUTES = 10
MAX_LINKS = 6
links: dict[str, tuple[Path, Path]] = {}
links_lock = threading.Lock()
STATIC = Path(__file__).parent / "static"

app = FastAPI(title="LYNO DOWN", version="1.1.0")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_key(key: str | None = Depends(key_header)):
    if not API_KEY:
        raise HTTPException(503, "API_KEY is not set on the server")
    if not key or not secrets.compare_digest(key.encode(), API_KEY.encode()):
        raise HTTPException(401, "Missing or invalid X-API-Key header")


class InfoRequest(BaseModel):
    url: HttpUrl


class DownloadRequest(InfoRequest):
    type: Literal["video", "audio", "file"] = "video"
    max_height: Literal[360, 480, 720, 1080, 1440, 2160] = 1080


def ydl_options(**extra) -> dict:
    return {
        "proxy": PROXY,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "retries": 3,
        "cachedir": False,
        "hls_prefer_native": True,
        **extra,
    }


def error_text(error: Exception) -> str:
    return str(error).removeprefix("ERROR: ")


# YouTube bot-checks server addresses now and then, and not for every player
# client. None is yt-dlp's default set.
YOUTUBE_CLIENTS = (None, "web_embedded", "tv_simply", "android_vr", None)


def extract(options: dict, url: str, download: bool) -> dict:
    for attempt, client in enumerate(YOUTUBE_CLIENTS, 1):
        if client:
            options = {**options, "extractor_args": {"youtube": {"player_client": [client]}}}
        else:
            options = {k: v for k, v in options.items() if k != "extractor_args"}
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                return ydl.extract_info(url, download=download)
        except yt_dlp.utils.DownloadError as error:
            if "not a bot" not in str(error) or attempt == len(YOUTUBE_CLIENTS):
                raise


@app.get("/", include_in_schema=False)
def root():
    return FileResponse(STATIC / "index.html")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/v1/info", dependencies=[Depends(require_key)])
def info(body: InfoRequest):
    try:
        data = extract(ydl_options(extract_flat="in_playlist", playlistend=50), str(body.url), download=False)
    except yt_dlp.utils.DownloadError as error:
        raise HTTPException(422, error_text(error))

    result = {k: data.get(k) for k in ("title", "extractor", "webpage_url", "duration", "uploader", "thumbnail")}
    if data.get("entries") is not None:
        result["type"] = "playlist"
        result["entries"] = [{"title": e.get("title"), "url": e.get("url")} for e in data["entries"]]
    else:
        result["type"] = "media"
        result["formats"] = [
            {k: f.get(k) for k in ("format_id", "ext", "width", "height", "vcodec", "acodec", "filesize")}
            for f in data.get("formats") or [data]
        ]
    return result


def download_file(url: str, folder: Path) -> Path:
    """Fetch the URL as it is: documents, images, archives, pages."""
    deadline = time.monotonic() + MAX_SECONDS
    try:
        with httpx.Client(proxy=PROXY, trust_env=False, follow_redirects=True, timeout=30) as client:
            with client.stream("GET", url) as response:
                if response.reason_phrase == "Blocked address":
                    raise HTTPException(422, "That address is not allowed")
                if response.is_error:
                    raise HTTPException(422, f"The site answered {response.status_code}")
                name = Path(response.url.path).name[-150:].lstrip(".") or "download"
                target = folder / name.replace("\x00", "")
                size = 0
                with target.open("wb") as out:
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > MAX_BYTES:
                            raise HTTPException(413, "File is larger than the size limit")
                        if time.monotonic() > deadline:
                            raise HTTPException(504, "Download took too long")
                        out.write(chunk)
                return target
    except httpx.HTTPError as error:
        raise HTTPException(422, f"Could not fetch the URL: {error}")


def download_media(body: DownloadRequest, folder: Path) -> Path:
    deadline = time.monotonic() + MAX_SECONDS
    exceeded: list[HTTPException] = []
    sizes: dict[str, int] = {}

    def enforce_limits(progress):
        sizes[progress.get("filename", "")] = progress.get("downloaded_bytes") or 0
        if sum(sizes.values()) > MAX_BYTES:
            exceeded.append(HTTPException(413, "File is larger than the size limit"))
        elif time.monotonic() > deadline:
            exceeded.append(HTTPException(504, "Download took too long"))
        if exceeded:
            raise yt_dlp.utils.DownloadCancelled()

    options = ydl_options(
        outtmpl=str(folder / "%(title).100B [%(id).50B].%(ext)s"),
        max_filesize=MAX_BYTES,
        progress_hooks=[enforce_limits],
        match_filter=yt_dlp.utils.match_filter_func("!is_live"),
        extract_flat="in_playlist",
    )
    # RTMP, RTSP and MMS would not go through the proxy.
    safe = "[protocol!^=rtmp][protocol!=rtsp][protocol!^=mms]"
    if body.type == "audio":
        options["format"] = f"ba{safe}/b{safe}"
        options["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3"}]
    else:
        height = f"[height<=?{body.max_height}]"
        options["format"] = f"bv*{height}{safe}+ba{safe}/b{height}{safe}"
        options["format_sort"] = ["res", "vcodec:h264", "acodec:aac"]
        options["merge_output_format"] = "mp4/mkv"

    try:
        data = extract(options, str(body.url), download=True)
    except (yt_dlp.utils.DownloadError, yt_dlp.utils.DownloadCancelled) as error:
        if exceeded:
            raise exceeded[0]
        raise HTTPException(422, error_text(error))

    if data.get("_type") == "playlist":
        raise HTTPException(422, "This is a playlist. Call /v1/info and download one entry URL at a time")
    files = [p for p in folder.iterdir() if p.is_file() and p.suffix not in (".part", ".ytdl")]
    if not files:
        raise HTTPException(422, "Nothing was downloaded: the media is live or larger than the size limit")
    result = max(files, key=lambda p: p.stat().st_size)
    if result.stat().st_size > MAX_BYTES:
        raise HTTPException(413, "File is larger than the size limit")
    return result


class TemporaryFileResponse(FileResponse):
    """Delete the download and free its slot, even if the client disconnects."""

    def __init__(self, path: Path, folder: Path):
        super().__init__(path, filename=path.name, media_type="application/octet-stream" if not path.suffix else None)
        self.folder = folder

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            shutil.rmtree(self.folder, ignore_errors=True)
            slots.release()


def fetch_to_folder(body: DownloadRequest) -> tuple[Path, Path]:
    """Download into a new temporary folder, holding one of the slots."""
    if not slots.acquire(blocking=False):
        raise HTTPException(429, "Too many downloads in progress, try again shortly")
    folder = Path(tempfile.mkdtemp(prefix="dl-"))
    try:
        if body.type == "file":
            return download_file(str(body.url), folder), folder
        return download_media(body, folder), folder
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        slots.release()
        raise


@app.post("/v1/download", dependencies=[Depends(require_key)], response_class=FileResponse)
def download(body: DownloadRequest):
    path, folder = fetch_to_folder(body)
    return TemporaryFileResponse(path, folder)


def drop_link(token: str):
    with links_lock:
        entry = links.pop(token, None)
    if entry:
        shutil.rmtree(entry[1], ignore_errors=True)


@app.post("/v1/links", dependencies=[Depends(require_key)])
def create_link(body: DownloadRequest):
    """Download on the server and return a temporary link a browser can save."""
    path, folder = fetch_to_folder(body)
    slots.release()
    token = secrets.token_urlsafe(32)
    with links_lock:
        links[token] = (path, folder)
        oldest = list(links)[:-MAX_LINKS]
    for old in oldest:
        drop_link(old)
    timer = threading.Timer(LINK_MINUTES * 60, drop_link, [token])
    timer.daemon = True
    timer.start()
    return {"path": f"/files/{token}", "filename": path.name, "size": path.stat().st_size, "expires_minutes": LINK_MINUTES}


@app.get("/files/{token}", include_in_schema=False)
def saved_file(token: str):
    entry = links.get(token)
    if not entry:
        raise HTTPException(404, "This link has expired, download again")
    # Always an attachment, so a downloaded page never runs on this origin.
    return FileResponse(entry[0], filename=entry[0].name, headers={"X-Content-Type-Options": "nosniff"})
