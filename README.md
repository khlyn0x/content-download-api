# LYNO DOWN

Downloads video, audio and files from websites (yt-dlp supports 1000+ sites).
The website is at `/`. No key is needed; each visitor IP gets a hourly limit.
Interactive API docs are at `/docs`.

```sh
# Title and available formats (or playlist entries)
curl -X POST $BASE/v1/info -H 'Content-Type: application/json' \
  -d '{"url":"https://..."}'

# Download. type: video (default) | audio (mp3) | file (the URL as it is)
curl -X POST $BASE/v1/download -H 'Content-Type: application/json' \
  -d '{"url":"https://...","type":"video","max_height":720}' -OJ
```

`POST /v1/links` takes the same body as `/v1/download` and returns a temporary
`/files/...` link (10 minutes, 6 files kept). The website uses it.

Each popular platform also has its own endpoint with the same body and response:
`POST /api/{youtube|tiktok|instagram|facebook|x|pinterest|twitch|soundcloud|dailymotion}`.
The website has copyable examples.

`POST /v1/direct` returns the platform's own media address (`{"url": null}` when
there is none) for Facebook, X, Pinterest and Twitch.

`GET /api/tiktok/search?q=chess` returns TikTok video links found through the Brave
Search API (needs `BRAVE_API_KEY`). Send a result URL to `POST /api/tiktok` to download it.

| Variable | Default | |
|---|---|---|
| `API_KEY` | none | requests sending it as `X-API-Key` skip the rate limit |
| `REQUIRE_API_KEY` | false | `true` rejects requests without the key |
| `RATE_LIMIT_PER_HOUR` | 60 | requests per visitor IP |
| `YOUTUBE_PROXY` | none | residential HTTP proxy (`http://user:pass@host:port`) for YouTube links |
| `PLATFORM_PROXY` | none | same, for all supported platforms |
| `PLATFORM_DELAY_SECONDS` | 2 | minimum gap between requests to one platform |
| `BRAVE_API_KEY` | none | enables the TikTok search |
| `MAX_FILE_MB` | 500 | largest download |
| `DOWNLOAD_TIMEOUT_SECONDS` | 600 | per download |
| `MAX_CONCURRENT_DOWNLOADS` | 3 | further requests get 429 |

Run locally (needs ffmpeg):

```sh
pip install -r requirements.txt
uvicorn app.main:app --port 8080
```

Download only content you have the right to. Some sites block requests from
data-center IPs or require a login; those requests return 422.
