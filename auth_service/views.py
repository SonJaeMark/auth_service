import json

import jwt
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

MIN_PASSWORD_LENGTH = 8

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

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


# ---------------------------------------------------------------- helpers


def _parse_json(request):
    try:
        return json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _error(message, status):
    return JsonResponse({"error": message}, status=status)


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
        return None, _error("Unauthorized", 401)
    if user.role != User.Role.ADMIN:
        return None, _error("Forbidden: admin only", 403)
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


def _positive_int(value, default):
    """Query string number >= 1, or None if invalid."""
    if value is None:
        return default
    if not value.isdecimal() or len(value) > 9 or int(value) < 1:
        return None
    return int(value)


def _user_json(user):
    data = {
        "userId": user.user_code,
        "email": user.email,
        "fullName": user.full_name,
        "role": user.role,
        "isActive": user.is_active,
        "createdAt": user.created_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "updatedAt": user.updated_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if user.role == User.Role.STUDENT:
        profile = getattr(user, "student_profile", None)
        if profile:
            data.update(
                studentId=profile.student_id,
                program=profile.program,
                yearLevel=profile.year_level,
                block=profile.block,
            )
    return data


# ---------------------------------------------------------------- endpoints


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
        return _error("Invalid JSON payload", 400)

    role = (data.get("role") or "").strip().upper()
    password = data.get("password") or ""
    first = (data.get("firstName") or "").strip()
    middle = (data.get("middleName") or "").strip()
    last = (data.get("lastName") or "").strip()

    if role not in {User.Role.STUDENT, User.Role.INSTRUCTOR}:
        return _error("role must be STUDENT or INSTRUCTOR", 400)
    if not password or not first or not last:
        return _error("password, firstName and lastName are required", 400)

    block = None
    if role == User.Role.STUDENT:
        block, block_error = _parse_block(data.get("block"))
        if block_error:
            return _error(block_error, 400)

    email_local = None
    if role == User.Role.INSTRUCTOR:
        if not middle:
            return _error("middleName is required for instructors", 400)
        try:
            email_local = build_instructor_email_local(first, middle, last)
        except ValueError as exc:
            return _error(str(exc), 400)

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
                        return _error("Student ID range is exhausted", 409)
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
        return _error("Could not generate a unique account, please try again", 409)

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
        return _error("Invalid JSON payload", 400)

    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    user = User.objects.filter(email=email, is_active=True).first()
    if not user or not verify_password(password, user.password_hash):
        return _error("Invalid credentials", 401)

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
        return _error("Invalid JSON payload", 400)

    raw_refresh = (data.get("refreshToken") or "").strip()
    if not raw_refresh:
        return _error("refreshToken is required", 400)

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
        return _error("Invalid or expired refresh token", 401)

    access_token, expires_in = create_access_token(token_record.user)
    return JsonResponse({"accessToken": access_token, "expiresIn": expires_in})


@csrf_exempt
@require_POST
def logout(request):
    user = _get_bearer_user(request)
    if not user:
        return _error("Unauthorized", 401)

    data = _parse_json(request)
    if data is None:
        return _error("Invalid JSON payload", 400)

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
        return _error("Unauthorized", 401)

    return JsonResponse(
        {
            "userId": user.user_code,
            "email": user.email,
            "fullName": user.full_name,
            "role": user.role,
        }
    )


# ---------------------------------------------------------------- admin


@require_GET
def list_users(request):
    _, denied = _require_admin(request)
    if denied:
        return denied

    users = User.objects.select_related("student_profile").order_by(
        "created_at", "user_code"
    )

    role = request.GET.get("role", "").strip().upper()
    if role:
        if role not in User.Role.values:
            return _error("role must be STUDENT, INSTRUCTOR or ADMIN", 400)
        users = users.filter(role=role)

    is_active = request.GET.get("isActive", "").strip().lower()
    if is_active:
        if is_active not in ("true", "false"):
            return _error("isActive must be true or false", 400)
        users = users.filter(is_active=is_active == "true")

    search = request.GET.get("search", "").strip()
    if search:
        users = users.filter(
            Q(email__icontains=search)
            | Q(full_name__icontains=search)
            | Q(student_profile__student_id__icontains=search)
        )

    page = _positive_int(request.GET.get("page"), 1)
    page_size = _positive_int(request.GET.get("pageSize"), DEFAULT_PAGE_SIZE)
    if page is None or page_size is None:
        return _error("page and pageSize must be whole numbers, 1 or more", 400)
    page_size = min(page_size, MAX_PAGE_SIZE)
    start = (page - 1) * page_size

    return JsonResponse(
        {
            "count": users.count(),
            "page": page,
            "pageSize": page_size,
            "results": [_user_json(u) for u in users[start : start + page_size]],
        }
    )


@csrf_exempt
@require_http_methods(["PATCH"])
def set_user_status(request, user_code):
    admin, denied = _require_admin(request)
    if denied:
        return denied

    data = _parse_json(request)
    if not isinstance(data, dict) or not isinstance(data.get("isActive"), bool):
        return _error('Body must be {"isActive": true} or {"isActive": false}', 400)
    is_active = data["isActive"]

    with transaction.atomic():
        user = User.objects.select_for_update().filter(user_code=user_code).first()
        if user is None:
            return _error("User not found", 404)
        if user.pk == admin.pk and not is_active:
            return _error("You cannot deactivate your own account", 409)

        user.is_active = is_active
        user.save(update_fields=["is_active", "updated_at"])
        StudentProfile.objects.filter(user=user).update(is_active=is_active)
        InstructorProfile.objects.filter(user=user).update(is_active=is_active)

        # Deactivating must kill existing sessions.
        if not is_active:
            RefreshToken.objects.filter(user=user, revoked_at__isnull=True).update(
                revoked_at=timezone.now()
            )

    return JsonResponse(_user_json(user))

@csrf_exempt
@require_POST
def change_password(request):
    user = _get_bearer_user(request)
    if not user:
        return _error("Unauthorized", 401)

    data = _parse_json(request)
    if not isinstance(data, dict):
        return _error("Invalid JSON payload", 400)

    current = data.get("currentPassword")
    new = data.get("newPassword")
    if not isinstance(current, str) or not isinstance(new, str) or not current or not new:
        return _error("currentPassword and newPassword are required", 400)
    if len(new) < MIN_PASSWORD_LENGTH:
        return _error(
            f"newPassword must be at least {MIN_PASSWORD_LENGTH} characters", 400
        )
    if new == current:
        return _error("newPassword must be different from currentPassword", 400)

    # 403, not 401: clients treat 401 as "token expired" and try to refresh.
    if not verify_password(current, user.password_hash):
        return _error("Current password is incorrect", 403)

    with transaction.atomic():
        user.password_hash = hash_password(new)
        user.save(update_fields=["password_hash", "updated_at"])

        # Sign out every other device, then give this one a fresh session.
        RefreshToken.objects.filter(user=user, revoked_at__isnull=True).update(
            revoked_at=timezone.now()
        )
        access_token, expires_in = create_access_token(user)
        raw_refresh, refresh_hash, expires_at = create_refresh_token_value()
        RefreshToken.objects.create(
            user=user, token_hash=refresh_hash, expires_at=expires_at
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