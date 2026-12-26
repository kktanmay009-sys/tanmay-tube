# Tanmay Tube — Instagram & YouTube Downloader Website

Paste a link → see **every available quality** (144p → 4K, MP4/WEBM, MP3/audio,
Instagram photo posts, reels and carousels) → download with a live progress bar
and speed meter.

## How it works (why it's fast)

- Backend: Python **Flask + yt-dlp + ffmpeg**.
- 8 parallel fragment downloads + 10 MB HTTP chunks.
- 1080p/1440p/4K on YouTube are video-only streams, so the server merges the
  best audio in with ffmpeg **without re-encoding** (stream copy) — original
  quality, minimal wait.
- Files are streamed to the browser with Range support; nothing is stored.
- Link info is cached for 5 minutes, so re-fetching the same link is instant.

Real speed still depends on the server's bandwidth and the user's connection —
no website can beat those two limits.

## Run it on your own computer (test)

```bash
pip install -r requirements.txt   # also install ffmpeg on your system
python app.py                     # open http://localhost:8000
```

## Uploading to InfinityFree htdocs

Use **tanmay-tube-htdocs.zip** for htdocs — it contains `index.html`
(Tanmay Tube page), `config.js` and `.htaccess` at the zip root.
Extract it inside `htdocs` of a **new domain/subdomain** (do NOT put it in
the shyamstudypoint.page.gd htdocs, or it will replace that site).

The page will open from htdocs, but the download engine (Python + ffmpeg)
cannot run on InfinityFree. So also deploy this backend folder on Render
(Option A below), copy its `https://…onrender.com` link, paste it in
`config.js` in htdocs, and downloads will work from your htdocs page.

## Put the backend online (pick ONE)

This site needs a Python server with ffmpeg. It will **not** work on
InfinityFree / normal PHP shared hosting — those hosts block this kind of app.

### Option A — Render (free tier, easiest)
1. Push this folder to a GitHub repo.
2. render.com → New → Blueprint → select the repo (`render.yaml` is included),
   or New → Web Service → Docker.
3. Deploy. You get a public `https://…onrender.com` link.
   Free tier sleeps when idle, so the first visit after a break is slow.

### Option B — Railway / Fly.io / any Docker host
Deploy the included `Dockerfile`. The app listens on `$PORT`.

### Option C — Your own VPS (fastest, best for many users)
```bash
docker build -t tanmay-tube .
docker run -d -p 80:8000 --restart unless-stopped tanmay-tube
```

## Instagram login-walled posts / YouTube bot checks

Public links work with no setup. If Instagram asks for login, or YouTube
rate-limits your server IP:

1. Log in to the site in your own browser.
2. Export cookies in Netscape format with a browser extension
   (e.g. "Get cookies.txt LOCALLY").
3. Save the file as `cookies.txt` next to `app.py` on the server
   (or set the `COOKIES_FILE` environment variable to its path).
4. Never share this file or commit it to GitHub — it contains your session.
   `.gitignore` already excludes it.

## Settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8000` | Port to listen on |
| `MAX_DURATION_SECONDS` | `10800` (3 h) | Longest video allowed |
| `COOKIES_FILE` | `./cookies.txt` | Optional cookies file path |

## Keep it working

YouTube and Instagram change their internals often. Update the engine
regularly:

```bash
pip install -U yt-dlp
```

## Legal note

Only download content you own or have permission to download. Respect
creators' rights and each platform's terms of service. This project is not
affiliated with YouTube, Google, Instagram or Meta.
