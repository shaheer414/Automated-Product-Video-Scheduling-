"""Google OAuth 2.0 + YouTube Data API v3 integration."""
import json
import logging
import os
import random
import time
from typing import Callable, Optional

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from .config import settings
from .security import decrypt

log = logging.getLogger("youtube")

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",     # upload videos + thumbnails
    "https://www.googleapis.com/auth/youtube.readonly",   # read channel name/id after connecting
]
TOKEN_URI = "https://oauth2.googleapis.com/token"
CHUNK_SIZE = 8 * 1024 * 1024  # must be a multiple of 256 KiB


class PermanentError(Exception):
    """Retrying will not help (revoked token, invalid metadata, ...)."""


class RetryLaterError(Exception):
    """Temporary problem (quota, 5xx). `delay_minutes` says when to try again."""

    def __init__(self, msg: str, delay_minutes: int | None = None):
        super().__init__(msg)
        self.delay_minutes = delay_minutes


# ------------------------------------------------------------------ OAuth flow
def make_flow(state: Optional[str] = None, code_verifier: Optional[str] = None) -> Flow:
    cfg = {
        "web": {
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": TOKEN_URI,
            "redirect_uris": [settings.google_redirect_uri],
        }
    }
    kwargs = {"code_verifier": code_verifier} if code_verifier else {"autogenerate_code_verifier": True}
    return Flow.from_client_config(cfg, scopes=SCOPES, state=state, redirect_uri=settings.google_redirect_uri, **kwargs)


def authorization_url() -> tuple[str, str, str]:
    """Returns (url, state, code_verifier). `prompt=consent` + offline guarantees a refresh token."""
    flow = make_flow()
    url, state = flow.authorization_url(access_type="offline", prompt="consent", include_granted_scopes="true")
    return url, state, flow.code_verifier


def exchange_code(code: str, state: str, code_verifier: str):
    flow = make_flow(state=state, code_verifier=code_verifier)
    flow.fetch_token(code=code)
    return flow.credentials


def channel_info(creds) -> tuple[str, str]:
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    items = yt.channels().list(part="snippet", mine=True).execute().get("items", [])
    if not items:
        raise PermanentError("This Google account has no YouTube channel.")
    return items[0]["id"], items[0]["snippet"]["title"]


def revoke(token: str) -> None:
    import requests
    try:
        requests.post("https://oauth2.googleapis.com/revoke", params={"token": token}, timeout=10)
    except Exception:
        pass


# ------------------------------------------------------------------ uploading
def credentials_for(account) -> Credentials:
    creds = Credentials(
        token=None,
        refresh_token=decrypt(account.refresh_token_enc),
        token_uri=TOKEN_URI,
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret,
        scopes=SCOPES,
    )
    try:
        creds.refresh(GoogleRequest())
    except RefreshError as e:
        raise PermanentError(f"Google authorization expired or was revoked: {e}") from e
    return creds


def _reason(e: HttpError) -> str:
    try:
        return json.loads(e.content)["error"]["errors"][0]["reason"]
    except Exception:
        return ""


def classify(e: Exception) -> Exception:
    """Turn API errors into PermanentError / RetryLaterError."""
    if isinstance(e, (PermanentError, RetryLaterError)):
        return e
    if isinstance(e, HttpError):
        status, reason = e.resp.status, _reason(e)
        if reason in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "uploadLimitExceeded"):
            return RetryLaterError(f"YouTube quota reached ({reason}); will retry later.", delay_minutes=6 * 60)
        if status in (401, 403, 404) or status == 400:
            return PermanentError(f"YouTube rejected the request ({status} {reason}): {e}")
        return RetryLaterError(f"YouTube server error {status}: {e}")
    return RetryLaterError(f"{type(e).__name__}: {e}")


def upload_video(creds, path: str, *, title: str, description: str, tags: list[str],
                 privacy: str, mimetype: str, thumbnail_path: Optional[str] = None,
                 on_progress: Optional[Callable[[int], None]] = None) -> str:
    """Resumable, chunked upload. Returns the YouTube video id."""
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    body = {
        "snippet": {"title": title, "description": description, "tags": tags, "categoryId": "22"},
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(path, mimetype=mimetype, chunksize=CHUNK_SIZE, resumable=True)
    request = yt.videos().insert(part="snippet,status", body=body, media_body=media)

    response, retries = None, 0
    while response is None:
        try:
            status, response = request.next_chunk()
            if status and on_progress:
                on_progress(int(status.progress() * 100))
        except HttpError as e:
            if e.resp.status in (500, 502, 503, 504) and retries < 5:   # resume the same session
                retries += 1
                time.sleep(min(2 ** retries + random.random(), 60))
                continue
            raise
        except (ConnectionError, TimeoutError, OSError) as e:
            if retries < 5:
                retries += 1
                time.sleep(min(2 ** retries + random.random(), 60))
                continue
            raise

    video_id = response["id"]
    if thumbnail_path:
        try:
            yt.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(thumbnail_path),
            ).execute()
        except HttpError as e:  # e.g. channel not verified: do not fail an otherwise successful upload
            log.warning("thumbnail not set for %s: %s", video_id, e)
    return video_id
