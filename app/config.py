"""Central configuration, read from environment variables (or a .env file)."""
import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # dotenv is optional
    pass


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, default))


class Settings:
    base_url = os.getenv("BASE_URL", "http://localhost:8000")
    secret_key = os.getenv("SECRET_KEY", "dev-only-secret")
    fernet_key = os.getenv("FERNET_KEY", "")
    database_url = os.getenv("DATABASE_URL", "sqlite:///./app.db")
    https_only = os.getenv("HTTPS_ONLY", "0") == "1"

    google_client_id = os.getenv("GOOGLE_CLIENT_ID", "")
    google_client_secret = os.getenv("GOOGLE_CLIENT_SECRET", "")
    google_redirect_uri = os.getenv("GOOGLE_REDIRECT_URI", "http://localhost:8000/youtube/callback")

    r2_account_id = os.getenv("R2_ACCOUNT_ID", "")
    r2_access_key_id = os.getenv("R2_ACCESS_KEY_ID", "")
    r2_secret_access_key = os.getenv("R2_SECRET_ACCESS_KEY", "")
    r2_bucket = os.getenv("R2_BUCKET", "product-videos")

    max_video_bytes = _int("MAX_VIDEO_MB", 1024) * 1024 * 1024
    max_image_bytes = _int("MAX_IMAGE_MB", 10) * 1024 * 1024
    user_quota_bytes = _int("USER_QUOTA_MB", 2048) * 1024 * 1024

    worker_poll_seconds = _int("WORKER_POLL_SECONDS", 20)
    worker_threads = _int("WORKER_THREADS", 2)
    max_attempts = _int("MAX_ATTEMPTS", 4)


settings = Settings()

IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
VIDEO_TYPES = {"video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm"}
