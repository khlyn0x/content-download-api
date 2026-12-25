import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
import yt_dlp
from yt_dlp.networking.impersonate import ImpersonateTarget
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.security import APIKeyHeader
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, HttpUrl

from .proxy import start_proxy

# Open to everyone unless REQUIRE_API_KEY=true. API_KEY, when sent, skips the rate limit.
API_KEY = os.environ.get("API_KEY", "")
REQUIRE_API_KEY = os.environ.get("REQUIRE_API_KEY", "").lower() == "true"
# YouTube refuses many data-center addresses. An HTTP proxy with a residential
# address (http://user:pass@host:port) is used for YouTube links only.
YOUTUBE_PROXY = os.environ.get("YOUTUBE_PROXY", "")
# Same, for every platform in PLATFORMS. A rotating residential proxy works best.
BRAVE_API_KEY = os.environ.get("BRAVE_API_KEY", "")
PLATFORM_PROXY = os.environ.get("PLATFORM_PROXY", "")
# Requests to one platform start at least this far apart, so bursts queue.
PLATFORM_DELAY = float(os.environ.get("PLATFORM_DELAY_SECONDS", "2"))
RATE_LIMIT = int(os.environ.get("RATE_LIMIT_PER_HOUR", "60"))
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
# What was asked for -> (token, expiry), so a repeat request downloads nothing.
ready: dict[tuple, tuple[str, float]] = {}
info_cache: dict[str, tuple[float, dict]] = {}
progresses: dict[str, int] = {}
STATIC = Path(__file__).parent / "static"

app = FastAPI(title="LYNO DOWN", version="1.1.0")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


recent: dict[str, deque[float]] = {}
recent_lock = threading.Lock()


def guard(request: Request, key: str | None = Depends(key_header)):
    if API_KEY and key and secrets.compare_digest(key.encode(), API_KEY.encode()):
        return
    if REQUIRE_API_KEY:
        raise HTTPException(401, "Missing or invalid X-API-Key header")
    # Railway's edge sets X-Real-IP to the visitor's address.
    ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "")
    now = time.monotonic()
    with recent_lock:
        if len(recent) > 10_000:
            for old in [k for k, v in recent.items() if now - v[-1] > 3600]:
                del recent[old]
        times = recent.setdefault(ip, deque())
        while times and now - times[0] > 3600:
            times.popleft()
        if len(times) >= RATE_LIMIT:
            raise HTTPException(429, "Hourly limit reached, try again later")
        times.append(now)


class InfoRequest(BaseModel):
    url: HttpUrl


class DownloadRequest(InfoRequest):
    type: Literal["video", "audio", "file"] = "video"
    # "original" keeps the source audio, which skips the slow conversion.
    audio_format: Literal["mp3", "original"] = "mp3"
    progress_id: str | None = Field(None, max_length=64)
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
    text = str(error).removeprefix("ERROR: ")
    # Proxy addresses carry passwords.
    for proxy in filter(None, (YOUTUBE_PROXY, PLATFORM_PROXY)):
        text = text.replace(proxy, "[proxy]")
    return text


# YouTube bot-checks server addresses now and then, and not for every player
# client. Some sites (Dailymotion) only answer what looks like a real browser.
YOUTUBE_CLIENTS = ("web_embedded", "tv_simply", "android_vr", None)
NEEDS_BROWSER = ("No video formats found", "HTTP Error 403")


next_start: dict[str, float] = {}
pace_lock = threading.Lock()


def platform_of(url: str) -> str | None:
    host = urlsplit(url).hostname or ""
    for name, domains in PLATFORMS.items():
        if any(host == d or host.endswith(f".{d}") for d in domains):
            return name
    return None


def pace(platform: str):
    with pace_lock:
        now = time.monotonic()
        start = max(now, next_start.get(platform, 0))
        if start - now > 30:
            raise HTTPException(429, "Too many requests for this platform, try again shortly")
        next_start[platform] = start + PLATFORM_DELAY
    time.sleep(start - now)


def extract(options: dict, url: str, download: bool) -> dict:
    """Run yt-dlp, trying other ways in when a site turns the first one down."""
    platform = platform_of(url)
    if platform:
        pace(platform)
        proxy = (platform == "youtube" and YOUTUBE_PROXY) or PLATFORM_PROXY
        if proxy:
            options = {**options, "proxy": proxy}
    retries: list[dict] | None = None
    attempt = options
    while True:
        try:
            with yt_dlp.YoutubeDL(dict(attempt)) as ydl:  # yt-dlp edits its params
                return ydl.extract_info(url, download=download)
        except yt_dlp.utils.DownloadError as error:
            if retries is None:
                message = str(error)
                youtube = "youtu" in (urlsplit(url).hostname or "")
                if youtube and ("not a bot" in message or "HTTP Error 403" in message):
                    retries = [
                        {"extractor_args": {"youtube": {"player_client": [c]}}} if c else {}
                        for c in YOUTUBE_CLIENTS
                    ]
                elif any(text in message for text in NEEDS_BROWSER):
                    retries = [{"impersonate": ImpersonateTarget("chrome")}]
                else:
                    raise
            if not retries:
                raise
            if download:
                # Leftovers of the failed attempt must not be served as the result.
                for leftover in Path(options["outtmpl"]).parent.iterdir():
                    leftover.unlink()
            attempt = {**options, **retries.pop(0)}


@app.get("/", include_in_schema=False)
def root():
    return FileResponse(STATIC / "index.html")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/v1/info", dependencies=[Depends(guard)])
def info(body: InfoRequest):
    # Repeat lookups are answered here instead of asking the platform again.
    cached = info_cache.get(str(body.url))
    if cached and time.monotonic() - cached[0] < LINK_MINUTES * 60:
        return cached[1]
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
    info_cache[str(body.url)] = (time.monotonic(), result)
    while len(info_cache) > 200:
        info_cache.pop(next(iter(info_cache), None), None)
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
        total = progress.get("total_bytes") or progress.get("total_bytes_estimate")
        if body.progress_id in progresses and total:
            progresses[body.progress_id] = min(99, int(100 * (progress.get("downloaded_bytes") or 0) / total))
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
        codec = "mp3" if body.audio_format == "mp3" else "best"
        prefer = "" if codec == "mp3" else f"ba[acodec^=mp4a]{safe}/"
        options["format"] = f"{prefer}ba{safe}/b{safe}"
        options["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": codec}]
    else:
        options["format"] = f"bv*{safe}+ba{safe}/b{safe}"
        # "res" is the shorter side, so portrait videos count correctly.
        options["format_sort"] = [f"res:{body.max_height}", "vcodec:h264", "acodec:aac"]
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


@app.post("/v1/download", dependencies=[Depends(guard)], response_class=FileResponse)
def download(body: DownloadRequest):
    path, folder = fetch_to_folder(body)
    return TemporaryFileResponse(path, folder)


# One endpoint per platform, so each can be copied and used on its own.
PLATFORMS = {
    "youtube": ("youtube.com", "youtu.be"),
    "tiktok": ("tiktok.com",),
    "instagram": ("instagram.com",),
    "facebook": ("facebook.com", "fb.watch"),
    "x": ("x.com", "twitter.com"),
    "pinterest": ("pinterest.com", "pin.it"),
    "twitch": ("twitch.tv",),
    "soundcloud": ("soundcloud.com",),
    "dailymotion": ("dailymotion.com", "dai.ly"),
}


VIDEO_LINK = re.compile(r"https://(?:www\.)?tiktok\.com/@[\w.-]+/video/\d+")
search_cache: dict[str, tuple[float, list]] = {}


def brave_results(words: str) -> list[dict]:
    """TikTok video pages that the Brave Search API knows for these words."""
    cached = search_cache.get(words)
    if cached and time.monotonic() - cached[0] < 3600:
        return cached[1]
    found: dict[str, dict] = {}
    try:
        response = httpx.get(
            "https://api.search.brave.com/res/v1/web/search",
            params={"q": f"site:tiktok.com inurl:video {words}", "count": 20, "text_decorations": "false"},
            headers={"X-Subscription-Token": BRAVE_API_KEY, "Accept": "application/json"},
            timeout=15,
        )
        response.raise_for_status()
        items = response.json().get("web", {}).get("results", [])
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "The search service did not answer, try again later")
    for item in items:
        match = VIDEO_LINK.match(item.get("url", ""))
        if match:
            found.setdefault(match.group(), {
                "url": match.group(),
                "title": item.get("title", ""),
                "thumbnail": (item.get("thumbnail") or {}).get("src"),
            })
    search_cache[words] = (time.monotonic(), list(found.values()))
    while len(search_cache) > 200:
        search_cache.pop(next(iter(search_cache), None), None)
    return search_cache.get(words, (0, list(found.values())))[1]


@app.get("/api/tiktok/search", dependencies=[Depends(guard)])
def tiktok_search(q: str = Query(min_length=1, max_length=100)):
    """Search TikTok videos. Each result URL can be sent to POST /api/tiktok."""
    if not BRAVE_API_KEY:
        raise HTTPException(503, "Search is not set up: BRAVE_API_KEY is missing")
    words = " ".join(q.split()).lower()
    return {"query": words, "results": brave_results(words)}


@app.post("/api/{platform}", dependencies=[Depends(guard)], response_class=FileResponse)
def platform_download(platform: str, body: DownloadRequest):
    domains = PLATFORMS.get(platform)
    if not domains:
        raise HTTPException(404, f"Unknown platform. Use one of: {', '.join(PLATFORMS)}")
    host = body.url.host or ""
    if not any(host == d or host.endswith(f".{d}") for d in domains):
        raise HTTPException(422, f"This endpoint only takes {' / '.join(domains)} links")
    return download(body)


def drop_link(token: str):
    with links_lock:
        entry = links.pop(token, None)
    if entry:
        shutil.rmtree(entry[1], ignore_errors=True)


def link_response(token: str, path: Path, expires: float) -> dict:
    minutes = max(1, int((expires - time.monotonic()) / 60))
    return {"path": f"/files/{token}", "filename": path.name, "size": path.stat().st_size, "expires_minutes": minutes}


@app.post("/v1/links", dependencies=[Depends(guard)])
def create_link(body: DownloadRequest):
    """Download on the server and return a temporary link a browser can save."""
    wanted = (str(body.url), body.type, body.max_height, body.audio_format)
    with links_lock:
        cached = ready.get(wanted)
        if cached and cached[0] in links:
            token, expires = cached
            return link_response(token, links[token][0], expires)

    if body.progress_id:
        progresses[body.progress_id] = 0
    try:
        path, folder = fetch_to_folder(body)
    finally:
        progresses.pop(body.progress_id, None)
    slots.release()
    token = secrets.token_urlsafe(32)
    expires = time.monotonic() + LINK_MINUTES * 60
    with links_lock:
        links[token] = (path, folder)
        ready[wanted] = (token, expires)
        for key in [k for k, v in ready.items() if v[0] not in links]:
            del ready[key]
        oldest = list(links)[:-MAX_LINKS]
    for old in oldest:
        drop_link(old)
    timer = threading.Timer(LINK_MINUTES * 60, drop_link, [token])
    timer.daemon = True
    timer.start()
    return link_response(token, path, expires)


# Platforms whose media address also opens from the visitor's own connection.
# YouTube ties its address to the server's IP and TikTok wants the server's
# cookies, so both are left out. Instagram is unconfirmed (the test reels had no sound).
DIRECT_PLATFORMS = ("facebook", "x", "pinterest", "twitch")


def direct_format(data: dict, max_height: int) -> dict | None:
    """The best single MP4 with picture and sound that needs no cookies."""
    def shorter_side(f):
        return min(f.get("width") or 0, f.get("height") or 0) or f.get("height") or 0

    usable = [
        f for f in data.get("formats") or [data]
        if f.get("url", "").startswith("https://")
        and f.get("protocol") in ("https", None)
        and f.get("ext") == "mp4"
        and f.get("vcodec") != "none" and f.get("acodec") != "none"
        and "dash" not in str(f.get("format_id"))
        and not f.get("cookies")
    ]
    fitting = [f for f in usable if shorter_side(f) <= max_height]
    if fitting:
        return max(fitting, key=lambda f: (shorter_side(f), f.get("tbr") or 0))
    return min(usable, key=shorter_side, default=None)


@app.post("/v1/direct", dependencies=[Depends(guard)])
def direct(body: DownloadRequest):
    """The platform's own media address, so nothing is stored on this server."""
    url = str(body.url)
    if body.type != "video" or platform_of(url) not in DIRECT_PLATFORMS:
        return {"url": None}
    try:
        data = extract(ydl_options(extract_flat="in_playlist"), url, download=False)
    except yt_dlp.utils.DownloadError as error:
        raise HTTPException(422, error_text(error))
    found = None if data.get("entries") is not None else direct_format(data, body.max_height)
    return {"url": found["url"] if found else None}


@app.get("/v1/progress/{progress_id}", include_in_schema=False)
def progress(progress_id: str):
    return {"percent": progresses.get(progress_id)}


@app.get("/files/{token}", include_in_schema=False)
def saved_file(token: str):
    entry = links.get(token)
    if not entry:
        raise HTTPException(404, "This link has expired, download again")
    # Always an attachment, so a downloaded page never runs on this origin.
    return FileResponse(entry[0], filename=entry[0].name, headers={"X-Content-Type-Options": "nosniff"})
