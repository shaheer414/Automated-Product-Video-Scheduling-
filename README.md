# ProductTube – Automated Product Video Scheduling & YouTube Publishing Platform

Users register, create product projects, upload product images and finished videos (direct to Cloudflare R2),
connect their YouTube channel with Google OAuth 2.0, schedule a date/time, and a background worker publishes the
video automatically through the YouTube Data API. A dashboard tracks scheduled / publishing / published / failed posts.

## 1. Architecture

```mermaid
flowchart LR
  B[Browser] -- 1. presign request --> W[Web app FastAPI]
  B -- 2. PUT file directly --> R2[(Cloudflare R2)]
  W <--> DB[(SQL DB: users, projects, assets, posts)]
  W -- OAuth 2.0 --> G[Google accounts]
  WK[Worker process] -- poll due posts --> DB
  WK -- stream download --> R2
  WK -- resumable upload --> YT[YouTube Data API v3]
```

| Requirement | Where it is implemented |
|---|---|
| 1. Website (register/login/projects/images/details) | `app/main.py`, `templates/` |
| 2. YouTube OAuth 2.0 + secure tokens | `app/youtube.py` (Flow + PKCE + state), refresh tokens Fernet-encrypted in `models.YouTubeAccount` |
| 3. Video upload/storage on R2, preview, manage | `app/storage.py`, `static/upload.js` (presigned PUT), `<video>` preview via short-lived presigned GET |
| 4. Scheduling without manual intervention | `app/worker.py` – DB-backed queue, atomic claim, retries |
| 5. Auto publishing (title, description, tags, thumbnail, visibility, link, status) | `youtube.upload_video`, `Post.youtube_url/status/error` |
| 6. Dashboard (manage, preview, schedule, edit/delete, status tracking) | `/dashboard`, `/projects/{id}`, `/posts/{id}/edit` |

## 2. Big-data / scalability ideas (use these in your report)

* **Object storage + presigned URLs**: heavy video traffic bypasses the app server (no memory/bandwidth bottleneck).
* **Streaming, chunked processing**: worker streams R2 -> temp file -> YouTube in 8 MiB resumable chunks; memory is constant regardless of video size.
* **Queue pattern on the database**: composite index `(status, publish_at)` serves the "what is due?" query in O(log n) even with millions of posts.
* **Exactly-once publishing under concurrency**: `UPDATE ... WHERE status='scheduled'` claim; run N worker threads/containers safely (horizontal scaling).
* **Fault tolerance**: exponential back-off (5, 10, 20, 40 … min, cap 6 h), quota-aware delay (6 h), permanent-error classification, stuck-job recovery.
* **Data governance**: per-user storage quota, size/type validation, token encryption, CSRF, signed sessions, login throttling.
* **Possible extensions**: swap the polling loop for Redis/Celery or Cloud Tasks; per-channel quota accounting; analytics pipeline over `posts` (success rate, latency) using Spark/pandas.

## 3. Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then fill in the values below
uvicorn app.main:app --reload          # terminal 1  -> http://localhost:8000
python -m app.worker                   # terminal 2  (the scheduler/publisher)
pytest -q                              # optional unit tests
```
Or: `docker compose up --build` (web + worker + Postgres).

### 3.1 Google Cloud (YouTube + OAuth)
1. console.cloud.google.com -> new project -> **APIs & Services -> Library -> enable "YouTube Data API v3"**.
2. **OAuth consent screen**: External, add your email under **Test users** (needed while the app is in "Testing").
   Add scopes `youtube.upload` and `youtube.readonly`.
3. **Credentials -> Create OAuth client ID -> Web application**. Authorised redirect URI:
   `http://localhost:8000/youtube/callback`. Copy Client ID/Secret into `.env`.
4. Generate `FERNET_KEY` (command in `.env.example`) and a random `SECRET_KEY`.

### 3.2 Cloudflare R2
1. R2 -> create bucket (e.g. `product-videos`). Keep it **private**.
2. R2 -> **Manage API tokens** -> create token with Object Read & Write -> put Account ID, Access Key ID, Secret in `.env`.
3. Bucket -> Settings -> **CORS policy** (required for browser uploads):
```json
[{"AllowedOrigins":["http://localhost:8000"],"AllowedMethods":["PUT","GET"],"AllowedHeaders":["*"],"ExposeHeaders":["ETag"],"MaxAgeSeconds":3600}]
```
   Add your production origin when you deploy. Free tier = 10 GB, which the per-user quota (`USER_QUOTA_MB`) protects.

## 4. Important YouTube API limitations (mention in your report)
* **Quota**: each `videos.insert` costs 1,600 units; the default 10,000 units/day allows ~6 uploads/day per Google Cloud project. The worker detects `quotaExceeded` and retries 6 h later. Request more quota via Google's audit form for real use.
* **Unverified API projects**: videos uploaded through an unaudited project are forced to **private**. For a demo this is fine (show the video in YouTube Studio); to publish publicly the project must pass Google's API compliance audit.
* **Testing mode** OAuth refresh tokens expire after 7 days; publish the consent screen to avoid this.
* Custom thumbnails need a **verified channel**; a thumbnail failure never fails the upload.
* Deleting a post here does not delete the video on YouTube.

## 5. Demo script (for your presentation)
1. Register -> connect YouTube (show Google consent screen).
2. Create project, upload 3–4 product images (different angles) and one video; preview them.
3. Schedule the video 2 minutes ahead (and show edit/delete); show it as *Scheduled* on the dashboard.
4. Show worker logs claiming the post, then *Published* + YouTube link.
5. Demo a failure: disconnect the network / revoke access -> *Failed* with error -> *Retry*.

## 6. Security checklist
Password hashing (scrypt) · signed HTTP-only SameSite session cookies · CSRF tokens on every POST · OAuth `state` + PKCE ·
refresh tokens encrypted at rest · ownership check on every object (`owned()`) · private bucket with 1-hour presigned URLs ·
server-side verification of uploaded size after the direct upload · login throttling.

## 7. Known limitations / future work
Single-process login throttle (use Redis if scaled), no email verification/password reset, no schema migrations (add Alembic),
orphaned "pending" uploads are not garbage-collected (add a nightly cleanup job), polling instead of a message broker.
