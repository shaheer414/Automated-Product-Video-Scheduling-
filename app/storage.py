"""Cloudflare R2 (S3-compatible) helpers.

Browsers upload straight to R2 with presigned URLs, so large videos never pass through
(or sit in the memory of) the web server.
"""
from functools import lru_cache

import boto3
from botocore.config import Config

from .config import settings


@lru_cache(maxsize=1)
def client():
    return boto3.client(
        "s3",
        endpoint_url=f"https://{settings.r2_account_id}.r2.cloudflarestorage.com",
        aws_access_key_id=settings.r2_access_key_id,
        aws_secret_access_key=settings.r2_secret_access_key,
        region_name="auto",
        config=Config(signature_version="s3v4", retries={"max_attempts": 5, "mode": "standard"}),
    )


def presign_put(key: str, content_type: str, expires: int = 3600) -> str:
    return client().generate_presigned_url(
        "put_object",
        Params={"Bucket": settings.r2_bucket, "Key": key, "ContentType": content_type},
        ExpiresIn=expires,
    )


def presign_get(key: str, expires: int = 3600) -> str:
    return client().generate_presigned_url(
        "get_object", Params={"Bucket": settings.r2_bucket, "Key": key}, ExpiresIn=expires
    )


def head_size(key: str) -> int | None:
    """Size in bytes of the object, or None if it does not exist."""
    try:
        return client().head_object(Bucket=settings.r2_bucket, Key=key)["ContentLength"]
    except Exception:
        return None


def delete(key: str) -> None:
    try:
        client().delete_object(Bucket=settings.r2_bucket, Key=key)
    except Exception:
        pass


def download_to(key: str, fileobj) -> None:
    """Streams the object to disk in chunks (multi-threaded by boto3 for big files)."""
    client().download_fileobj(settings.r2_bucket, key, fileobj)
