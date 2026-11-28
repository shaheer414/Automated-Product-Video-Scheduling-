"""Background publisher.  Run with:  python -m app.worker

Design:
  * The database is the queue. A post is "due" when status='scheduled' AND publish_at <= now.
  * A post is *claimed* with an atomic UPDATE ... WHERE status='scheduled', so any number of
    worker processes/threads can run side by side without publishing the same video twice.
  * Videos are streamed R2 -> temp file -> YouTube (resumable, 8 MiB chunks). Memory stays flat
    regardless of video size.
  * Retryable errors are re-scheduled with exponential back-off; permanent ones fail immediately.
  * Posts stuck in 'processing' (worker crashed) are recovered after STUCK_MINUTES.
"""
import logging
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import select, update

from . import storage, youtube
from .config import settings
from .db import Base, SessionLocal, engine
from .models import FAILED, PROCESSING, PUBLISHED, SCHEDULED, Post, utcnow

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("worker")

STUCK_MINUTES = 90
BATCH = 20


def backoff_minutes(attempts: int) -> int:
    """5, 10, 20, 40 ... minutes, capped at 6 h."""
    return min(5 * 2 ** max(attempts - 1, 0), 360)


def recover_stuck() -> None:
    with SessionLocal() as db:
        db.execute(
            update(Post)
            .where(Post.status == PROCESSING, Post.locked_at < utcnow() - timedelta(minutes=STUCK_MINUTES))
            .values(status=SCHEDULED, locked_at=None, error="Recovered after worker interruption")
        )
        db.commit()


def claim(db, post_id: int) -> bool:
    res = db.execute(
        update(Post)
        .where(Post.id == post_id, Post.status == SCHEDULED)
        .values(status=PROCESSING, locked_at=utcnow(), attempts=Post.attempts + 1, error=None)
    )
    db.commit()
    return res.rowcount == 1


def publish(post_id: int) -> None:
    with SessionLocal() as db:
        if not claim(db, post_id):
            return  # another worker got it
        post = db.get(Post, post_id)
        account, video, thumb = post.account, post.video, post.thumbnail
        tmp_video = tmp_thumb = None
        try:
            if account.needs_reauth:
                raise youtube.PermanentError("YouTube account must be reconnected.")
            creds = youtube.credentials_for(account)

            with tempfile.NamedTemporaryFile(delete=False, suffix=os.path.splitext(video.filename)[1]) as f:
                tmp_video = f.name
                storage.download_to(video.r2_key, f)
            if thumb:
                with tempfile.NamedTemporaryFile(delete=False, suffix=os.path.splitext(thumb.filename)[1]) as f:
                    tmp_thumb = f.name
                    storage.download_to(thumb.r2_key, f)

            vid = youtube.upload_video(
                creds, tmp_video,
                title=post.title, description=post.description,
                tags=[t.strip() for t in post.tags.split(",") if t.strip()],
                privacy=post.privacy, mimetype=video.content_type, thumbnail_path=tmp_thumb,
                on_progress=lambda p: log.info("post %s upload %s%%", post_id, p),
            )
            post.status, post.youtube_video_id, post.published_at = PUBLISHED, vid, utcnow()
            post.error = None
            log.info("post %s published: %s", post_id, post.youtube_url)

        except Exception as raw:  # noqa: BLE001 - classify everything
            err = youtube.classify(raw)
            msg = str(err)[:1000]
            if isinstance(err, youtube.PermanentError):
                post.status, post.error = FAILED, msg
                if "authorization" in msg.lower() or "reconnected" in msg.lower():
                    account.needs_reauth = True
            elif post.attempts >= settings.max_attempts:
                post.status, post.error = FAILED, f"Gave up after {post.attempts} attempts. Last error: {msg}"
            else:
                delay = err.delay_minutes or backoff_minutes(post.attempts)
                post.status, post.publish_at = SCHEDULED, utcnow() + timedelta(minutes=delay)
                post.error = f"Attempt {post.attempts} failed ({msg}). Retrying in {delay} min."
            log.warning("post %s: %s", post_id, post.error)
        finally:
            post.locked_at = None
            db.commit()
            for p in (tmp_video, tmp_thumb):
                if p and os.path.exists(p):
                    os.remove(p)


def main() -> None:
    Base.metadata.create_all(engine)
    log.info("worker started (poll=%ss, threads=%s)", settings.worker_poll_seconds, settings.worker_threads)
    with ThreadPoolExecutor(max_workers=settings.worker_threads) as pool:
        while True:
            try:
                recover_stuck()
                with SessionLocal() as db:
                    due = db.scalars(
                        select(Post.id)
                        .where(Post.status == SCHEDULED, Post.publish_at <= utcnow())
                        .order_by(Post.publish_at)
                        .limit(BATCH)
                    ).all()
                if due:
                    log.info("%d post(s) due", len(due))
                    list(pool.map(publish, due))   # wait for the batch, then poll again
                    continue
            except Exception:  # keep the loop alive no matter what
                log.exception("worker loop error")
            time.sleep(settings.worker_poll_seconds)


if __name__ == "__main__":
    main()
