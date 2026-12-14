import hashlib
import re
import secrets
import unicodedata
import uuid
from datetime import UTC, datetime, timedelta

import jwt
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password

EMAIL_DOMAIN = "ntc.edu.ph"
STUDENT_ID_START = 424001234
STUDENT_ID_MAX = 424009999  # 42400 + 4 digits


def hash_password(raw_password: str) -> str:
    return make_password(raw_password)


def verify_password(raw_password: str, encoded_hash: str) -> bool:
    return check_password(raw_password, encoded_hash)


def generate_user_code() -> str:
    return f"usr_{uuid.uuid4().hex[:8]}"


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_access_token(user) -> tuple[str, int]:
    ttl = settings.ACCESS_TOKEN_TTL_SECONDS
    now = datetime.now(UTC)
    payload = {
        "iss": settings.JWT_ISSUER,
        "sub": user.user_code,
        # "sub": user.user_code,
        "uid": str(user.id), 
        "email": user.email,
        "fullName": user.full_name,  # add
        "role": user.role,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
    }
    if user.role == "STUDENT":
        profile = getattr(user, "student_profile", None)  # missing profile -> None
        if profile:
            payload["studentId"] = profile.student_id
            payload["yearLevel"] = profile.year_level
    token = jwt.encode(
        payload, settings.JWT_SIGNING_SECRET, algorithm=settings.JWT_ALGORITHM
    )
    return token, ttl


def decode_access_token(token: str) -> dict:
    return jwt.decode(
        token, settings.JWT_SIGNING_SECRET, algorithms=[settings.JWT_ALGORITHM]
    )


def create_refresh_token_value() -> tuple[str, str, datetime]:
    raw_token = secrets.token_urlsafe(48)
    token_hash = hash_token(raw_token)
    expires_at = datetime.now(UTC) + timedelta(days=settings.REFRESH_TOKEN_TTL_DAYS)
    return raw_token, token_hash, expires_at


def split_full_name(full_name: str) -> tuple[str, str]:
    parts = [p for p in full_name.strip().split() if p]
    if not parts:
        return "User", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


def _clean_name_part(value: str) -> str:
    """'Dela Cruz' -> 'delacruz', 'Ñoño' -> 'nono'."""
    ascii_only = (
        unicodedata.normalize("NFKD", value or "")
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    return re.sub(r"[^a-z0-9]", "", ascii_only.lower())


def build_instructor_email_local(first: str, middle: str, last: str) -> str:
    """Juan / Boni / Dela Cruz -> 'jb.delacruz'."""
    first_initial = _clean_name_part(first)[:1]
    middle_initial = _clean_name_part(middle)[:1]
    last_clean = _clean_name_part(last)
    if not (first_initial and middle_initial and last_clean):
        raise ValueError(
            "firstName, middleName and lastName must contain letters or digits"
        )
    return f"{first_initial}{middle_initial}.{last_clean}"
