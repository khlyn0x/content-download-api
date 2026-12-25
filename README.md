# LYNO DOWN

Downloads video, audio and files from websites (yt-dlp supports 1000+ sites).
The website is at `/` (it asks for the access code, which is `API_KEY`).
Interactive API docs are at `/docs`. Every `/v1` call needs the `X-API-Key` header.

```sh
# Title and available formats (or playlist entries)
curl -X POST $BASE/v1/info -H "X-API-Key: $API_KEY" -H 'Content-Type: application/json' \
  -d '{"url":"https://..."}'

# Download. type: video (default) | audio (mp3) | file (the URL as it is)
curl -X POST $BASE/v1/download -H "X-API-Key: $API_KEY" -H 'Content-Type: application/json' \
  -d '{"url":"https://...","type":"video","max_height":720}' -OJ
```

`POST /v1/links` takes the same body as `/v1/download` and returns a temporary
`/files/...` link (10 minutes, 6 files kept). The website uses it.

| Variable | Default | |
|---|---|---|
| `API_KEY` | none (required) | secret clients send |
| `MAX_FILE_MB` | 500 | largest download |
| `DOWNLOAD_TIMEOUT_SECONDS` | 600 | per download |
| `MAX_CONCURRENT_DOWNLOADS` | 3 | further requests get 429 |

Run locally (needs ffmpeg):

```sh
pip install -r requirements.txt
API_KEY=dev uvicorn app.main:app --port 8080
```

Download only content you have the right to. Some sites block requests from
data-center IPs or require a login; those requests return 422.
