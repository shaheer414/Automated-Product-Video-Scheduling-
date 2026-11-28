"""Run with:  pytest -q   (needs the packages in requirements.txt)"""
from datetime import datetime

from app.main import clean_meta, parse_local
from app.security import decrypt, encrypt, hash_password, verify_password
from app.worker import backoff_minutes


def test_password_roundtrip():
    h = hash_password("correct horse")
    assert verify_password("correct horse", h)
    assert not verify_password("wrong", h)


def test_token_encryption():
    assert decrypt(encrypt("refresh-token-123")) == "refresh-token-123"


def test_timezone_conversion_to_utc():
    # Lahore is UTC+5 (no DST)
    assert parse_local("2026-12-01T18:30", "Asia/Karachi") == datetime(2026, 12, 1, 13, 30)
    assert parse_local("2026-12-01T18:30", "Bad/Zone") == datetime(2026, 12, 1, 18, 30)  # falls back to UTC


def test_backoff_is_exponential_and_capped():
    assert [backoff_minutes(n) for n in (1, 2, 3, 4)] == [5, 10, 20, 40]
    assert backoff_minutes(20) == 360


def test_metadata_cleaning():
    title, desc, tags = clean_meta("<b>Shoe</b>" + "x" * 200, "a<b>", "a, b, ,c")
    assert "<" not in title and len(title) <= 100 and desc == "ab" and tags == "a,b,c"
