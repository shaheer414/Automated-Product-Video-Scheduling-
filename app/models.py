from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    """Naive UTC timestamp (all datetimes in the DB are UTC)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


# Post lifecycle:  scheduled -> processing -> published | failed
#                  (processing -> scheduled again on a retryable error)
SCHEDULED, PROCESSING, PUBLISHED, FAILED = "scheduled", "processing", "published", "failed"


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class YouTubeAccount(Base):
    __tablename__ = "youtube_accounts"
    __table_args__ = (UniqueConstraint("user_id", "channel_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    channel_id: Mapped[str] = mapped_column(String(64))
    channel_title: Mapped[str] = mapped_column(String(255))
    refresh_token_enc: Mapped[str] = mapped_column(Text)  # Fernet-encrypted
    needs_reauth: Mapped[bool] = mapped_column(default=False)
    connected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Project(Base):
    """A product / project that groups images and videos."""
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    assets: Mapped[list["Asset"]] = relationship(back_populates="project", cascade="all, delete-orphan")


class Asset(Base):
    __tablename__ = "assets"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))            # "image" | "video"
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    r2_key: Mapped[str] = mapped_column(String(500), unique=True)
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    ready: Mapped[bool] = mapped_column(default=False)       # True once the upload is verified in R2
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    project: Mapped[Project] = relationship(back_populates="assets")


class Post(Base):
    """One scheduled (or finished) YouTube publication."""
    __tablename__ = "posts"
    # The worker's hot query: "scheduled posts that are due"
    __table_args__ = (Index("ix_posts_due", "status", "publish_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    video_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    thumbnail_id: Mapped[Optional[int]] = mapped_column(ForeignKey("assets.id"), nullable=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("youtube_accounts.id"))

    title: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[str] = mapped_column(Text, default="")      # comma separated
    privacy: Mapped[str] = mapped_column(String(10), default="public")

    publish_at: Mapped[datetime] = mapped_column(DateTime)   # UTC
    status: Mapped[str] = mapped_column(String(12), default=SCHEDULED)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    youtube_video_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    video: Mapped[Asset] = relationship(foreign_keys=[video_id])
    thumbnail: Mapped[Optional[Asset]] = relationship(foreign_keys=[thumbnail_id])
    account: Mapped[YouTubeAccount] = relationship()
    project: Mapped[Project] = relationship()

    @property
    def youtube_url(self) -> Optional[str]:
        return f"https://www.youtube.com/watch?v={self.youtube_video_id}" if self.youtube_video_id else None
