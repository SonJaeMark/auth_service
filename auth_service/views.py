import json

import jwt
from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from auth_service.auth_utils import (
    EMAIL_DOMAIN,
    STUDENT_ID_MAX,
    STUDENT_ID_START,
    build_instructor_email_local,
    create_access_token,
    create_refresh_token_value,
    decode_access_token,
    generate_user_code,
    hash_password,
    hash_token,
    verify_password,
)

from .models import InstructorProfile, RefreshToken, StudentProfile, User


def _parse_json(request):
    try:
        return json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _get_bearer_user(request):
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return None
    token = auth_header.removeprefix("Bearer ").strip()
    if not token:
        return None
    try:
        claims = decode_access_token(token)
    except jwt.PyJWTError:
        return None

    user_code = claims.get("sub")
    if not user_code:
        return None
    return User.objects.filter(user_code=user_code, is_active=True).first()


def _require_admin(request):
    """Returns (admin_user, error_response)."""
    user = _get_bearer_user(request)
    if not user:
        return None, JsonResponse({"error": "Unauthorized"}, status=401)
    if user.role != User.Role.ADMIN:
        return None, JsonResponse(
            {"error": "Forbidden: only an admin can register accounts"}, status=403
        )
    return user, None


def _next_student_id():
    """424001234, 424001235, ... or None when 424009999 is used up."""
    last = (
        StudentProfile.objects.filter(student_id__regex=r"^42400[0-9]{4}$")
        .order_by("-student_id")
        .values_list("student_id", flat=True)
        .first()
    )
    number = STUDENT_ID_START if last is None else max(STUDENT_ID_START, int(last) + 1)
    return None if number > STUDENT_ID_MAX else str(number)


def _unique_instructor_email(local_part):
    """jb.delacruz@ntc.edu.ph, or jb.delacruz2@... if that one is taken."""
    candidate = f"{local_part}@{EMAIL_DOMAIN}"
    suffix = 2
    while (
        User.objects.filter(email=candidate).exists()
        or InstructorProfile.objects.filter(ntc_email=candidate).exists()
    ):
        candidate = f"{local_part}{suffix}@{EMAIL_DOMAIN}"
        suffix += 1
    return candidate

def _parse_block(value):
    """Returns (block, error_message). Empty -> (None, None)."""
    if value in (None, ""):
        return None, None
    if isinstance(value, (bool, float)):
        return None, "block must be a whole number"
    try:
        block = int(str(value).strip())
    except ValueError:
        return None, "block must be a whole number"
    if block < 1:
        return None, "block must be 1 or more"
    return block, None

@require_GET
def health_check(request):
    return JsonResponse(
        {
            "status": "UP",
            "service": "auth-service",
            "timestamp": timezone.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        status=200,
    )


@csrf_exempt
@require_POST
def register(request):
    _, denied = _require_admin(request)
    if denied:
        return denied

    data = _parse_json(request)
    if data is None:
        return JsonResponse({"error": "Invalid JSON payload"}, status=400)

    role = (data.get("role") or "").strip().upper()
    password = data.get("password") or ""
    first = (data.get("firstName") or "").strip()
    middle = (data.get("middleName") or "").strip()
    last = (data.get("lastName") or "").strip()

    if role not in {User.Role.STUDENT, User.Role.INSTRUCTOR}:
        return JsonResponse(
            {"error": "role must be STUDENT or INSTRUCTOR"}, status=400
        )
    if not password or not first or not last:
        return JsonResponse(
            {"error": "password, firstName and lastName are required"}, status=400
        )

    block = None
    if role == User.Role.STUDENT:
        block, block_error = _parse_block(data.get("block"))
        if block_error:
            return JsonResponse({"error": block_error}, status=400)

    email_local = None
    if role == User.Role.INSTRUCTOR:
        if not middle:
            return JsonResponse(
                {"error": "middleName is required for instructors"}, status=400
            )
        try:
            email_local = build_instructor_email_local(first, middle, last)
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)

    full_name = " ".join(part for part in (first, middle, last) if part)
    user = None
    student_id = None

    # Retry in case two admins register at the same moment and get the same ID/email.
    for _ in range(5):
        try:
            with transaction.atomic():
                if role == User.Role.STUDENT:
                    student_id = _next_student_id()
                    if student_id is None:
                        return JsonResponse(
                            {"error": "Student ID range is exhausted"}, status=409
                        )
                    email = f"{student_id}@{EMAIL_DOMAIN}"
                else:
                    email = _unique_instructor_email(email_local)

                user = User.objects.create(
                    user_code=generate_user_code(),
                    email=email,
                    password_hash=hash_password(password),
                    full_name=full_name,
                    role=role,
                    is_active=True,
                )

                if role == User.Role.STUDENT:
                    StudentProfile.objects.create(
                        user=user,
                        student_id=student_id,
                        firstname=first,
                        middlename=middle,
                        lastname=last,
                        program=data.get("program"),
                        year_level=data.get("yearLevel"),
                        block=block,  
                        ntc_email=email,
                        is_active=True,
                    )
                else:
                    InstructorProfile.objects.create(
                        user=user,
                        firstname=first,
                        middlename=middle,
                        lastname=last,
                        ntc_email=email,
                        subjects=data.get("subjects") or [],
                        is_active=True,
                    )
            break
        except IntegrityError:
            user = None
            continue

    if user is None:
        return JsonResponse(
            {"error": "Could not generate a unique account, please try again"},
            status=409,
        )

    body = {
        "userId": user.user_code,
        "email": user.email,
        "fullName": user.full_name,
        "role": user.role,
        "createdAt": user.created_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if student_id:
        body["studentId"] = student_id
        body["block"] = block
    return JsonResponse(body, status=201)

@csrf_exempt
@require_POST
def login(request):
    data = _parse_json(request)
    if data is None:
        return JsonResponse({"error": "Invalid JSON payload"}, status=400)

    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    user = User.objects.filter(email=email, is_active=True).first()
    if not user or not verify_password(password, user.password_hash):
        return JsonResponse({"error": "Invalid credentials"}, status=401)

    access_token, expires_in = create_access_token(user)
    raw_refresh, refresh_hash, expires_at = create_refresh_token_value()

    RefreshToken.objects.create(
        user=user,
        token_hash=refresh_hash,
        expires_at=expires_at,
    )

    return JsonResponse(
        {
            "accessToken": access_token,
            "refreshToken": raw_refresh,
            "tokenType": "Bearer",
            "expiresIn": expires_in,
        },
        status=200,
    )


@csrf_exempt
@require_POST
def refresh_token(request):
    data = _parse_json(request)
    if data is None:
        return JsonResponse({"error": "Invalid JSON payload"}, status=400)

    raw_refresh = (data.get("refreshToken") or "").strip()
    if not raw_refresh:
        return JsonResponse({"error": "refreshToken is required"}, status=400)

    token_record = (
        RefreshToken.objects.select_related("user")
        .filter(
            token_hash=hash_token(raw_refresh),
            revoked_at__isnull=True,
            expires_at__gt=timezone.now(),
            user__is_active=True,
        )
        .first()
    )
    if not token_record:
        return JsonResponse({"error": "Invalid or expired refresh token"}, status=401)

    access_token, expires_in = create_access_token(token_record.user)
    return JsonResponse(
        {
            "accessToken": access_token,
            "expiresIn": expires_in,
        },
        status=200,
    )


@csrf_exempt
@require_POST
def logout(request):
    user = _get_bearer_user(request)
    if not user:
        return JsonResponse({"error": "Unauthorized"}, status=401)

    data = _parse_json(request)
    if data is None:
        return JsonResponse({"error": "Invalid JSON payload"}, status=400)

    raw_refresh = (data.get("refreshToken") or "").strip()
    if raw_refresh:
        RefreshToken.objects.filter(
            user=user,
            token_hash=hash_token(raw_refresh),
            revoked_at__isnull=True,
        ).update(revoked_at=timezone.now())

    return HttpResponse(status=204)


@require_GET
def me(request):
    user = _get_bearer_user(request)
    if not user:
        return JsonResponse({"error": "Unauthorized"}, status=401)

    return JsonResponse(
        {
            "userId": user.user_code,
            "email": user.email,
            "fullName": user.full_name,
            "role": user.role,
        },
        status=200,
    )
