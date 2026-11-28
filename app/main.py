"""Web application (FastAPI + Jinja2).  Run with:  uvicorn app.main:app --reload"""
import os
import secrets
from contextlib import asynccontextmanager
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from . import storage, youtube
from .config import IMAGE_TYPES, VIDEO_TYPES, settings
from .db import Base, engine, get_db
from .models import (FAILED, PROCESSING, PUBLISHED, SCHEDULED, Asset, Post, Project, User,
                     YouTubeAccount, utcnow)
from .security import (csrf_token, encrypt, hash_password, record_failure, too_many_attempts,
                       verify_csrf, verify_password)

if not settings.https_only:
    os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")   # allow http://localhost during development
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")         # Google may return extra previously granted scopes

BASE = Path(__file__).parent
@asynccontextmanager
async def lifespan(_app):
    Base.metadata.create_all(engine)
    yield


app = FastAPI(title="Product Video Scheduler", dependencies=[Depends(verify_csrf)], lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, same_site="lax",
                   https_only=settings.https_only, max_age=14 * 24 * 3600)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")


def _flash_pop(request: Request):
    return request.session.pop("flash", None)


templates.env.globals.update(csrf_token=csrf_token, get_flash=_flash_pop)


# ------------------------------------------------------------------ helpers
def redirect(url: str, msg: str | None = None, request: Request | None = None):
    if msg and request is not None:
        request.session["flash"] = msg
    return RedirectResponse(url, status_code=303)


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    uid = request.session.get("uid")
    user = db.get(User, uid) if uid else None
    if not user:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user


def owned(db: Session, model, obj_id: int, user: User):
    obj = db.get(model, obj_id)
    if not obj or obj.user_id != user.id:
        raise HTTPException(status_code=404)
    return obj


def parse_local(dt_str: str, tz_name: str) -> datetime:
    """'2026-12-01T18:30' in the user's timezone -> naive UTC datetime."""
    try:
        zone = ZoneInfo(tz_name)
    except Exception:
        zone = timezone.utc
    return datetime.fromisoformat(dt_str).replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)


def clean_meta(title: str, description: str, tags: str) -> tuple[str, str, str]:
    strip = lambda s: s.replace("<", "").replace(">", "").strip()   # YouTube forbids < and >
    title, description = strip(title)[:100], strip(description)[:5000]
    tag_list, total = [], 0
    for t in (strip(x) for x in tags.split(",")):
        if t and total + len(t) <= 450:
            tag_list.append(t)
            total += len(t) + 1
    return title, description, ",".join(tag_list)


# ------------------------------------------------------------------ auth
@app.get("/")
def home(request: Request):
    return redirect("/dashboard" if request.session.get("uid") else "/login")


@app.get("/register")
def register_page(request: Request):
    return templates.TemplateResponse(request, "register.html", {"user": None})


@app.post("/register")
def register(request: Request, email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    email = email.strip().lower()
    if "@" not in email or len(password) < 8:
        return redirect("/register", "Enter a valid email and a password of at least 8 characters.", request)
    if db.scalar(select(User).where(User.email == email)):
        return redirect("/register", "That email is already registered.", request)
    user = User(email=email, password_hash=hash_password(password))
    db.add(user)
    db.commit()
    request.session.clear()
    request.session["uid"] = user.id
    return redirect("/dashboard")


@app.get("/login")
def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html", {"user": None})


@app.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    email = email.strip().lower()
    key = f"{request.client.host if request.client else '?'}|{email}"
    if too_many_attempts(key):
        return redirect("/login", "Too many attempts. Try again in a few minutes.", request)
    user = db.scalar(select(User).where(User.email == email))
    if not user or not verify_password(password, user.password_hash):
        record_failure(key)
        return redirect("/login", "Incorrect email or password.", request)
    request.session.clear()
    request.session["uid"] = user.id
    return redirect("/dashboard")


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


# ------------------------------------------------------------------ YouTube connection
@app.get("/youtube/connect")
def youtube_connect(request: Request, user: User = Depends(current_user)):
    if not settings.google_client_id:
        return redirect("/dashboard", "Google OAuth is not configured (see .env).", request)
    url, state, verifier = youtube.authorization_url()
    request.session["yt_state"], request.session["yt_verifier"] = state, verifier
    return RedirectResponse(url)


@app.get("/youtube/callback")
def youtube_callback(request: Request, state: str = "", code: str = "", error: str = "",
                     user: User = Depends(current_user), db: Session = Depends(get_db)):
    expected = request.session.pop("yt_state", None)
    verifier = request.session.pop("yt_verifier", None)
    if error:
        return redirect("/dashboard", f"YouTube connection cancelled ({error}).", request)
    if not expected or not secrets.compare_digest(state, expected) or not code:
        return redirect("/dashboard", "Invalid OAuth state. Please try connecting again.", request)
    try:
        creds = youtube.exchange_code(code, state, verifier)
        if not creds.refresh_token:
            raise youtube.PermanentError(
                "Google did not return a refresh token. Remove this app at myaccount.google.com/permissions and retry.")
        channel_id, title = youtube.channel_info(creds)
    except Exception as e:  # noqa: BLE001
        return redirect("/dashboard", f"Could not connect YouTube: {e}", request)

    acct = db.scalar(select(YouTubeAccount).where(
        YouTubeAccount.user_id == user.id, YouTubeAccount.channel_id == channel_id))
    if acct:
        acct.refresh_token_enc, acct.channel_title, acct.needs_reauth = encrypt(creds.refresh_token), title, False
    else:
        db.add(YouTubeAccount(user_id=user.id, channel_id=channel_id, channel_title=title,
                              refresh_token_enc=encrypt(creds.refresh_token)))
    db.commit()
    return redirect("/dashboard", f"Connected YouTube channel “{title}”.", request)


@app.post("/youtube/{acct_id}/disconnect")
def youtube_disconnect(request: Request, acct_id: int, user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    acct = owned(db, YouTubeAccount, acct_id, user)
    pending = db.scalar(select(func.count()).select_from(Post).where(
        Post.account_id == acct.id, Post.status.in_([SCHEDULED, PROCESSING])))
    if pending:
        return redirect("/dashboard", "Delete or reschedule the pending posts for this channel first.", request)
    from .security import decrypt
    youtube.revoke(decrypt(acct.refresh_token_enc))
    db.query(Post).filter(Post.account_id == acct.id).delete()
    db.delete(acct)
    db.commit()
    return redirect("/dashboard", "Channel disconnected.", request)


# ------------------------------------------------------------------ dashboard
@app.get("/dashboard")
def dashboard(request: Request, status: str = "", user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    counts = dict(db.execute(select(Post.status, func.count()).where(Post.user_id == user.id)
                             .group_by(Post.status)).all())
    q = select(Post).where(Post.user_id == user.id).order_by(Post.publish_at.desc())
    if status in (SCHEDULED, PROCESSING, PUBLISHED, FAILED):
        q = q.where(Post.status == status)
    posts = db.scalars(q.limit(200)).all()
    accounts = db.scalars(select(YouTubeAccount).where(YouTubeAccount.user_id == user.id)).all()
    return templates.TemplateResponse(request, "dashboard.html", {
        "user": user, "posts": posts, "counts": counts, "accounts": accounts, "status": status})


# ------------------------------------------------------------------ projects
@app.get("/projects")
def projects(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(Project).where(Project.user_id == user.id).order_by(Project.created_at.desc())).all()
    return templates.TemplateResponse(request, "projects.html", {"user": user, "projects": rows})


@app.post("/projects")
def create_project(request: Request, name: str = Form(...), description: str = Form(""),
                   user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = Project(user_id=user.id, name=name.strip()[:200] or "Untitled", description=description.strip()[:5000])
    db.add(p)
    db.commit()
    return redirect(f"/projects/{p.id}")


@app.get("/projects/{pid}")
def project_page(request: Request, pid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project = owned(db, Project, pid, user)
    images = [a for a in project.assets if a.kind == "image" and a.ready]
    videos = [a for a in project.assets if a.kind == "video" and a.ready]
    accounts = db.scalars(select(YouTubeAccount).where(YouTubeAccount.user_id == user.id)).all()
    posts = db.scalars(select(Post).where(Post.project_id == pid).order_by(Post.publish_at.desc())).all()
    used = db.scalar(select(func.coalesce(func.sum(Asset.size), 0)).where(Asset.user_id == user.id)) or 0
    return templates.TemplateResponse(request, "project.html", {
        "user": user, "project": project, "images": images, "videos": videos,
        "accounts": accounts, "posts": posts, "used_mb": round(used / 1048576, 1),
        "quota_mb": settings.user_quota_bytes // 1048576,
        "thumb_candidates": [i for i in images if i.size <= 2 * 1048576]})


@app.post("/projects/{pid}/edit")
def edit_project(request: Request, pid: int, name: str = Form(...), description: str = Form(""),
                 user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = owned(db, Project, pid, user)
    p.name, p.description = name.strip()[:200] or p.name, description.strip()[:5000]
    db.commit()
    return redirect(f"/projects/{pid}", "Project saved.", request)


@app.post("/projects/{pid}/delete")
def delete_project(request: Request, pid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = owned(db, Project, pid, user)
    active = db.scalar(select(func.count()).select_from(Post).where(
        Post.project_id == pid, Post.status.in_([SCHEDULED, PROCESSING])))
    if active:
        return redirect(f"/projects/{pid}", "Delete the scheduled posts first.", request)
    for a in p.assets:
        storage.delete(a.r2_key)
    db.query(Post).filter(Post.project_id == pid).delete()
    db.delete(p)
    db.commit()
    return redirect("/projects", "Project deleted.", request)


# ------------------------------------------------------------------ assets (direct-to-R2 uploads)
@app.post("/api/projects/{pid}/presign")
async def presign(request: Request, pid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project = owned(db, Project, pid, user)
    data = await request.json()
    ctype, size = str(data.get("content_type", "")), int(data.get("size", 0))
    filename = os.path.basename(str(data.get("filename", "file")))[:200]
    if ctype in IMAGE_TYPES:
        kind, ext, limit = "image", IMAGE_TYPES[ctype], settings.max_image_bytes
    elif ctype in VIDEO_TYPES:
        kind, ext, limit = "video", VIDEO_TYPES[ctype], settings.max_video_bytes
    else:
        return JSONResponse({"error": "Unsupported file type. Use JPG/PNG/WEBP images or MP4/MOV/WEBM videos."}, 400)
    if size <= 0 or size > limit:
        return JSONResponse({"error": f"File too large (max {limit // 1048576} MB for {kind}s)."}, 400)
    used = db.scalar(select(func.coalesce(func.sum(Asset.size), 0)).where(Asset.user_id == user.id)) or 0
    if used + size > settings.user_quota_bytes:
        return JSONResponse({"error": "Storage quota exceeded. Delete some files first."}, 400)

    key = f"u{user.id}/p{project.id}/{uuid.uuid4().hex}{ext}"
    asset = Asset(project_id=project.id, user_id=user.id, kind=kind, filename=filename,
                  content_type=ctype, r2_key=key, size=size, ready=False)
    db.add(asset)
    db.commit()
    return {"asset_id": asset.id, "upload_url": storage.presign_put(key, ctype)}


@app.post("/api/assets/{aid}/complete")
def complete_upload(aid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    asset = owned(db, Asset, aid, user)
    real = storage.head_size(asset.r2_key)
    limit = settings.max_video_bytes if asset.kind == "video" else settings.max_image_bytes
    if real is None or real > limit:
        storage.delete(asset.r2_key)
        db.delete(asset)
        db.commit()
        return JSONResponse({"error": "Upload not found or too large."}, 400)
    asset.size, asset.ready = real, True
    db.commit()
    return {"ok": True}


@app.get("/assets/{aid}/view")
def view_asset(aid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    asset = owned(db, Asset, aid, user)
    return RedirectResponse(storage.presign_get(asset.r2_key), status_code=302)


@app.post("/assets/{aid}/delete")
def delete_asset(request: Request, aid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    asset = owned(db, Asset, aid, user)
    busy = db.scalar(select(func.count()).select_from(Post).where(
        (Post.video_id == aid) | (Post.thumbnail_id == aid), Post.status.in_([SCHEDULED, PROCESSING])))
    if busy:
        return redirect(f"/projects/{asset.project_id}", "This file is used by a scheduled post.", request)
    pid = asset.project_id
    db.query(Post).filter(Post.video_id == aid, Post.status.in_([PUBLISHED, FAILED])).delete()
    db.query(Post).filter(Post.thumbnail_id == aid).update({Post.thumbnail_id: None})
    storage.delete(asset.r2_key)
    db.delete(asset)
    db.commit()
    return redirect(f"/projects/{pid}", "File deleted.", request)


# ------------------------------------------------------------------ scheduling
def _validate_post_inputs(db, user, video_id, account_id, thumbnail_id):
    thumbnail_id = int(thumbnail_id) if str(thumbnail_id).isdigit() else None
    video = owned(db, Asset, video_id, user)
    acct = owned(db, YouTubeAccount, account_id, user)
    if video.kind != "video" or not video.ready:
        raise HTTPException(400, "Invalid video")
    thumb = None
    if thumbnail_id:
        thumb = owned(db, Asset, thumbnail_id, user)
        if thumb.kind != "image" or not thumb.ready or thumb.size > 2 * 1048576:
            raise HTTPException(400, "Thumbnail must be an image up to 2 MB")
    return video, acct, thumb


@app.post("/projects/{pid}/schedule")
def schedule(request: Request, pid: int,
             video_id: int = Form(...), account_id: int = Form(...),
             title: str = Form(...), description: str = Form(""), tags: str = Form(""),
             privacy: str = Form("public"), thumbnail_id: str = Form(""),
             publish_at: str = Form(""), tz: str = Form("UTC"), publish_now: str = Form(""),
             user: User = Depends(current_user), db: Session = Depends(get_db)):
    project = owned(db, Project, pid, user)
    video, acct, thumb = _validate_post_inputs(db, user, video_id, account_id, thumbnail_id)
    title, description, tags = clean_meta(title, description, tags)
    if not title:
        return redirect(f"/projects/{pid}", "A title is required.", request)
    if privacy not in ("public", "unlisted", "private"):
        privacy = "public"
    if publish_now:
        when = utcnow()
    else:
        try:
            when = parse_local(publish_at, tz)
        except ValueError:
            return redirect(f"/projects/{pid}", "Choose a valid date and time.", request)
        if when < utcnow() + timedelta(minutes=1):
            return redirect(f"/projects/{pid}", "Pick a time in the future (or tick “Publish now”).", request)
    db.add(Post(user_id=user.id, project_id=project.id, video_id=video.id, thumbnail_id=thumb.id if thumb else None,
                account_id=acct.id, title=title, description=description, tags=tags, privacy=privacy,
                publish_at=when, status=SCHEDULED))
    db.commit()
    return redirect("/dashboard", "Post scheduled. The worker will publish it automatically.", request)


@app.get("/posts/{post_id}/edit")
def edit_post_page(request: Request, post_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    post = owned(db, Post, post_id, user)
    if post.status not in (SCHEDULED, FAILED):
        return redirect("/dashboard", "Only scheduled or failed posts can be edited.", request)
    accounts = db.scalars(select(YouTubeAccount).where(YouTubeAccount.user_id == user.id)).all()
    thumbs = [a for a in post.project.assets if a.kind == "image" and a.ready and a.size <= 2 * 1048576]
    return templates.TemplateResponse(request, "edit_post.html",
                                      {"user": user, "post": post, "accounts": accounts, "thumbs": thumbs})


@app.post("/posts/{post_id}/edit")
def edit_post(request: Request, post_id: int, account_id: int = Form(...), title: str = Form(...),
              description: str = Form(""), tags: str = Form(""), privacy: str = Form("public"),
              thumbnail_id: str = Form(""), publish_at: str = Form(""), tz: str = Form("UTC"),
              user: User = Depends(current_user), db: Session = Depends(get_db)):
    post = owned(db, Post, post_id, user)
    if post.status not in (SCHEDULED, FAILED):
        return redirect("/dashboard", "Only scheduled or failed posts can be edited.", request)
    _, acct, thumb = _validate_post_inputs(db, user, post.video_id, account_id, thumbnail_id)
    post.title, post.description, post.tags = clean_meta(title, description, tags)
    post.privacy = privacy if privacy in ("public", "unlisted", "private") else "public"
    post.account_id, post.thumbnail_id = acct.id, thumb.id if thumb else None
    try:
        when = parse_local(publish_at, tz)
    except ValueError:
        return redirect(f"/posts/{post_id}/edit", "Choose a valid date and time.", request)
    if when < utcnow() + timedelta(minutes=1):
        return redirect(f"/posts/{post_id}/edit", "Pick a time in the future.", request)
    post.publish_at, post.status, post.attempts, post.error = when, SCHEDULED, 0, None   # editing re-queues it
    db.commit()
    return redirect("/dashboard", "Post updated.", request)


@app.post("/posts/{post_id}/retry")
def retry_post(request: Request, post_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    post = owned(db, Post, post_id, user)
    if post.status == FAILED:
        post.status, post.publish_at, post.attempts, post.error = SCHEDULED, utcnow(), 0, None
        db.commit()
    return redirect("/dashboard", "Post re-queued.", request)


@app.post("/posts/{post_id}/delete")
def delete_post(request: Request, post_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    post = owned(db, Post, post_id, user)
    if post.status == PROCESSING:
        return redirect("/dashboard", "This post is being published right now.", request)
    db.delete(post)   # removes the record only; a published YouTube video is NOT deleted from YouTube
    db.commit()
    return redirect("/dashboard", "Post removed.", request)
