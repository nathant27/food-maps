from fastapi import FastAPI, HTTPException, Depends, File, Query, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import text, func, case, or_, true, inspect as sa_inspect
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Any
from backend.aws_secrets import load_aws_secrets
from backend.env_loader import load_project_env
from backend.ai.errors import AIError
import hashlib
import hmac
import jwt
import json
import os
import re
import secrets
import string
from urllib.parse import quote, urlencode
from passlib.context import CryptContext
from backend.email_service import (
    send_reset_email,
    send_verification_email as send_verification_email_message,
    send_volunteer_signup_email,
    send_contact_message_email,
)
from backend.timefmt import best_by_iso, local_display, utc_iso, zone
from backend import account_stats
from backend.schemas import (
    DistributionCenterResponse,
    DistributionCenterWithInventory,
    CenterInventoryResponse,
    UserRegisterRequest,
    UserLoginRequest,
    ApprovalCodeGenerateRequest,
    AdminUserCommunityUpdate,
    JoinCommunityRequest,
    CommunityPrivateMapUpdate,
    ForgotPasswordRequest,
    ResetPasswordRequest,
    ImpactEntryCreate,
    ImpactEntryUpdate,
)
from backend.models import (
    Base, FoodResource, User, UserRole, FoodCategory, PerishabilityLevel,
    DistributionCenter, CenterInventory, Message, DonationSchedule, 
    DonationReminder, RecurrenceFrequency, ReminderStatus, Feedback,
    FeedbackType, FeedbackStatus, SafetyReport, ReportType,
    FavoriteLocation, ListingCategory, PageContent, NewsletterSubscription,
    ApprovalCode, PlatformSetting, UserCommunity, public_listing_clause,
    VolunteerSignup, ContactMessage, ImpactEntry,
)
# Register AI models on the shared Base so create_all() picks them up
from backend.ai import models as ai_models  # noqa: F401
from threading import Timer, Lock
from twilio.rest import Client
from backend.db import engine, SessionLocal, get_db

pwd_context = CryptContext(schemes=["argon2", "bcrypt"], deprecated="auto")

# Helper function to generate unique referral codes
def generate_referral_code():
    """Generate a unique 8-character referral code"""
    alphabet = string.ascii_uppercase + string.digits
    return ''.join(secrets.choice(alphabet) for _ in range(8))

load_project_env()
load_aws_secrets()

# Interactive API docs expose every route and schema; keep them off in
# production unless explicitly enabled.
_api_docs_enabled = (os.getenv("ENABLE_API_DOCS") or "").strip().lower() in {"1", "true", "yes", "on"}
app = FastAPI(
    title="Do Good Food Maps Agentic API",
    version="1.0.0",
    docs_url="/docs" if _api_docs_enabled else None,
    redoc_url="/redoc" if _api_docs_enabled else None,
    openapi_url="/openapi.json" if _api_docs_enabled else None,
)

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
# The document root. Only frontend/ is web-reachable; keeping it separate from
# PROJECT_ROOT is what stops .env, backend/ and guides/ from being served.
FRONTEND_DIR = os.path.join(PROJECT_ROOT, 'frontend')
# Static files will be mounted at the end of the file, after all routes
security = HTTPBearer()
# Optional bearer for endpoints where auth is not required but can tailor results
optional_security = HTTPBearer(auto_error=False)

# Twilio SMS configuration
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN")
TWILIO_PHONE_NUMBER = os.getenv("TWILIO_PHONE_NUMBER")  # Default Twilio number




DEFAULT_CORS_ORIGINS = (
    "https://dogoodfoodmaps.com",
    "https://www.dogoodfoodmaps.com",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
)


def _cors_origins() -> List[str]:
    """Origins allowed to call the API cross-site (CORS_ORIGINS, comma-separated).

    The site itself is same-origin and unaffected; this only limits other
    websites. CORS_ORIGINS=* restores the old allow-all behaviour.
    """
    raw = os.getenv("CORS_ORIGINS")
    if raw and raw.strip():
        return [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]
    origins = list(DEFAULT_CORS_ORIGINS)
    public = (os.getenv("PUBLIC_BASE_URL") or "").strip().rstrip("/")
    if public and public not in origins:
        origins.append(public)
    return origins


# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _http_exception_response(exc: HTTPException) -> JSONResponse:
    """Render an HTTPException without leaking internals on a 5xx.

    AIError bodies are built from canned, localized text (never exception
    strings), and the chat UI branches on their error_code/retryable, so
    they pass through intact.
    """
    if isinstance(exc, AIError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers)
    if exc.status_code >= 500:
        return JSONResponse(status_code=exc.status_code, content={"detail": "Internal server error"})
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.exception_handler(HTTPException)
async def secure_http_exception_handler(request: Request, exc: HTTPException):
    """Avoid leaking internal server details through HTTP 500 responses."""
    return _http_exception_response(exc)


@app.middleware("http")
async def add_cache_control_headers(request: Request, call_next):
    """Avoid stale frontend assets requiring hard refreshes in development and production."""
    path = request.url.path
    relative_path = path.lstrip("/")
    # Only frontend/ and uploads/ are mounted, so repository internals are out
    # of reach by construction. This stays as cheap defense in depth for
    # dotfile paths; it no longer needs to consult gitignore.
    if relative_path and any(part.startswith(".") for part in relative_path.split("/") if part):
        return JSONResponse(status_code=404, content={"detail": "Not Found"})

    response = await call_next(request)

    # Keep API responses unchanged; only control cache behavior for frontend routes/assets.
    path = path.lower()
    if not path.startswith("/api"):
        if path in {"/", ""} or path.endswith(".html"):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        elif path.endswith((".js", ".css", ".map")):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"

    return response

# NOTE: Use Base imported from models; do not re-declare another Base here
# JWT settings
JWT_SECRET = os.getenv("JWT_SECRET")
if not JWT_SECRET or len(JWT_SECRET) < 16:
    # Fail closed: refuse to start with a weak/missing JWT secret rather
    # than fall back to a known literal that anyone reading the source
    # could use to forge tokens.
    raise RuntimeError(
        "JWT_SECRET environment variable is required and must be at least "
        "16 characters long."
    )
JWT_ALGORITHM = "HS256"
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL")
if not PUBLIC_BASE_URL:
    raise RuntimeError("PUBLIC_BASE_URL environment variable is required")


def get_public_base_url() -> str:
    """Return the user-facing base URL configured in environment."""
    return PUBLIC_BASE_URL.rstrip("/")


# Global request input constraints for API routes.
MAX_API_BODY_BYTES = 64 * 1024
# Per-path overrides for multipart upload endpoints whose handlers enforce
# their own size caps. Keep these slightly above the handler cap so we don't
# pre-empt the handler's friendlier error message.
UPLOAD_PATH_LIMITS = {
    "/api/ai/voice": 26 * 1024 * 1024,        # handler caps at 25MB
    "/api/ai/upload_image": 9 * 1024 * 1024,  # handler caps at 8MB
    "/api/ai/vision-listing": 9 * 1024 * 1024,  # handler caps at 8MB
    "/api/ai/transcribe": 26 * 1024 * 1024,   # handler caps at 25MB
    "/api/pages/landing/slideshow-photo": 1024 * 1024 + 64 * 1024,  # handler caps at 1000KB
    # JSON routes that legitimately carry more than 64KB: a pasted CSV
    # inventory in chat (message max 200k chars) and up to 100 bulk rows.
    "/api/ai/chat": 512 * 1024,
    "/api/ai/bulk-listings": 512 * 1024,
    "/api/ai/enrich-listings": 512 * 1024,
}


def _max_body_bytes_for(path: str) -> int:
    return UPLOAD_PATH_LIMITS.get(path.rstrip("/"), MAX_API_BODY_BYTES)


MAX_QUERY_STRING_BYTES = 2048
MAX_QUERY_PARAM_NAME_CHARS = 64
MAX_QUERY_PARAM_VALUE_CHARS = 512
MAX_JSON_STRING_CHARS = 5000
# Per-path override for routes whose payload is legitimately one long string.
# The admin page editor stores a whole page's editable fields under one key,
# and the Impact Story catalog puts every city and story in a single JSON
# string, so 5000 chars rejects an ordinary save. Values here stay under
# MAX_API_BODY_BYTES, which remains the real ceiling, and the handler still
# sanitizes every field (see _sanitize_page_field_value).
LONG_JSON_STRING_PATH_PREFIXES = (
    ("/api/pages/", 60_000),
    # Matches AIChatRequest.message max_length (pasted CSV inventories).
    ("/api/ai/chat", 200_000),
)


def _max_json_string_chars_for(path: str) -> int:
    lowered = (path or "").lower()
    for prefix, limit in LONG_JSON_STRING_PATH_PREFIXES:
        if lowered.startswith(prefix):
            return limit
    return MAX_JSON_STRING_CHARS
MAX_JSON_KEY_CHARS = 128
MAX_JSON_OBJECT_KEYS = 200
MAX_JSON_ARRAY_ITEMS = 500
MAX_JSON_NESTING_DEPTH = 20


def _contains_disallowed_control_chars(value: str) -> bool:
    for ch in value:
        code = ord(ch)
        if (code < 32 and ch not in {"\n", "\r", "\t"}) or code == 127:
            return True
    return False


def _sanitize_text(value: str, *, max_chars: int, label: str) -> str:
    if len(value) > max_chars:
        raise HTTPException(status_code=413, detail=f"{label} is too large")
    if _contains_disallowed_control_chars(value):
        raise HTTPException(status_code=400, detail=f"{label} contains invalid characters")
    return value.strip()


def _sanitize_json_payload(value: Any, depth: int = 0, max_string_chars: Optional[int] = None) -> Any:
    if depth > MAX_JSON_NESTING_DEPTH:
        raise HTTPException(status_code=400, detail="JSON payload is too deeply nested")

    string_cap = MAX_JSON_STRING_CHARS if max_string_chars is None else max_string_chars

    if isinstance(value, dict):
        if len(value) > MAX_JSON_OBJECT_KEYS:
            raise HTTPException(status_code=413, detail="JSON object has too many fields")
        sanitized: Dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise HTTPException(status_code=400, detail="JSON object keys must be strings")
            clean_key = _sanitize_text(key, max_chars=MAX_JSON_KEY_CHARS, label="JSON field name")
            sanitized[clean_key] = _sanitize_json_payload(item, depth + 1, string_cap)
        return sanitized

    if isinstance(value, list):
        if len(value) > MAX_JSON_ARRAY_ITEMS:
            raise HTTPException(status_code=413, detail="JSON array is too large")
        return [_sanitize_json_payload(item, depth + 1, string_cap) for item in value]

    if isinstance(value, str):
        return _sanitize_text(value, max_chars=string_cap, label="JSON field value")

    # JSON scalar values allowed as-is.
    if isinstance(value, (int, float, bool)) or value is None:
        return value

    raise HTTPException(status_code=400, detail="Unsupported JSON value")


def _validate_query_params(request: Request) -> None:
    if len(request.url.query) > MAX_QUERY_STRING_BYTES:
        raise HTTPException(status_code=413, detail="Query string is too large")

    for key, value in request.query_params.multi_items():
        _sanitize_text(key, max_chars=MAX_QUERY_PARAM_NAME_CHARS, label="Query parameter name")
        _sanitize_text(value, max_chars=MAX_QUERY_PARAM_VALUE_CHARS, label="Query parameter value")


async def _set_request_body(request: Request, body: bytes) -> None:
    async def receive() -> dict:
        return {"type": "http.request", "body": body, "more_body": False}

    request._receive = receive


@app.middleware("http")
async def sanitize_api_input(request: Request, call_next):
    """Validate and sanitize user-provided API input before endpoint handlers run.

    The HTTPExceptions raised below have to be turned into responses here.
    Starlette applies the registered exception handlers in ExceptionMiddleware,
    which sits *inside* this middleware, so anything raised before call_next()
    reaches ServerErrorMiddleware instead and every rejection - a body over the
    size cap, a malformed JSON payload - is served as a bare 500 with the real
    status lost.
    """
    try:
        return await _sanitize_api_input(request, call_next)
    except HTTPException as exc:
        return _http_exception_response(exc)


async def _sanitize_api_input(request: Request, call_next):
    path = request.url.path.lower()

    if path.startswith("/api"):
        _validate_query_params(request)

        max_body_bytes = _max_body_bytes_for(path)

        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > max_body_bytes:
                    raise HTTPException(status_code=413, detail="Request body is too large")
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid Content-Length header")

        if request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
            body = await request.body()
            if len(body) > max_body_bytes:
                raise HTTPException(status_code=413, detail="Request body is too large")

            if body:
                content_type = request.headers.get("content-type", "").lower()

                if "application/json" in content_type:
                    try:
                        parsed = json.loads(body.decode("utf-8"))
                    except UnicodeDecodeError:
                        raise HTTPException(status_code=400, detail="Request body must be valid UTF-8")
                    except json.JSONDecodeError:
                        raise HTTPException(status_code=400, detail="Malformed JSON request body")

                    sanitized_payload = _sanitize_json_payload(
                        parsed, max_string_chars=_max_json_string_chars_for(path)
                    )
                    sanitized_body = json.dumps(sanitized_payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                    await _set_request_body(request, sanitized_body)
                elif "application/x-www-form-urlencoded" in content_type:
                    try:
                        body.decode("utf-8")
                    except UnicodeDecodeError:
                        raise HTTPException(status_code=400, detail="Request body must be valid UTF-8")
                    # We consumed the body via request.body(); put it back so
                    # downstream form parsers can read it.
                    await _set_request_body(request, body)
                else:
                    # multipart/form-data, application/octet-stream, etc.
                    # We've already consumed the body; re-inject it so the
                    # endpoint's UploadFile / Form parsers can read it.
                    await _set_request_body(request, body)

    return await call_next(request)


# Login rate limiting: max 5 attempts per 10-minute window.
LOGIN_RATE_LIMIT_MAX_ATTEMPTS = 5
LOGIN_RATE_LIMIT_WINDOW = timedelta(minutes=10)
login_attempts_by_key: Dict[str, List[datetime]] = {}
login_attempts_lock = Lock()

# Signup rate limiting: max 3 attempts per 30-minute window.
SIGNUP_RATE_LIMIT_MAX_ATTEMPTS = 3
SIGNUP_RATE_LIMIT_WINDOW = timedelta(minutes=30)
signup_attempts_by_ip: Dict[str, List[datetime]] = {}
signup_attempts_lock = Lock()

# Approval-code validate rate limiting: max 20 attempts per 10-minute window.
APPROVAL_VALIDATE_RATE_LIMIT_MAX_ATTEMPTS = 20
APPROVAL_VALIDATE_RATE_LIMIT_WINDOW = timedelta(minutes=10)
approval_validate_attempts_by_ip: Dict[str, List[datetime]] = {}
approval_validate_attempts_lock = Lock()
# Per-account cap on community joins: the per-IP limit trusts X-Forwarded-For.
JOIN_COMMUNITY_RATE_LIMIT_MAX_ATTEMPTS = 10
JOIN_COMMUNITY_RATE_LIMIT_WINDOW = timedelta(minutes=10)
join_community_attempts_by_user: Dict[int, List[datetime]] = {}
join_community_attempts_lock = Lock()

APPROVAL_CODE_RE = re.compile(r"^[A-Z]{3}\d{6}$")

# Password reset flow rate limiting.
FORGOT_PASSWORD_RATE_LIMIT_MAX_ATTEMPTS = 5
RESET_PASSWORD_RATE_LIMIT_MAX_ATTEMPTS = 5
PASSWORD_RESET_RATE_LIMIT_WINDOW = timedelta(minutes=30)
forgot_password_attempts_by_key: Dict[str, List[datetime]] = {}
reset_password_attempts_by_key: Dict[str, List[datetime]] = {}
password_reset_attempts_lock = Lock()


def _verify_admin_bootstrap_secret(secret: Optional[str]) -> None:
    """Require ADMIN_SECRET for local bootstrap endpoints (make-admin, delete-user)."""
    admin_secret = os.getenv('ADMIN_SECRET')
    if not admin_secret or len(admin_secret) < 16:
        raise HTTPException(
            status_code=503,
            detail="Admin bootstrap endpoint disabled (ADMIN_SECRET not configured).",
        )
    if not secret or not hmac.compare_digest(str(secret), admin_secret):
        raise HTTPException(status_code=403, detail="Invalid secret")


def _normalize_email(email: Optional[str]) -> str:
    return (email or "").strip().lower()


def _find_user_by_email(db: Session, email: Optional[str]) -> Optional[User]:
    normalized = _normalize_email(email)
    if not normalized:
        return None
    return db.query(User).filter(func.lower(User.email) == normalized).first()


def _database_mode() -> str:
    db_url = (os.getenv("DATABASE_URL") or "").lower()
    return "local" if db_url.startswith("sqlite") else "cloud"


def _jwt_user_id(credentials: HTTPAuthorizationCredentials) -> int:
    payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
    if user_id is None:
        raise HTTPException(status_code=401, detail="Invalid token")
    return user_id


def _optional_viewer(
    credentials: Optional[HTTPAuthorizationCredentials],
    db: Session,
) -> Optional[User]:
    """Signed-in user for endpoints that also serve anonymous visitors."""
    if credentials is None or not getattr(credentials, "credentials", None):
        return None
    try:
        user_id = _jwt_user_id(credentials)
    except Exception:
        return None
    return db.query(User).filter(User.id == user_id).first()


def _require_user_from_credentials(
    credentials: HTTPAuthorizationCredentials,
    db: Session,
) -> User:
    """Resolve JWT → DB user. Missing row = stale session (wrong/local DB)."""
    user_id = _jwt_user_id(credentials)
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        mode = _database_mode()
        raise HTTPException(
            status_code=401,
            detail=(
                "Your session does not match this database. "
                "Please sign out and log in again"
                + (" with a local account (e.g. admin.smoke@example.com / password123)."
                   if mode == "local" else ".")
            ),
        )
    return user


def _ensure_local_sqlite_users(db: Session) -> None:
    """Seed known local accounts so role switching works without a prod sync."""
    db_url = (os.getenv("DATABASE_URL") or "").lower()
    allow = (os.getenv("ALLOW_SQLITE") or "").lower() in ("1", "true", "yes")
    # Both conditions, never either: these accounts have a known password,
    # so they must never be seeded into a real (MySQL/RDS) database.
    if not (db_url.startswith("sqlite") and allow) or os.getenv("AWS_SECRET_NAME"):
        return
    password = os.getenv("LOCAL_DEV_PASSWORD") or "password123"
    seeds = [
        ("admin.smoke@example.com", "Local Admin", UserRole.ADMIN, True),
        ("donor.smoke@example.com", "Local Donor", UserRole.DONOR, False),
        ("recipient.smoke@example.com", "Local Recipient", UserRole.RECIPIENT, False),
    ]
    created = 0
    for email, name, role, is_admin in seeds:
        existing = _find_user_by_email(db, email)
        if existing:
            # Keep password predictable for local smoke logins.
            try:
                if not existing.password_hash or not pwd_context.verify(password, existing.password_hash):
                    existing.password_hash = pwd_context.hash(password)
                # Keep role aligned with the smoke account identity.
                if existing.role != role:
                    existing.role = role
                if role == UserRole.ADMIN:
                    existing.is_admin = True
                    existing.role = UserRole.ADMIN
            except Exception:
                existing.password_hash = pwd_context.hash(password)
            continue
        db.add(User(
            name=name,
            email=email,
            password_hash=pwd_context.hash(password),
            role=role,
            is_admin=is_admin,
        ))
        created += 1
    db.commit()
    if created:
        print(f"[ok] local sqlite users seeded ({created} new); password={password}")
    else:
        print("[ok] local sqlite smoke users ready (password123)")


def _user_is_admin(user) -> bool:
    """Durable admin privilege (column), with legacy role==admin fallback."""
    if user is None:
        return False
    flag = getattr(user, "is_admin", None)
    if flag is True:
        return True
    if flag is False:
        # Explicit false — still allow legacy rows where role is admin but
        # the column was never backfilled (None is the common pre-backfill
        # state; False means intentionally cleared).
        pass
    try:
        return user.role == UserRole.ADMIN
    except Exception:
        return False


MIN_PASSWORD_LENGTH = 8
SIGNUP_ALLOWED_ROLES = {UserRole.DONOR, UserRole.RECIPIENT}


def _require_password_strength(password: Optional[str]) -> str:
    pwd = password or ""
    if len(pwd) < MIN_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"Password must be at least {MIN_PASSWORD_LENGTH} characters",
        )
    return pwd


def _issue_user_token(user: User) -> str:
    """Mint a 24h JWT from the current DB user row (source of truth)."""
    now = datetime.utcnow()
    payload = {
        "sub": str(user.id),
        "name": user.name,
        "email": user.email,
        "role": user.role.value if user.role else None,
        "is_admin": _user_is_admin(user),
        "community_id": user.community_id,
        "approval_number": user.approval_number,
        "address": user.address,
        "iat": now,
        "exp": now + timedelta(hours=24),
    }
    token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)
    if isinstance(token, bytes):
        token = token.decode("utf-8")
    return token


def _resolve_profile_role_update(new_role, *, jwt_is_admin: bool = False):
    """Return a role string to apply, or None if the change is not allowed.

    Non-admins may switch among donor/recipient/driver/volunteer.
    Restoring admin requires an existing privilege claim (JWT/DB is_admin).
    Switching away from admin never clears the durable is_admin flag.
    """
    role = str(new_role or "").strip().lower()
    allowed_roles = {"donor", "recipient", "driver", "volunteer"}
    if role in allowed_roles:
        return role
    if role == "admin" and jwt_is_admin is True:
        return "admin"
    return None


def _backfill_user_is_admin() -> None:
    """Ensure is_admin is true for every user whose active role is admin."""
    try:
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE users SET is_admin = 1 "
                "WHERE LOWER(CAST(role AS CHAR)) IN ('admin', 'ADMIN') "
                "AND (is_admin IS NULL OR is_admin = 0)"
            ))
    except Exception:
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    "UPDATE users SET is_admin = 1 "
                    "WHERE role = 'admin' AND (is_admin IS NULL OR is_admin = 0)"
                ))
        except Exception as exc:
            print(f"[warn] is_admin backfill skipped: {exc}")


def _backfill_user_communities() -> None:
    """Give every user with a signup community a matching membership row."""
    try:
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO user_communities (user_id, community_id, approval_code, joined_at) "
                "SELECT u.id, u.community_id, u.approval_number, COALESCE(u.created_at, CURRENT_TIMESTAMP) "
                "FROM users u "
                "WHERE u.community_id IS NOT NULL AND NOT EXISTS ("
                "SELECT 1 FROM user_communities uc "
                "WHERE uc.user_id = u.id AND uc.community_id = u.community_id)"
            ))
    except Exception as exc:
        print(f"[warn] user_communities backfill skipped: {exc}")


def _client_ip(request: Request) -> str:
    """Client IP for rate limiting.

    Uvicorn runs with --proxy-headers (Dockerfile, start_server.sh), which
    rewrites request.client from X-Forwarded-For only for trusted proxies
    (FORWARDED_ALLOW_IPS). Reading the raw header here would let any client
    spoof it and dodge the login/signup limits.
    """
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _login_rate_limit_key(request: Request, email: Optional[str]) -> str:
    normalized_email = (email or "").strip().lower()
    ip = _client_ip(request)
    if normalized_email:
        return f"email:{normalized_email}|ip:{ip}"
    return f"ip:{ip}"


def enforce_login_rate_limit(request: Request, email: Optional[str]) -> None:
    """Allow up to LOGIN_RATE_LIMIT_MAX_ATTEMPTS login attempts in LOGIN_RATE_LIMIT_WINDOW."""
    now = datetime.utcnow()
    cutoff = now - LOGIN_RATE_LIMIT_WINDOW
    key = _login_rate_limit_key(request, email)

    with login_attempts_lock:
        attempts = [ts for ts in login_attempts_by_key.get(key, []) if ts > cutoff]

        if len(attempts) >= LOGIN_RATE_LIMIT_MAX_ATTEMPTS:
            retry_after_seconds = int((attempts[0] + LOGIN_RATE_LIMIT_WINDOW - now).total_seconds())
            if retry_after_seconds < 1:
                retry_after_seconds = 1
            raise HTTPException(
                status_code=429,
                detail=(
                    "Too many login attempts. "
                    f"Please try again in about {retry_after_seconds // 60 + (1 if retry_after_seconds % 60 else 0)} minute(s)."
                )
            )

        attempts.append(now)
        login_attempts_by_key[key] = attempts


def enforce_signup_rate_limit(request: Request) -> None:
    """Allow up to SIGNUP_RATE_LIMIT_MAX_ATTEMPTS signup attempts in SIGNUP_RATE_LIMIT_WINDOW."""
    now = datetime.utcnow()
    cutoff = now - SIGNUP_RATE_LIMIT_WINDOW
    ip = _client_ip(request)

    with signup_attempts_lock:
        attempts = [ts for ts in signup_attempts_by_ip.get(ip, []) if ts > cutoff]

        if len(attempts) >= SIGNUP_RATE_LIMIT_MAX_ATTEMPTS:
            retry_after_seconds = int((attempts[0] + SIGNUP_RATE_LIMIT_WINDOW - now).total_seconds())
            if retry_after_seconds < 1:
                retry_after_seconds = 1
            raise HTTPException(
                status_code=429,
                detail=(
                    "Too many signup attempts. "
                    f"Please try again in about {retry_after_seconds // 60 + (1 if retry_after_seconds % 60 else 0)} minute(s)."
                )
            )

        attempts.append(now)
        signup_attempts_by_ip[ip] = attempts


def enforce_approval_validate_rate_limit(request: Request) -> None:
    """Allow up to APPROVAL_VALIDATE_RATE_LIMIT_MAX_ATTEMPTS lookups per window."""
    now = datetime.utcnow()
    cutoff = now - APPROVAL_VALIDATE_RATE_LIMIT_WINDOW
    ip = _client_ip(request)

    with approval_validate_attempts_lock:
        attempts = [ts for ts in approval_validate_attempts_by_ip.get(ip, []) if ts > cutoff]
        if len(attempts) >= APPROVAL_VALIDATE_RATE_LIMIT_MAX_ATTEMPTS:
            retry_after_seconds = int((attempts[0] + APPROVAL_VALIDATE_RATE_LIMIT_WINDOW - now).total_seconds())
            if retry_after_seconds < 1:
                retry_after_seconds = 1
            raise HTTPException(
                status_code=429,
                detail=(
                    "Too many approval code checks. "
                    f"Please try again in about {retry_after_seconds // 60 + (1 if retry_after_seconds % 60 else 0)} minute(s)."
                ),
            )
        attempts.append(now)
        approval_validate_attempts_by_ip[ip] = attempts


def _normalize_approval_code(raw: Optional[str]) -> str:
    return re.sub(r"\s+", "", str(raw or "")).upper()


def _approval_code_format_ok(code: str) -> bool:
    return bool(APPROVAL_CODE_RE.match(code or ""))


def _generate_approval_code_suffix() -> str:
    """Cryptographically random 6-digit suffix in [100000, 999999]."""
    n = secrets.randbelow(900000) + 100000
    return f"{n:06d}"


async def _community_name_for_id(community_id: Optional[int]) -> Optional[str]:
    if community_id is None:
        return None
    try:
        from backend.tools import _get_active_communities
        result = await _get_active_communities(max_results=500)
        for row in (result.get("communities") or []):
            if str(row.get("id")) == str(community_id):
                name = str(row.get("name") or "").strip()
                return name or None
    except Exception:
        pass
    try:
        from backend.ai.bulk_mysql import fetch_active_communities_mysql
        for row in fetch_active_communities_mysql(max_results=500):
            if str(row.get("id")) == str(community_id):
                name = str(row.get("name") or "").strip()
                return name or None
    except Exception:
        pass
    return None


def _find_open_approval_code(db: Session, code: str) -> Optional[ApprovalCode]:
    return (
        db.query(ApprovalCode)
        .filter(
            ApprovalCode.code == code,
            ApprovalCode.is_claimed == False,  # noqa: E712
            ApprovalCode.is_revoked == False,  # noqa: E712
        )
        .first()
    )


def _cas_claim_approval_code(db: Session, code_row: ApprovalCode, user_id: int) -> bool:
    """Claim the code only if it is still open; False means someone beat us to it."""
    claimed = (
        db.query(ApprovalCode)
        .filter(
            ApprovalCode.id == code_row.id,
            ApprovalCode.is_claimed == False,  # noqa: E712
            ApprovalCode.is_revoked == False,  # noqa: E712
        )
        .update(
            {
                ApprovalCode.is_claimed: True,
                ApprovalCode.claimed_by: user_id,
                ApprovalCode.claimed_at: datetime.utcnow(),
            },
            synchronize_session=False,
        )
    )
    return bool(claimed)


def _user_community_ids(db: Session, user: User) -> set:
    """Every community the user belongs to, signup ("home") community included."""
    ids = {
        int(cid)
        for (cid,) in db.query(UserCommunity.community_id).filter(UserCommunity.user_id == user.id)
    }
    if user.community_id is not None:
        ids.add(int(user.community_id))
    return ids


def _private_maps_for_user(db: Session, user: Optional[User]) -> List[DistributionCenter]:
    """Private-map communities the user can open (admins: all of them)."""
    if user is None:
        return []
    query = db.query(DistributionCenter).filter(
        DistributionCenter.private_map_enabled == True,  # noqa: E712
        or_(DistributionCenter.is_active == True, DistributionCenter.is_active.is_(None)),  # noqa: E712
    )
    if not _user_is_admin(user):
        ids = _user_community_ids(db, user)
        if not ids:
            return []
        query = query.filter(DistributionCenter.id.in_(ids))
    return query.order_by(DistributionCenter.name).all()


def _listing_visible_clause(db: Session, user: Optional[User]):
    """Listings the user may see or claim: public ones plus private ones on maps they can open."""
    if user is not None and _user_is_admin(user):
        return true()
    map_ids = [c.id for c in _private_maps_for_user(db, user)]
    if not map_ids:
        return public_listing_clause()
    return or_(public_listing_clause(), FoodResource.community_id.in_(map_ids))


def _user_memberships(db: Session, user: User) -> List[Dict[str, Any]]:
    ids = _user_community_ids(db, user)
    if not ids:
        return []
    centers = {
        c.id: c
        for c in db.query(DistributionCenter).filter(DistributionCenter.id.in_(ids)).all()
    }
    joined = {
        r.community_id: r.joined_at
        for r in db.query(UserCommunity).filter(UserCommunity.user_id == user.id).all()
    }
    rows = []
    for cid in ids:
        center = centers.get(cid)
        rows.append({
            "community_id": cid,
            "community_name": (center.name if center and center.name else f"Community #{cid}"),
            "private_map_enabled": bool(center and center.private_map_enabled),
            "is_home": user.community_id is not None and int(user.community_id) == cid,
            "joined_at": joined[cid].isoformat() if joined.get(cid) else None,
        })
    rows.sort(key=lambda r: (not r["is_home"], r["community_name"].lower()))
    return rows


def _ip_email_key(request: Request, email: Optional[str]) -> str:
    ip = _client_ip(request)
    email_part = (email or "").strip().lower()
    return f"ip:{ip}|email:{email_part or '-'}"


def _enforce_attempt_rate_limit(
    attempts_store: Dict[str, List[datetime]],
    max_attempts: int,
    request: Request,
    email: Optional[str],
    action_label: str,
) -> None:
    now = datetime.utcnow()
    cutoff = now - PASSWORD_RESET_RATE_LIMIT_WINDOW
    key = _ip_email_key(request, email)

    with password_reset_attempts_lock:
        attempts = [ts for ts in attempts_store.get(key, []) if ts > cutoff]
        if len(attempts) >= max_attempts:
            retry_after_seconds = int((attempts[0] + PASSWORD_RESET_RATE_LIMIT_WINDOW - now).total_seconds())
            if retry_after_seconds < 1:
                retry_after_seconds = 1
            retry_minutes = retry_after_seconds // 60 + (1 if retry_after_seconds % 60 else 0)
            raise HTTPException(
                status_code=429,
                detail=f"Too many {action_label} attempts. Please try again in about {retry_minutes} minute(s).",
            )

        attempts.append(now)
        attempts_store[key] = attempts


def enforce_forgot_password_rate_limit(request: Request, email: Optional[str]) -> None:
    _enforce_attempt_rate_limit(
        forgot_password_attempts_by_key,
        FORGOT_PASSWORD_RATE_LIMIT_MAX_ATTEMPTS,
        request,
        email,
        "password reset request",
    )


def enforce_reset_password_rate_limit(request: Request, email: Optional[str]) -> None:
    _enforce_attempt_rate_limit(
        reset_password_attempts_by_key,
        RESET_PASSWORD_RATE_LIMIT_MAX_ATTEMPTS,
        request,
        email,
        "password reset",
    )

# -----------------------------
# Serialization helpers
# -----------------------------

def serialize_user(user: Optional[User]) -> Optional[dict]:
    """Return a safe, minimal representation of a User for client responses."""
    if not user:
        return None
    try:
        return {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "role": user.role.value if getattr(user, "role", None) else None,
            "phone": getattr(user, "phone", None),
            "address": getattr(user, "address", None),
            "coords_lat": getattr(user, "coords_lat", None),
            "coords_lng": getattr(user, "coords_lng", None),
            "created_at": user.created_at.isoformat() if getattr(user, "created_at", None) else None,
            # Trust signals
            "trust_score": getattr(user, "trust_score", 50),
            "verified_by_aglf": getattr(user, "verified_by_aglf", False),
            "school_partner": getattr(user, "school_partner", False),
            "partner_badge": getattr(user, "partner_badge", None),
            "partner_since": user.partner_since.isoformat() if getattr(user, "partner_since", None) else None,
            "last_active": user.last_active.isoformat() if getattr(user, "last_active", None) else None,
        }
    except Exception:
        # Best-effort fallback to avoid breaking responses
        return {"id": getattr(user, "id", None), "name": getattr(user, "name", None)}


def _parse_client_datetime(value: Any, label: str) -> Optional[datetime]:
    """Parse an ISO-8601 time from the client into a naive UTC datetime.

    Browsers send toISOString() values like 2026-10-15T01:30:00.000Z, which
    MySQL rejects as a DATETIME literal. Blank clears the field."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid {label}")
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def serialize_listing(item: FoodResource, include_donor: bool = True, include_donor_contact: bool = False) -> dict:
    """Return a safe, client-friendly listing dict. Converts enums/datetimes and includes donor if available."""
    # Only include full donor details if listing is claimed, otherwise just include basic info
    donor_payload = None
    if include_donor and getattr(item, "donor", None):
        if include_donor_contact or item.status == 'claimed':
            donor_payload = serialize_user(item.donor)
        else:
            # For non-claimed listings, only include donor ID, not contact info
            donor_payload = {"id": item.donor.id} if item.donor else None
    
    # Enum helpers
    def ev(v):
        try:
            # If it's already an enum, get its value
            if hasattr(v, 'value'):
                return v.value
            # If it's a string, return as-is (might be enum value already stored as string)
            if isinstance(v, str):
                return v
            return v if v is not None else None
        except Exception:
            # Already a string or unexpected type
            return v

    # Parse images JSON column to a Python list (best effort)
    images_list = []
    raw_images = getattr(item, "images", None)
    if raw_images:
        if isinstance(raw_images, list):
            images_list = [str(x) for x in raw_images if isinstance(x, (str, bytes))]
        else:
            try:
                parsed_imgs = json.loads(raw_images)
                if isinstance(parsed_imgs, list):
                    images_list = [str(x) for x in parsed_imgs if isinstance(x, str)]
            except Exception:
                images_list = []

    return {
        "id": item.id,
        "donor_id": getattr(item, "donor_id", None),
        "recipient_id": getattr(item, "recipient_id", None),
        "title": getattr(item, "title", None),
        "description": getattr(item, "description", None),
        "category": ev(getattr(item, "category", None)),
        "qty": getattr(item, "qty", None),
        "unit": getattr(item, "unit", None),
        "perishability": ev(getattr(item, "perishability", None)),
        "expiration_date": best_by_iso(getattr(item, "expiration_date", None)),
        "date_label_type": getattr(item, "date_label_type", None),
        "address": getattr(item, "address", None),
        "coords_lat": getattr(item, "coords_lat", None),
        "coords_lng": getattr(item, "coords_lng", None),
        "community_id": getattr(item, "community_id", None),
        "is_private": bool(getattr(item, "is_private", False)),
        "pickup_window_start": utc_iso(item.pickup_window_start) if getattr(item, "pickup_window_start", None) else None,
        "pickup_window_end": utc_iso(item.pickup_window_end) if getattr(item, "pickup_window_end", None) else None,
        "status": getattr(item, "status", None),
        "claimed_at": utc_iso(item.claimed_at) if getattr(item, "claimed_at", None) else None,
        "urgency_score": getattr(item, "urgency_score", 0) or 0,
        "created_at": utc_iso(item.created_at) if getattr(item, "created_at", None) else None,
        "updated_at": utc_iso(item.updated_at) if getattr(item, "updated_at", None) else None,
        "verification_status": ev(getattr(item, "verification_status", None)),
        "is_refrigerated": getattr(item, "is_refrigerated", False) or False,
        "is_frozen": getattr(item, "is_frozen", False) or False,
        "safety_checklist_passed": getattr(item, "safety_checklist_passed", False) or False,
        "packaging_condition": getattr(item, "packaging_condition", "unknown"),
        "allergens": getattr(item, "allergens", None),
        "contamination_warning": getattr(item, "contamination_warning", None),
        "dietary_tags": getattr(item, "dietary_tags", None),
        "ingredients_list": getattr(item, "ingredients_list", None),
        "images": images_list,
        "donor": donor_payload,
    }


_listing_deadline_passed = account_stats.listing_deadline_passed


def listing_as_center_inventory_item(item: FoodResource, center_id: int) -> dict:
    """Shape a live listing as a school-inventory row for GET /api/centers/{id}/inventory."""
    serialized = serialize_listing(item, include_donor=False, include_donor_contact=False)
    cat_raw = str(serialized.get("category") or "packaged").strip().lower()
    try:
        category = FoodCategory(cat_raw)
    except Exception:
        category = FoodCategory.PACKAGED
    perish = None
    perish_raw = serialized.get("perishability")
    if perish_raw:
        try:
            perish = PerishabilityLevel(str(perish_raw).strip().lower())
        except Exception:
            perish = None
    now = datetime.utcnow()
    return {
        "id": item.id,
        "center_id": center_id,
        "listing_id": item.id,
        "name": str(item.title or "Food donation")[:255],
        "description": item.description,
        "category": category,
        "quantity": float(item.qty or 0),
        "unit": str(item.unit or "items")[:255],
        "perishability": perish,
        "expiration_date": item.expiration_date,
        "images": serialized.get("images") or None,
        "is_available": True,
        "created_at": item.created_at or now,
        "updated_at": item.updated_at or item.created_at or now,
    }


def _parse_inventory_images(raw) -> Optional[list]:
    if not raw:
        return None
    if isinstance(raw, list):
        return [str(x) for x in raw if isinstance(x, str)]
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(x) for x in parsed if isinstance(x, str)]
    except Exception:
        return None
    return None


def pantry_as_center_inventory_item(row: CenterInventory) -> dict:
    now = datetime.utcnow()
    return {
        "id": row.id,
        "center_id": row.center_id,
        "listing_id": None,
        "name": row.name,
        "description": row.description,
        "category": row.category,
        "quantity": float(row.quantity or 0),
        "unit": row.unit or "items",
        "perishability": row.perishability,
        "expiration_date": row.expiration_date,
        "images": _parse_inventory_images(row.images),
        "is_available": bool(row.is_available) if row.is_available is not None else True,
        "created_at": row.created_at or now,
        "updated_at": row.updated_at or row.created_at or now,
    }


def verify_token(credentials: HTTPAuthorizationCredentials = Depends(security)):
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return payload
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid token")

def verify_admin(credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Verify user is authenticated and has durable admin privilege."""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user or not _user_is_admin(user):
            raise HTTPException(status_code=403, detail="Admin access required")
        
        return user
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Authorization error")


import os
HTML_DIR = FRONTEND_DIR

def get_html_content(filename):
    filepath = os.path.join(HTML_DIR, filename)
    with open(filepath, 'r', encoding='utf-8') as f:
        return f.read()

@app.get("/", response_class=HTMLResponse)
async def serve_landing():
    return get_html_content("landing.html")

@app.get("/index.html", response_class=HTMLResponse)
async def serve_index():
    return get_html_content("index.html")

@app.get("/privacy.html", response_class=HTMLResponse)
async def serve_privacy():
    return get_html_content("privacy.html")

@app.get("/dispatch.html", response_class=HTMLResponse)
async def serve_dispatch():
    return get_html_content("dispatch.html")

@app.get("/cookies.html", response_class=HTMLResponse)
async def serve_cookies():
    return get_html_content("cookies.html")

@app.get("/terms.html", response_class=HTMLResponse)
async def serve_terms():
    return get_html_content("terms.html")

@app.get("/impactStory.html", response_class=HTMLResponse)
async def serve_impact_story():
    return get_html_content("impactStory.html")

@app.get("/admin/impact")
async def admin_impact_link(request: Request):
    """Same URL shape as DoGoods (/admin/impact?dateFilter=current-week).

    The app is a single page at /index.html; ?tab=impact makes it open the
    admin panel on Impact Data Entry once admin access is confirmed.
    """
    params = {"tab": "impact"}
    for key, allowed in (("dateFilter", {"current-week", "current-month", "all"}),
                         ("view", {"organizations", "communities"})):
        value = request.query_params.get(key)
        if value in allowed:
            params[key] = value
    return RedirectResponse(url=f"/index.html?{urlencode(params)}", status_code=302)

@app.get("/nutrition.html")
async def serve_nutrition():
    return RedirectResponse(url="/landing.html", status_code=302)

# Frontend assets moved from the repo root into frontend/assets/. These
# redirects are load-bearing, not just politeness: distribution_centers.logo_url
# rows hold literal "/logos/..." strings, and admin page edits persist image
# src values, so live data still points at the old URLs.
@app.get("/logos/{asset_path:path}", include_in_schema=False)
async def redirect_legacy_logo(asset_path: str):
    return RedirectResponse(url=f"/assets/logos/{asset_path}", status_code=301)

@app.get("/style.css", include_in_schema=False)
async def redirect_legacy_stylesheet():
    return RedirectResponse(url="/assets/css/style.css", status_code=301)

@app.get("/health")
async def health_check():
    return {"status": "healthy", "timestamp": datetime.now()}

# -----------------------------
# Admin-editable page content
# -----------------------------

ALLOWED_PAGE_IDS = frozenset({
    "impactStory",
    "landing",
    "partners",
    "providers",
    "privacy",
    "terms",
    "cookies",
    "nutrition",
    "donate",
})
# page_contents.content is a TEXT column: 65,535 bytes in MySQL, and the whole
# request also has to fit MAX_API_BODY_BYTES. The old 500_000 was unreachable
# through either, so a payload "within the limit" could still fail at the
# column. Lifting this past ~64KB needs LONGTEXT and a dedicated route — see
# "Impact Story catalog storage" in docs/ENGINEERING_ROADMAP.md.
MAX_PAGE_CONTENT_BYTES = 60_000


def _sanitize_page_field_value(value: Any) -> str:
    """Coerce to string and strip executable markup from admin HTML fields."""
    if value is None:
        return ""
    text = str(value)
    # Remove script/iframe/object/embed tags and javascript: URLs in attributes
    text = re.sub(r"(?is)<\s*(script|iframe|object|embed|link|meta)[^>]*>.*?<\s*/\s*\1\s*>", "", text)
    text = re.sub(r"(?is)<\s*(script|iframe|object|embed|link|meta)[^>]*/?\s*>", "", text)
    text = re.sub(r"(?i)\s+on[a-z]+\s*=\s*([\"']).*?\1", "", text)
    text = re.sub(r"(?i)\s+on[a-z]+\s*=\s*[^\s>]+", "", text)
    text = re.sub(r"(?i)javascript\s*:", "", text)
    return text


def _normalize_page_content_payload(raw: Any) -> Dict[str, str]:
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400, detail="content must be an object")
    cleaned: Dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.strip():
            continue
        if len(key) > 120:
            raise HTTPException(status_code=400, detail=f"field key too long: {key[:40]}...")
        cleaned[key.strip()] = _sanitize_page_field_value(value)
    encoded = json.dumps(cleaned, ensure_ascii=False)
    if len(encoded.encode("utf-8")) > MAX_PAGE_CONTENT_BYTES:
        raise HTTPException(status_code=400, detail="content payload too large")
    return cleaned


@app.get("/api/pages/{page_id}/content")
async def get_page_content(page_id: str, db: Session = Depends(get_db)):
    """Public read of saved editable fields for a marketing/content page."""
    if page_id not in ALLOWED_PAGE_IDS:
        raise HTTPException(status_code=404, detail="Unknown page")
    row = db.query(PageContent).filter(PageContent.page_id == page_id).first()
    if not row or not row.content:
        return {"page_id": page_id, "content": {}, "updated_at": None}
    try:
        content = json.loads(row.content)
        if not isinstance(content, dict):
            content = {}
    except Exception:
        content = {}
    return {
        "page_id": page_id,
        "content": content,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@app.put("/api/pages/{page_id}/content")
async def put_page_content(
    page_id: str,
    request: Request,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """Admin-only upsert of editable page fields. Merges into existing content."""
    if page_id not in ALLOWED_PAGE_IDS:
        raise HTTPException(status_code=404, detail="Unknown page")
    body = await request.json()
    incoming = _normalize_page_content_payload(body.get("content", body))

    row = db.query(PageContent).filter(PageContent.page_id == page_id).first()
    existing: Dict[str, str] = {}
    if row and row.content:
        try:
            parsed = json.loads(row.content)
            if isinstance(parsed, dict):
                existing = {str(k): _sanitize_page_field_value(v) for k, v in parsed.items()}
        except Exception:
            existing = {}

    # Merge: empty string deletes a key so admins can clear overrides
    merged = dict(existing)
    for key, value in incoming.items():
        if value == "":
            merged.pop(key, None)
        else:
            merged[key] = value

    payload = json.dumps(merged, ensure_ascii=False)
    if len(payload.encode("utf-8")) > MAX_PAGE_CONTENT_BYTES:
        raise HTTPException(status_code=400, detail="content payload too large")

    if row is None:
        row = PageContent(page_id=page_id, content=payload, updated_by=admin_user.id)
        db.add(row)
    else:
        row.content = payload
        row.updated_by = admin_user.id
        row.updated_at = datetime.utcnow()

    db.commit()
    db.refresh(row)
    return {
        "page_id": page_id,
        "content": merged,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "updated_by": admin_user.id,
    }


# Photos uploaded from the landing page's slideshow editor. The editor shrinks
# each photo to at most 1920px before sending it, which keeps it under nginx's
# default 1 MB body limit (only /api/ai/ is raised there) and keeps the hero
# quick to load. Stored on the uploads volume, so they survive deploys.
SLIDESHOW_UPLOAD_DIR = os.path.join(PROJECT_ROOT, "uploads", "slideshow")
SLIDESHOW_MAX_IMAGE_BYTES = 1000 * 1024
_SLIDESHOW_IMAGE_EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


def _sniff_slideshow_image_type(data: bytes) -> Optional[str]:
    """Image type from the file's own bytes; the declared type is not trusted."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


@app.post("/api/pages/landing/slideshow-photo")
async def upload_slideshow_photo(
    image: UploadFile = File(...),
    admin_user: User = Depends(verify_admin),
):
    """Admin-only: store one slideshow photo and return its URL.

    The photo only appears in the slideshow once the editor saves the list
    through PUT /api/pages/landing/content.
    """
    data = await image.read(SLIDESHOW_MAX_IMAGE_BYTES + 1)
    if not data:
        raise HTTPException(status_code=400, detail="The photo file is empty.")
    if len(data) > SLIDESHOW_MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="The photo is too large (1 MB maximum).")
    kind = _sniff_slideshow_image_type(data)
    if kind is None:
        raise HTTPException(status_code=400, detail="Only JPG, PNG or WebP photos can be uploaded.")

    # Named by content: re-uploading the same photo reuses the file, and a
    # changed photo gets a new URL (nginx serves /uploads/ as immutable).
    filename = hashlib.sha256(data).hexdigest()[:32] + _SLIDESHOW_IMAGE_EXTENSIONS[kind]
    path = os.path.join(SLIDESHOW_UPLOAD_DIR, filename)
    if not os.path.exists(path):
        os.makedirs(SLIDESHOW_UPLOAD_DIR, exist_ok=True)
        tmp_path = f"{path}.{secrets.token_hex(8)}.tmp"
        try:
            with open(tmp_path, "wb") as fh:
                fh.write(data)
            os.replace(tmp_path, path)
        except OSError as exc:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise HTTPException(status_code=500, detail="Could not save the photo.") from exc

    return {"url": f"/uploads/slideshow/{filename}", "size": len(data), "content_type": kind}


# -----------------------------
# User profile helper endpoints
# -----------------------------

@app.get("/api/user/me")
async def get_me(credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    try:
        user = _require_user_from_credentials(credentials, db)
        community_name = await _community_name_for_id(user.community_id)
        return {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "role": user.role.value if user.role else None,
            "is_admin": _user_is_admin(user),
            "community_id": user.community_id,
            "community_name": community_name,
            "approval_number": user.approval_number,
            "communities": _user_memberships(db, user),
            "phone": user.phone,
            "address": user.address,
            "coords_lat": user.coords_lat,
            "coords_lng": user.coords_lng,
            "created_at": user.created_at.isoformat() if user.created_at else None,
            "dietary_restrictions": user.dietary_restrictions,
            "allergies": user.allergies,
            "household_size": user.household_size,
            "preferred_categories": user.preferred_categories,
            "special_needs": user.special_needs
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/user/profile")
@app.get("/user/profile")
async def get_user_profile(credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Backward-compatible profile read endpoint used by frontend and some deployments.

    Includes both /api/user/profile and /user/profile to tolerate proxies that strip /api.
    """
    try:
        user = _require_user_from_credentials(credentials, db)
        community_name = await _community_name_for_id(user.community_id)
        return {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "role": user.role.value if user.role else None,
            "is_admin": _user_is_admin(user),
            "community_id": user.community_id,
            "community_name": community_name,
            "approval_number": user.approval_number,
            "communities": _user_memberships(db, user),
            "phone": user.phone,
            "address": user.address,
            "coords_lat": user.coords_lat,
            "coords_lng": user.coords_lng,
            "created_at": user.created_at.isoformat() if user.created_at else None,
            "dietary_restrictions": user.dietary_restrictions,
            "allergies": user.allergies,
            "household_size": user.household_size,
            "preferred_categories": user.preferred_categories,
            "special_needs": user.special_needs,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.put("/api/user/phone")
async def update_phone(request: Request, credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        body = await request.json()
        phone = (body or {}).get("phone") if isinstance(body, dict) else None
        if not phone or not isinstance(phone, str) or len(phone.strip()) < 7:
            raise HTTPException(status_code=422, detail="Please provide a valid phone number")
        phone = phone.strip()
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        user.phone = phone
        db.add(user)
        db.commit()
        return {"success": True, "phone": phone}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.put("/api/user/profile")
async def update_profile(request: Request, credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    try:
        user = _require_user_from_credentials(credentials, db)

        body = await request.json()

        if 'name' in body:
            user.name = body['name']
        if 'email' in body:
            new_email = _normalize_email(body['email'])
            if not new_email:
                raise HTTPException(status_code=400, detail="Email is required")
            other = _find_user_by_email(db, new_email)
            if other and other.id != user.id:
                raise HTTPException(status_code=400, detail="Email already registered")
            user.email = new_email
        if 'phone' in body:
            user.phone = body['phone']
        if 'address' in body:
            user.address = body['address']
        
        # Dietary needs and preferences
        if 'dietary_restrictions' in body:
            user.dietary_restrictions = body['dietary_restrictions']
        if 'allergies' in body:
            user.allergies = body['allergies']
        if 'household_size' in body:
            user.household_size = body['household_size']
        if 'preferred_categories' in body:
            user.preferred_categories = body['preferred_categories']
        if 'special_needs' in body:
            user.special_needs = body['special_needs']
        
        # Allow role switching between donor, recipient, driver, volunteer.
        # Restore to admin only when the DB already has durable privilege.
        # Never clear users.is_admin on switch away — stamp it when a
        # privileged user changes role so legacy admins (is_admin=None)
        # keep restore rights after leaving role=admin.
        if 'role' in body:
            privileged = _user_is_admin(user)
            resolved = _resolve_profile_role_update(
                body['role'],
                jwt_is_admin=privileged,
            )
            if resolved:
                if privileged:
                    user.is_admin = True
                user.role = UserRole(resolved)
        
        db.commit()
        db.refresh(user)

        token = _issue_user_token(user)
        return {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "phone": user.phone,
            "address": user.address,
            "role": user.role.value if user.role else None,
            "is_admin": _user_is_admin(user),
            "community_id": user.community_id,
            "approval_number": user.approval_number,
            "dietary_restrictions": user.dietary_restrictions,
            "allergies": user.allergies,
            "household_size": user.household_size,
            "preferred_categories": user.preferred_categories,
            "special_needs": user.special_needs,
            "token": token,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/user/change-password")
async def change_password(request: Request, credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        body = await request.json()
        current_password = body.get('current_password')
        new_password = body.get('new_password')
        
        if not current_password or not new_password:
            raise HTTPException(status_code=400, detail="Current and new passwords required")

        new_password = _require_password_strength(new_password)
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Verify current password
        if not pwd_context.verify(current_password, user.password_hash):
            raise HTTPException(status_code=400, detail="Current password is incorrect")
        
        # Update password
        user.password_hash = pwd_context.hash(new_password)
        db.commit()
        
        return {"success": True, "message": "Password changed successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/admin/make-admin")
async def make_user_admin(request: Request, db: Session = Depends(get_db)):
    """Make a user an admin by email - temporary endpoint for setup"""
    try:
        body = await request.json()
        email = (body.get('email') or '').strip().lower()
        secret = body.get('secret')
        _verify_admin_bootstrap_secret(secret)

        if not email:
            raise HTTPException(status_code=400, detail="Email required")
        
        user = _find_user_by_email(db, email)
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        user.role = UserRole.ADMIN
        user.is_admin = True
        db.commit()
        
        return {
            "success": True,
            "message": f"User {user.name} ({user.email}) is now an admin"
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/admin/delete-user")
async def admin_delete_user(request: Request, db: Session = Depends(get_db)):
    """Delete a user by email — local bootstrap only (requires ADMIN_SECRET)."""
    try:
        body = await request.json()
        email = (body.get('email') or '').strip().lower()
        secret = body.get('secret')
        _verify_admin_bootstrap_secret(secret)

        if not email:
            raise HTTPException(status_code=400, detail="Email required")

        user = _find_user_by_email(db, email)
        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        db.delete(user)
        db.commit()
        return {"success": True, "message": f"Deleted user {email}"}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))

# Mount AI router (FoodMaps AI assistant)
from backend.ai.routes import router as ai_router, start_background_jobs as ai_start_jobs, stop_background_jobs as ai_stop_jobs
app.include_router(ai_router)

def _add_missing_model_columns(*models):
    """Add columns a model declares but its existing table is missing.

    `create_all()` creates absent tables but never alters ones that already
    exist, so a database predating a column needs it patched in. Column types
    are compiled for the connected dialect rather than hardcoded, since dev
    runs Postgres and production runs MySQL.

    Each statement gets its own transaction. Postgres aborts an entire
    transaction after any failed statement, so sharing one connection means a
    single rejected ALTER silently discards every migration behind it.
    """
    inspector = sa_inspect(engine)
    for model in models:
        table = model.__table__
        if not inspector.has_table(table.name):
            continue  # create_all() just built it, columns included
        present = {col["name"] for col in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in present:
                continue
            if not column.nullable:
                # Adding NOT NULL to a populated table needs a default or a
                # backfill; that is a decision, not something to guess at.
                print(
                    f"[warn] Schema drift: {table.name}.{column.name} is missing and "
                    "NOT NULL - add it manually with a backfill"
                )
                continue
            col_type = column.type.compile(dialect=engine.dialect)
            try:
                with engine.begin() as conn:
                    conn.execute(text(
                        f"ALTER TABLE {table.name} ADD COLUMN {column.name} {col_type} NULL"
                    ))
                print(f"[ok] Schema: added {table.name}.{column.name}")
            except Exception as exc:
                print(f"[warn] Schema: could not add {table.name}.{column.name}: {exc}")


@app.on_event("startup")
async def startup_event():
    # Ensure tables exist
    Base.metadata.create_all(bind=engine)
    # Recover any listings stuck in 'pending_confirmation' from a previous
    # process. The confirmation code lives only in the in-memory
    # pending_confirmations dict, which is wiped on restart, so those
    # listings would otherwise be unclaimable AND unreleasable until the
    # donor manually deletes them. Reset them so other recipients can claim.
    try:
        recovery_db = SessionLocal()
        try:
            recovered = (
                recovery_db.query(FoodResource)
                .filter(FoodResource.status == "pending_confirmation")
                .update(
                    {
                        FoodResource.status: "available",
                        FoodResource.recipient_id: None,
                        FoodResource.claimed_at: None,
                    },
                    synchronize_session=False,
                )
            )
            recovery_db.commit()
            if recovered:
                print(f"\u23f0 Released {recovered} stale 'pending_confirmation' listings on startup")
        finally:
            recovery_db.close()
    except Exception as _recover_exc:
        print(f"Stale-claim recovery skipped: {_recover_exc}")
    # Start AI background reminder loop
    try:
        await ai_start_jobs()
    except Exception as _ai_exc:
        print(f"AI background jobs failed to start: {_ai_exc}")
    # Patch columns onto tables that predate them. create_all() above creates
    # any missing table for the connected dialect, so the raw MySQL CREATE
    # TABLE statements that used to live here were redundant - and on Postgres
    # they never did anything but raise a syntax error on AUTO_INCREMENT.
    from backend.ai.models import (
        AIConversation, AIReminder, AIFeedback, AIUserPreference, AIGoal, AIBroadcast,
    )
    _add_missing_model_columns(
        User, FoodResource, DistributionCenter, FavoriteLocation, ListingCategory,
        ApprovalCode, PlatformSetting, UserCommunity, ImpactEntry,
        AIConversation, AIReminder, AIFeedback, AIUserPreference, AIGoal, AIBroadcast,
    )
    _backfill_user_is_admin()
    _backfill_user_communities()

    # Local SQLite: ensure smoke accounts exist for role-switch testing.
    try:
        seed_db = SessionLocal()
        try:
            _ensure_local_sqlite_users(seed_db)
        finally:
            seed_db.close()
    except Exception as _seed_exc:
        print(f"Note: local user seed: {_seed_exc}")

    # Seed platform_settings defaults (listing approval gate)
    try:
        from backend.platform_settings import ensure_platform_settings_seeded
        ensure_platform_settings_seeded()
        print("[ok] platform_settings seeded")
    except Exception as _ps_exc:
        print(f"Note: platform_settings seed: {_ps_exc}")

    # Seed reference data
    try:
        with engine.connect() as conn:
            # Seed provider_types / logo_url for existing centers when empty
            try:
                import json as _json
                rows = conn.execute(text(
                    "SELECT id, name, description, provider_types, logo_url FROM distribution_centers"
                )).fetchall()
                for row in rows:
                    cid, cname, cdesc, ctypes, clogo = row[0], row[1] or "", row[2] or "", row[3], row[4]
                    updates = {}
                    if not ctypes:
                        text_blob = f"{cname} {cdesc}".lower()
                        inferred = []
                        if "community closet" in text_blob or "closet" in text_blob:
                            inferred.append("Community Closet")
                        if "warehouse" in text_blob:
                            inferred.extend(["Food pantry", "Food box distribution", "Grocery assistance"])
                        if "garden" in text_blob:
                            inferred.append("Produce distribution")
                        if "school" in text_blob and "Community Closet" not in inferred:
                            inferred.append("School food distribution")
                        if "meal" in text_blob and "hot" in text_blob:
                            inferred.append("Community meal / hot meals")
                        # de-dupe preserving order
                        seen = set()
                        inferred = [t for t in inferred if not (t in seen or seen.add(t))]
                        if inferred:
                            updates["provider_types"] = _json.dumps(inferred)
                    if not clogo:
                        updates["logo_url"] = "/assets/logos/AGLfoundationLOGO.png"
                    if updates:
                        sets = ", ".join(f"{k} = :{k}" for k in updates)
                        params = dict(updates)
                        params["id"] = cid
                        conn.execute(text(
                            f"UPDATE distribution_centers SET {sets} WHERE id = :id"
                        ), params)
                conn.commit()
                print("[ok] distribution_centers provider_types/logo_url seeded where missing")
            except Exception as seed_exc:
                print(f"Note: provider_types seed skipped: {seed_exc}")
                try:
                    conn.rollback()
                except Exception:
                    pass

            # Listing categories (main-page left sidebar filters)
            try:
                defaults = [
                    ("produce", "Produce", 1),
                    ("prepared", "Prepared", 2),
                    ("packaged", "Packaged", 3),
                    ("bakery", "Bakery", 4),
                    ("water", "Water", 5),
                    ("fruit", "Fruit", 6),
                    ("leftovers", "Leftovers", 7),
                ]
                for value, label, sort_order in defaults:
                    existing = conn.execute(
                        text("SELECT id FROM listing_categories WHERE value = :v"),
                        {"v": value},
                    ).fetchone()
                    if not existing:
                        conn.execute(
                            text(
                                "INSERT INTO listing_categories (value, label, is_active, sort_order) "
                                "VALUES (:value, :label, :is_active, :sort_order)"
                            ),
                            # Bind the boolean rather than a literal 1; Postgres
                            # will not coerce an integer into a boolean column.
                            {
                                "value": value,
                                "label": label,
                                "is_active": True,
                                "sort_order": sort_order,
                            },
                        )
                conn.commit()
                print("[ok] listing_categories seeded")
            except Exception as e:
                print(f"Note: listing_categories seed: {e}")
                try:
                    conn.rollback()
                except Exception:
                    pass

            conn.commit()
    except Exception as e:
        try:
            print(f"Startup migration warning: {e}")
        except Exception:
            pass

@app.get("/api/dbtest")
async def db_test():
    db = SessionLocal()
    try:
        # Try a simple query (works for any SQLAlchemy model, e.g., User)
        db.execute(text("SELECT 1"))
        return {"success": True, "message": "Database connection successful"}
    except Exception as e:
        return {"success": False, "error": str(e)}
    finally:
        # Always return the connection to the pool, even on failure,
        # so a flapping DB doesn't leak connections from health-check
        # traffic and exhaust the pool.
        db.close()


@app.get("/api/system/status")
async def system_status(db: Session = Depends(get_db)):
    """Lightweight status for the frontend (database connectivity, account count)."""
    db_url = (os.getenv("DATABASE_URL") or "").lower()
    if db_url.startswith("sqlite"):
        raise HTTPException(
            status_code=503,
            detail="Server misconfigured: SQLite is not allowed. Use production RDS MySQL.",
        )
    try:
        user_count = db.query(User).count()
    except Exception:
        user_count = None
    return {
        "database": "cloud",
        "user_accounts": user_count,
    }


DEFAULT_LISTING_CATEGORIES = [
    {"value": "produce", "label": "Produce", "sort_order": 1},
    {"value": "prepared", "label": "Prepared", "sort_order": 2},
    {"value": "packaged", "label": "Packaged", "sort_order": 3},
    {"value": "bakery", "label": "Bakery", "sort_order": 4},
    {"value": "water", "label": "Water", "sort_order": 5},
    {"value": "fruit", "label": "Fruit", "sort_order": 6},
    {"value": "leftovers", "label": "Leftovers", "sort_order": 7},
]


def _serialize_listing_category(row: ListingCategory) -> dict:
    return {
        "id": row.id,
        "value": row.value,
        "label": row.label,
        "is_active": bool(row.is_active),
        "sort_order": int(row.sort_order or 0),
    }


def _ensure_listing_categories(db: Session) -> None:
    """Seed defaults when the table is empty (e.g. fresh DB before startup seed ran)."""
    try:
        count = db.query(ListingCategory).count()
    except Exception:
        return
    if count > 0:
        return
    for i, item in enumerate(DEFAULT_LISTING_CATEGORIES):
        db.add(ListingCategory(
            value=item["value"],
            label=item["label"],
            is_active=True,
            sort_order=item.get("sort_order", i + 1),
        ))
    try:
        db.commit()
    except Exception:
        db.rollback()


@app.get("/api/categories")
async def get_listing_categories(db: Session = Depends(get_db)):
    """Public: active listing categories for the main-page left sidebar filters."""
    try:
        _ensure_listing_categories(db)
        rows = (
            db.query(ListingCategory)
            .filter(ListingCategory.is_active == True)  # noqa: E712
            .order_by(ListingCategory.sort_order.asc(), ListingCategory.label.asc())
            .all()
        )
        return [_serialize_listing_category(r) for r in rows]
    except Exception as e:
        # Fallback so the UI still works if the table is mid-migration
        print(f"/api/categories error: {e}")
        return [
            {"id": i + 1, "value": c["value"], "label": c["label"], "is_active": True, "sort_order": c["sort_order"]}
            for i, c in enumerate(DEFAULT_LISTING_CATEGORIES[:3])
        ]


@app.get("/api/admin/categories")
async def admin_get_listing_categories(admin_user: User = Depends(verify_admin), db: Session = Depends(get_db)):
    """Admin: all listing categories including inactive."""
    try:
        _ensure_listing_categories(db)
        rows = (
            db.query(ListingCategory)
            .order_by(ListingCategory.sort_order.asc(), ListingCategory.label.asc())
            .all()
        )
        return {"success": True, "categories": [_serialize_listing_category(r) for r in rows]}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/api/admin/categories/{category_id}")
async def admin_update_listing_category(
    category_id: int,
    request: Request,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """Admin: update label, active flag, or sort order for a listing category."""
    try:
        row = db.query(ListingCategory).filter(ListingCategory.id == category_id).first()
        if not row:
            raise HTTPException(status_code=404, detail="Category not found")
        body = await request.json()
        if "label" in body:
            label = str(body.get("label") or "").strip()
            if not label:
                raise HTTPException(status_code=400, detail="Label is required")
            if len(label) > 100:
                raise HTTPException(status_code=400, detail="Label is too long")
            row.label = label
        if "is_active" in body:
            row.is_active = bool(body.get("is_active"))
        if "sort_order" in body:
            try:
                row.sort_order = int(body.get("sort_order"))
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="Invalid sort_order")
        row.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(row)
        return {"success": True, "category": _serialize_listing_category(row)}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/api/admin/categories")
async def admin_bulk_update_listing_categories(
    request: Request,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """Admin: bulk-save label / active / sort_order for sidebar categories."""
    try:
        body = await request.json()
        items = body.get("categories") if isinstance(body, dict) else None
        if not isinstance(items, list):
            raise HTTPException(status_code=400, detail="Expected { categories: [...] }")

        updated = []
        for item in items:
            if not isinstance(item, dict) or item.get("id") is None:
                continue
            row = db.query(ListingCategory).filter(ListingCategory.id == int(item["id"])).first()
            if not row:
                continue
            if "label" in item:
                label = str(item.get("label") or "").strip()
                if label:
                    row.label = label[:100]
            if "is_active" in item:
                row.is_active = bool(item.get("is_active"))
            if "sort_order" in item:
                try:
                    row.sort_order = int(item.get("sort_order"))
                except (TypeError, ValueError):
                    pass
            row.updated_at = datetime.utcnow()
            updated.append(row)

        db.commit()
        for row in updated:
            db.refresh(row)

        rows = (
            db.query(ListingCategory)
            .order_by(ListingCategory.sort_order.asc(), ListingCategory.label.asc())
            .all()
        )
        return {"success": True, "categories": [_serialize_listing_category(r) for r in rows]}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/listings/get")
def get_listings(
    limit: int = 100,
    map_key: str = Query("public", alias="map"),
    db: Session = Depends(get_db),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(optional_security)
):
    """
    Returns ALL food resources for authenticated users to filter on frontend.
    - Recipients see: all available + their claimed listings
    - Donors see: all their listings (available, claimed, expired)
    - Unauthenticated: only available listings

    `map` picks the map: "public" (default) excludes private listings, except
    the viewer's own; a community id returns only that community's private
    listings and requires access to its private map; "all" (admins only)
    returns public and private listings together for moderation.
    """
    payload = None
    if credentials is not None:
        try:
            payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        except jwt.ExpiredSignatureError:
            print("JWT token expired")
            raise HTTPException(status_code=401, detail="Invalid token")
        except jwt.InvalidTokenError as e:
            print(f"JWT token invalid: {e}")
            raise HTTPException(status_code=401, detail="Invalid token")
        except Exception as e:
            print(f"JWT decode error: {e}")
            raise HTTPException(status_code=401, detail="Invalid token")

    private_map_id: Optional[int] = None
    all_maps = False
    if map_key == "all":
        viewer = _optional_viewer(credentials, db)
        if not (viewer and _user_is_admin(viewer)):
            raise HTTPException(status_code=403, detail="You don't have access to this map")
        all_maps = True
    elif map_key and map_key != "public":
        try:
            private_map_id = int(map_key)
        except ValueError:
            raise HTTPException(status_code=400, detail="Unknown map")
        viewer = _optional_viewer(credentials, db)
        if private_map_id not in {c.id for c in _private_maps_for_user(db, viewer)}:
            raise HTTPException(status_code=403, detail="You don't have access to this map")
    try:
        user_id = None
        user_role = None
        
        # Use decoded JWT payload if provided
        if payload is not None:
            user_id = str(payload.get("sub")) if payload else None
            user_role = str(payload.get("role") or "").lower() if payload else None

        # Return ALL listings - let frontend filter
        # This allows proper filtering for donors to see expired/claimed items
        query = db.query(FoodResource)
        if all_maps:
            pass
        elif private_map_id is not None:
            query = query.filter(
                FoodResource.is_private == True,  # noqa: E712
                FoodResource.community_id == private_map_id,
            )
        elif user_id is not None:
            query = query.filter(or_(public_listing_clause(), FoodResource.donor_id == int(user_id)))
        else:
            query = query.filter(public_listing_clause())
        listings = query.order_by(FoodResource.created_at.desc()).limit(limit).all()

        def _to_timestamp(value):
            if not value:
                return None
            try:
                raw = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
                # Naive values are UTC wall time from MySQL, not the server's local zone.
                if raw.tzinfo is None:
                    raw = raw.replace(tzinfo=timezone.utc)
                return raw.timestamp()
            except Exception:
                return None

        def _effective_status(serialized_listing):
            raw_status = str(serialized_listing.get('status') or '').lower()
            if raw_status and raw_status != 'available':
                return raw_status

            deadlines = [
                _to_timestamp(serialized_listing.get('pickup_window_end')),
                _to_timestamp(serialized_listing.get('expiration_date')),
            ]
            deadlines = [d for d in deadlines if d is not None]

            # _to_timestamp normalizes 'Z' / explicit offsets to UTC, so
            # we must compare against a UTC `now` too. The previous
            # `datetime.now().timestamp()` returned a local-time POSIX
            # value: on any host where TZ != UTC the comparison was
            # skewed by the offset, marking listings expired hours
            # early (or late). `datetime.now(timezone.utc).timestamp()`
            # is unambiguous regardless of the server's local TZ.
            if deadlines and min(deadlines) <= datetime.now(timezone.utc).timestamp():
                return 'expired'

            return raw_status or 'available'

        # Serialize listings and apply role-aware visibility rules.
        # pending/declined stay off Find Food except for the donor (own) or admin.
        result = []
        viewer_is_admin = False
        if user_id is not None:
            try:
                viewer = db.query(User).filter(User.id == int(user_id)).first()
                viewer_is_admin = bool(viewer and _user_is_admin(viewer))
            except Exception:
                viewer_is_admin = False

        for listing in listings:
            try:
                # Admins get the donor's details (the admin panel shows "Posted by").
                serialized = serialize_listing(listing, include_donor=True, include_donor_contact=viewer_is_admin)

                effective_status = _effective_status(serialized)
                serialized['status'] = effective_status

                is_mine_as_donor = (
                    user_id is not None
                    and serialized.get('donor_id') is not None
                    and str(serialized.get('donor_id')) == str(user_id)
                )

                if not viewer_is_admin and effective_status in ('pending', 'declined') and not is_mine_as_donor:
                    continue

                if viewer_is_admin:
                    result.append(serialized)
                    continue

                if not user_id:
                    if effective_status != 'available':
                        continue
                    result.append(serialized)
                    continue

                if user_role == 'recipient':
                    recipient_id = serialized.get('recipient_id')
                    is_claimed = effective_status in ('claimed', 'pending_confirmation')
                    is_mine = (
                        user_id is not None
                        and recipient_id is not None
                        and str(recipient_id) == str(user_id)
                    )
                    if not (effective_status == 'available' or (is_claimed and is_mine)):
                        continue

                result.append(serialized)
            except Exception as e:
                print(f"Error serializing listing {listing.id}: {e}")
                continue

        return result
    except Exception as e:
        # Inline logging for easier diagnostics in environments without log collection
        try:
            print(f"/api/listings/get error: {e}")
        except Exception:
            pass
        raise HTTPException(status_code=500, detail="Failed to fetch listings")

@app.delete("/api/listings/get/{listing_id}")
async def delete_listing(listing_id: int, db: Session = Depends(get_db), credentials: HTTPAuthorizationCredentials = Depends(security)):
    """Delete a listing. Donor who created it or admin can delete."""
    try:
        item = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
        if not item:
            raise HTTPException(status_code=404, detail="Listing not found")

        # Authorization: donor who created it or admin can delete
        try:
            payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            user_id = str(payload.get("sub")) if payload else None
            if not user_id:
                raise HTTPException(status_code=401, detail="Your session is missing or expired. Please sign in to continue.")
            
            # Check if user is the owner or an admin
            user = db.query(User).filter(User.id == user_id).first()
            if not user:
                raise HTTPException(status_code=401, detail="User not found")
            
            is_owner = str(item.donor_id) == user_id
            is_admin = _user_is_admin(user)
            
            if not (is_owner or is_admin):
                raise HTTPException(status_code=403, detail="Not authorized to delete this listing")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=401, detail="Your session is missing or expired. Please sign in to continue.")

        # Clear dependent rows that reference this listing to avoid MySQL
        # FK integrity errors. Use raw SQL so this is independent of which
        # ORM models happen to be imported. Nullable FKs are nulled out;
        # non-nullable FKs (pickup_reminders.listing_id) require deleting.
        from sqlalchemy import text as _sql_text
        try:
            db.execute(_sql_text("UPDATE consumption_logs SET food_resource_id = NULL WHERE food_resource_id = :lid"), {"lid": listing_id})
        except Exception as dep_err:
            print(f"delete_listing: failed to null consumption_logs for {listing_id}: {dep_err}")
        try:
            db.execute(_sql_text("UPDATE safety_reports SET listing_id = NULL WHERE listing_id = :lid"), {"lid": listing_id})
        except Exception as dep_err:
            print(f"delete_listing: failed to null safety_reports for {listing_id}: {dep_err}")
        try:
            db.execute(_sql_text("UPDATE ai_broadcasts SET food_resource_id = NULL WHERE food_resource_id = :lid"), {"lid": listing_id})
        except Exception as dep_err:
            print(f"delete_listing: failed to null ai_broadcasts for {listing_id}: {dep_err}")
        try:
            db.execute(_sql_text("DELETE FROM pickup_reminders WHERE listing_id = :lid"), {"lid": listing_id})
        except Exception as dep_err:
            print(f"delete_listing: failed to delete pickup_reminders for {listing_id}: {dep_err}")

        db.delete(item)
        db.commit()

        return {"success": True, "message": "Listing deleted successfully"}
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        print(f"DELETE /api/listings/get/{listing_id} error: {e}")
        traceback.print_exc()
        try:
            db.rollback()
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/listings/recommended")
async def get_recommended_listings(
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Get personalized food recommendations based on user's dietary needs and preferences.
    Filters out allergens and prioritizes preferred categories.
    """
    try:
        # Decode JWT to get user
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Parse dietary preferences
        import json
        
        dietary_restrictions = []
        allergies = []
        preferred_categories = []
        
        try:
            if user.dietary_restrictions:
                dietary_restrictions = json.loads(user.dietary_restrictions) if isinstance(user.dietary_restrictions, str) else user.dietary_restrictions
        except:
            pass
            
        try:
            if user.allergies:
                allergies = json.loads(user.allergies) if isinstance(user.allergies, str) else user.allergies
        except:
            pass
            
        try:
            if user.preferred_categories:
                preferred_categories = json.loads(user.preferred_categories) if isinstance(user.preferred_categories, str) else user.preferred_categories
        except:
            pass
        
        # Get all available listings
        listings = [
            row for row in db.query(FoodResource).filter(
                FoodResource.status == "available",
                public_listing_clause(),
            ).all()
            if not _listing_deadline_passed(row)
        ]
        
        # Score each listing based on dietary compatibility
        scored_listings = []
        for listing in listings:
            score = 0
            skip = False
            
            # Load mock data to check dietary_info and allergens
            # In real app, this would be stored in database
            # For now, we'll use basic category matching
            
            # Preferred category bonus (high priority)
            if listing.category and listing.category.value in preferred_categories:
                score += 50
            
            # Dietary restrictions matching
            # Check listing description/title for keywords
            listing_text = (listing.title or '').lower() + ' ' + (listing.description or '').lower()
            
            for restriction in dietary_restrictions:
                restriction_lower = restriction.lower()
                if restriction_lower == 'vegetarian':
                    # Avoid meat keywords
                    if any(word in listing_text for word in ['meat', 'chicken', 'beef', 'pork', 'fish', 'salmon']):
                        score -= 30
                    if any(word in listing_text for word in ['vegetarian', 'vegan', 'veggie', 'produce', 'fruit']):
                        score += 20
                elif restriction_lower == 'vegan':
                    if any(word in listing_text for word in ['vegan', 'plant-based']):
                        score += 30
                    if any(word in listing_text for word in ['dairy', 'cheese', 'milk', 'egg', 'meat', 'chicken', 'fish']):
                        score -= 40
                elif restriction_lower == 'gluten-free':
                    if 'gluten' in listing_text or 'bread' in listing_text or 'pasta' in listing_text:
                        score -= 20
                    if 'gluten-free' in listing_text:
                        score += 25
                elif restriction_lower == 'halal':
                    if 'halal' in listing_text:
                        score += 30
                    if 'pork' in listing_text:
                        skip = True
                elif restriction_lower == 'kosher':
                    if 'kosher' in listing_text:
                        score += 30
                    if 'pork' in listing_text or 'shellfish' in listing_text:
                        skip = True
            
            # Allergy filtering (critical - skip if allergen present)
            for allergy in allergies:
                allergy_lower = allergy.lower()
                # Check for common allergen keywords
                if allergy_lower in ['peanuts', 'tree nuts', 'nuts']:
                    if any(word in listing_text for word in ['peanut', 'almond', 'walnut', 'cashew', 'nut']):
                        skip = True
                        break
                elif allergy_lower in ['dairy', 'milk']:
                    if any(word in listing_text for word in ['dairy', 'milk', 'cheese', 'yogurt', 'cream']):
                        skip = True
                        break
                elif allergy_lower in ['eggs', 'egg']:
                    if 'egg' in listing_text:
                        skip = True
                        break
                elif allergy_lower == 'soy':
                    if 'soy' in listing_text or 'tofu' in listing_text:
                        skip = True
                        break
                elif allergy_lower in ['wheat/gluten', 'wheat', 'gluten']:
                    if any(word in listing_text for word in ['wheat', 'gluten', 'bread', 'pasta']):
                        skip = True
                        break
                elif allergy_lower in ['fish', 'shellfish', 'seafood']:
                    if any(word in listing_text for word in ['fish', 'salmon', 'tuna', 'shellfish', 'shrimp', 'crab', 'lobster']):
                        skip = True
                        break
            
            if not skip:
                # Household size matching (bonus for appropriate quantities)
                household_size = user.household_size or 1
                if listing.qty:
                    # Ideal portion: 1-3 servings per person
                    ideal_qty = household_size * 2
                    qty_diff = abs(listing.qty - ideal_qty)
                    if qty_diff < 5:
                        score += 10
                
                # Proximity bonus (if user has location)
                if user.coords_lat and user.coords_lng and listing.coords_lat and listing.coords_lng:
                    # Simple distance calculation (rough approximation)
                    import math
                    lat_diff = user.coords_lat - listing.coords_lat
                    lng_diff = user.coords_lng - listing.coords_lng
                    distance = math.sqrt(lat_diff**2 + lng_diff**2) * 69  # Rough miles
                    
                    if distance < 2:
                        score += 30
                    elif distance < 5:
                        score += 20
                    elif distance < 10:
                        score += 10
                
                # Freshness/urgency bonus
                if listing.perishability and listing.perishability.value == 'high':
                    score += 5  # Slight bonus for fresh food
                
                scored_listings.append({
                    'listing': listing,
                    'score': score
                })
        
        # Sort by score (highest first)
        scored_listings.sort(key=lambda x: x['score'], reverse=True)
        
        # Return top recommendations
        top_listings = [item['listing'] for item in scored_listings[:20]]
        
        # Never return the rows themselves: the donor relationship would carry
        # the donor's whole account (email, phone, password hash) with it.
        return {
            'listings': [serialize_listing(listing) for listing in top_listings],
            'user_preferences': {
                'dietary_restrictions': dietary_restrictions,
                'allergies': allergies,
                'preferred_categories': preferred_categories,
                'household_size': user.household_size
            },
            'total_matches': len(scored_listings)
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error in recommended listings: {str(e)}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/api/listings/get/{listing_id}")
async def update_listing(listing_id: int, request: Request, db: Session = Depends(get_db), credentials: HTTPAuthorizationCredentials = Depends(security)):
    """Update a listing's editable fields. Attempts server-side geocoding if address is provided and coords missing."""
    try:
        item = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
        if not item:
            raise HTTPException(status_code=404, detail="Listing not found")

        # Authorization: donor who created the listing, or an admin
        try:
            payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            user_id = str(payload.get("sub")) if payload else None
            if not user_id:
                raise HTTPException(status_code=401, detail="Your session is missing or expired. Please sign in to continue.")

            user = db.query(User).filter(User.id == user_id).first()
            if not user:
                raise HTTPException(status_code=401, detail="User not found")

            is_owner = str(item.donor_id) == user_id
            is_admin = _user_is_admin(user)

            if not (is_owner or is_admin):
                raise HTTPException(status_code=403, detail="Not authorized to edit this listing")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=401, detail="Your session is missing or expired. Please sign in to continue.")

        body = {}
        try:
            body = await request.json()
        except Exception:
            body = {}

        # Track whether address changed
        address_changed = False
        title = body.get('title') if 'title' in body else None
        desc = body.get('desc') if 'desc' in body else None
        category_val = body.get('category') if 'category' in body else None
        qty = body.get('qty') if 'qty' in body else None
        unit = body.get('unit') if 'unit' in body else None
        perishability_val = body.get('perishability') if 'perishability' in body else None
        pickup_start_provided = 'pickup_start' in body
        pickup_end_provided = 'pickup_end' in body
        expiration_date_provided = 'expiration_date' in body
        recipient_id_provided = 'recipient_id' in body
        pickup_start = body.get('pickup_start') if pickup_start_provided else None
        pickup_end = body.get('pickup_end') if pickup_end_provided else None
        expiration_date = body.get('expiration_date') if expiration_date_provided else None
        status = body.get('status') if 'status' in body else None
        recipient_id = body.get('recipient_id') if recipient_id_provided else None
        address = body.get('address') if 'address' in body else None

        if title is not None:
            item.title = title
        if desc is not None:
            item.description = desc
        if category_val is not None:
            try:
                key = str(category_val).strip().lower()
                item.category = FoodCategory(key)
            except Exception:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid category. Allowed: {[c.value for c in FoodCategory]}"
                )
        if qty is not None:
            try:
                item.qty = float(qty)
            except Exception:
                pass
        if unit is not None:
            item.unit = unit
        if perishability_val is not None:
            try:
                pkey = str(perishability_val).strip().lower()
                item.perishability = PerishabilityLevel(pkey)
            except Exception:
                pass
        if pickup_start_provided:
            item.pickup_window_start = _parse_client_datetime(pickup_start, "pickup start")
        if pickup_end_provided:
            item.pickup_window_end = _parse_client_datetime(pickup_end, "pickup end")
        if expiration_date_provided:
            item.expiration_date = _parse_client_datetime(expiration_date, "expiration date")
        if status is not None:
            # Validate against the canonical state list. Without this the
            # donor could set status to any string (including arbitrary
            # junk like "lolwut" or jumping to "completed" without going
            # through the SMS confirmation flow). The set mirrors the
            # values the rest of the app filters on.
            allowed_statuses = {
                "available", "claimed", "pending_confirmation", "completed",
                "expired", "cancelled", "pending", "declined",
            }
            new_status = str(status).lower()
            if new_status not in allowed_statuses:
                raise HTTPException(status_code=400, detail=f"Invalid status. Allowed: {sorted(allowed_statuses)}")
            prev_status = str(item.status or "").lower()
            # Non-admins cannot self-approve moderated listings onto Find Food.
            if not is_admin and new_status == "available" and prev_status in ("pending", "declined"):
                raise HTTPException(
                    status_code=403,
                    detail="Only an admin can approve this listing for Find Food",
                )
            item.status = new_status
        # NOTE: recipient_id is intentionally NOT writable here. It is
        # only set by the claim / confirm endpoints. Allowing it on PUT
        # would let a donor pin any user_id as the recipient of their
        # own listing without that user's consent (spam / IDOR).
        if recipient_id_provided:
            try:
                print(
                    f"update_listing: ignoring client-supplied recipient_id={recipient_id!r} "
                    f"on listing={item.id} (read-only here)"
                )
            except Exception:
                pass
        if address is not None and address != item.address:
            item.address = address
            address_changed = True

        # Optional images update: accept a list of URL strings or a JSON
        # string. Apply the same validation as create.
        if 'images' in body:
            raw_imgs = body.get('images')
            try:
                if isinstance(raw_imgs, str):
                    raw_imgs = json.loads(raw_imgs)
            except Exception:
                raw_imgs = None
            if isinstance(raw_imgs, list):
                cleaned = []
                for u in raw_imgs:
                    if not isinstance(u, str):
                        continue
                    s = u.strip()
                    if not s or len(s) > 1024:
                        continue
                    if not (s.startswith("/uploads/") or s.startswith("http://") or s.startswith("https://")):
                        continue
                    cleaned.append(s)
                    if len(cleaned) >= 8:
                        break
                item.images = json.dumps(cleaned) if cleaned else None
            elif raw_imgs is None or raw_imgs == [] or raw_imgs == "":
                item.images = None

        # If coords missing or address changed, attempt geocoding
        try:
            if (item.coords_lat is None or item.coords_lng is None or address_changed) and item.address:
                MAPBOX_TOKEN = os.getenv("MAPBOX_TOKEN")
                if MAPBOX_TOKEN:
                    from urllib.parse import quote as urlquote
                    import httpx
                    geocode_url = "https://api.mapbox.com/geocoding/v5/mapbox.places/{}.json".format(urlquote(item.address))
                    params = {"access_token": MAPBOX_TOKEN, "limit": 1, "type": "address"}
                    with httpx.Client(timeout=10.0) as client:
                        resp = client.get(geocode_url, params=params)
                        if resp.status_code == 200:
                            data = resp.json()
                            features = data.get("features") or []
                            if len(features) > 0:
                                center = features[0].get("center")
                                if center and len(center) >= 2:
                                    item.coords_lng = float(center[0])
                                    item.coords_lat = float(center[1])
        except Exception as ge:
            try:
                print(f"Geocoding error for address {item.address}: {ge}")
            except Exception:
                pass

        item.updated_at = datetime.utcnow()
        db.add(item)
        db.commit()
        db.refresh(item)

        return {"success": True, "listing": serialize_listing(item)}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/user/create")
async def create_user(payload: UserRegisterRequest, request: Request, db: Session = Depends(get_db)):
    try:    
        enforce_signup_rate_limit(request)

        email = _normalize_email(payload.email)
        password = _require_password_strength(payload.password)
        referral_code = payload.referral_code
        approval_raw = _normalize_approval_code(payload.approval_code)
        try:
            role = UserRole(payload.role)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid role")

        if role not in SIGNUP_ALLOWED_ROLES:
            raise HTTPException(
                status_code=400,
                detail="Signup role must be donor or recipient",
            )

        if not approval_raw:
            raise HTTPException(status_code=400, detail="Approval code is required")
        if not _approval_code_format_ok(approval_raw):
            raise HTTPException(
                status_code=400,
                detail="Invalid approval code format. Use 3 letters followed by 6 digits (e.g. RBE123456).",
            )

        # Check for existing user (case-insensitive)
        existing_user = _find_user_by_email(db, email)
        if existing_user:
            raise HTTPException(status_code=400, detail="Email already registered")

        # Look up an unclaimed, non-revoked code (CAS claim after user insert)
        code_row = _find_open_approval_code(db, approval_raw)
        if not code_row:
            # Same message for missing/claimed/revoked to avoid leaking status
            raise HTTPException(status_code=400, detail="Invalid or already used approval code")
        
        # Validate referral code if provided
        referrer_id = None
        if referral_code:
            referrer = db.query(User).filter(User.referral_code == referral_code).first()
            if not referrer:
                raise HTTPException(status_code=400, detail="Invalid referral code")
            referrer_id = referrer.id
        
        # Generate unique referral code for new user
        new_referral_code = generate_referral_code()
        while db.query(User).filter(User.referral_code == new_referral_code).first():
            new_referral_code = generate_referral_code()
        
        # Create new user with community from approval code
        user = User(
            email=email, 
            name=payload.name,
            password_hash=pwd_context.hash(password), 
            role=role,
            is_admin=False,
            referral_code=new_referral_code,
            referred_by_code=referral_code if referrer_id else None,
            community_id=code_row.community_id,
            approval_number=code_row.code,
            created_at=datetime.utcnow()
        )
        
        db.add(user)
        db.flush()  # get user.id before claim
        db.add(UserCommunity(
            user_id=user.id,
            community_id=code_row.community_id,
            approval_code=code_row.code,
        ))

        # CAS claim: only succeed if still unclaimed
        if not _cas_claim_approval_code(db, code_row, user.id):
            db.rollback()
            raise HTTPException(status_code=400, detail="Invalid or already used approval code")

        db.commit()
        db.refresh(user)
        
        return {
            "success": True,
            "message": "Account created successfully",
            "referral_code": new_referral_code,
            "community_id": user.community_id,
            "approval_number": user.approval_number,
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/user/login")
async def login_user(payload: UserLoginRequest, request: Request, db: Session = Depends(get_db)):
    try:
        email = _normalize_email(payload.email)
        password = payload.password or ""

        print("Login attempt received")
        
        if not email or not password:
            print("Missing email or password")
            raise HTTPException(status_code=400, detail="Email and password are required")
        
        user = _find_user_by_email(db, email)
        if not user:
            enforce_login_rate_limit(request, email)
            print(f"User not found: {email} (db={_database_mode()})")
            detail = "No account found with this email. Use Create Account below."
            raise HTTPException(status_code=401, detail=detail)
        
        print(f"User found: {user.id}, verifying password...")
        if not user.password_hash or not pwd_context.verify(password, user.password_hash):
            enforce_login_rate_limit(request, email)
            print("Password verification failed")
            raise HTTPException(
                status_code=401,
                detail="Incorrect password. Try again or use Forgot password.",
            )
        
        print("Password verified successfully")
        token = _issue_user_token(user)
        print(f"Generated token for user {user.id} ({user.email}), expires in 24 hours")
        return {"success": True, "token": token}
    except HTTPException:
        raise
    except Exception as e:
        print(f"Login error: {e}")
        raise HTTPException(status_code=500, detail="Login failed")

# Store for password reset codes
password_reset_codes = {}

@app.post("/api/user/forgot-password")
async def forgot_password(payload: ForgotPasswordRequest, request: Request, db: Session = Depends(get_db)):
    """Send password reset code to user's email"""
    try:
        email = _normalize_email(payload.email)

        enforce_forgot_password_rate_limit(request, email)
        
        if not email:
            raise HTTPException(status_code=400, detail="Email is required")
        
        user = _find_user_by_email(db, email)
        if not user:
            # Don't reveal if email exists
            return {"success": True, "message": "If the email exists, a reset code has been sent"}
        
        # Generate 6-digit code
        reset_code = generate_reset_code(6)
        
        # Store code with expiration
        password_reset_codes[email] = {
            'code': reset_code,
            'expires_at': datetime.utcnow() + timedelta(minutes=15)
        }

        base_url = (os.getenv("PUBLIC_BASE_URL") or "").lower()
        is_local = "localhost" in base_url or "127.0.0.1" in base_url
        if is_local:
            print(f"[dev] Password reset code for {email}: {reset_code}")

        try:
            send_reset_email(email, reset_code, user.name or "there")
        except Exception as mail_err:
            print(f"Reset email failed for {email}: {mail_err}")
            if is_local:
                return {
                    "success": True,
                    "message": "Reset code generated (email delivery failed — check server logs in dev).",
                }
            raise HTTPException(status_code=503, detail="Unable to send reset email. Try again later.")
        
        return {"success": True, "message": "Reset code sent"}
    except HTTPException:
        raise
    except Exception as e:
        print(f"Forgot password error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/user/reset-password")
async def reset_password(payload: ResetPasswordRequest, request: Request, db: Session = Depends(get_db)):
    """Reset user password with verification code"""
    try:
        email = _normalize_email(payload.email)
        code = payload.code
        new_password = payload.new_password

        enforce_reset_password_rate_limit(request, email)
        
        if not email or not code or not new_password:
            raise HTTPException(status_code=400, detail="Missing required fields")

        new_password = _require_password_strength(new_password)
        
        # Check if code exists
        if email not in password_reset_codes:
            raise HTTPException(status_code=400, detail="Invalid or expired reset code")
        
        stored = password_reset_codes[email]
        
        # Verify code. Constant-time compare guards against a timing
        # side-channel that could in principle leak the code digit by
        # digit (very small leak for a numeric code, but cheap to close).
        if not hmac.compare_digest(str(stored['code']), str(code)):
            raise HTTPException(status_code=400, detail="Invalid reset code")
        
        # Check expiration
        if datetime.utcnow() > stored['expires_at']:
            del password_reset_codes[email]
            raise HTTPException(status_code=400, detail="Reset code expired")
        
        # Update password
        user = _find_user_by_email(db, email)
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        user.password_hash = pwd_context.hash(new_password)
        db.commit()
        
        # Clean up code
        del password_reset_codes[email]
        
        return {"success": True, "message": "Password reset successfully"}
    except HTTPException:
        raise
    except Exception as e:
        print(f"Reset password error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/user/referrals")
async def get_user_referrals(credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Get user's referral stats"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Generate referral code if user doesn't have one
        if not user.referral_code:
            new_code = generate_referral_code()
            while db.query(User).filter(User.referral_code == new_code).first():
                new_code = generate_referral_code()
            user.referral_code = new_code
            db.commit()
            db.refresh(user)
        
        # Count referrals using referred_by_code field
        referral_count = db.query(User).filter(User.referred_by_code == user.referral_code).count()
        
        return {
            "referral_code": user.referral_code,
            "referral_count": referral_count
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/referral/validate")
async def validate_referral_code(request: Request, db: Session = Depends(get_db)):
    """Validate a referral code in real-time"""
    try:
        body = await request.json()
        code = body.get('code', '').strip().upper()
        
        if not code:
            return {"valid": False, "referrer_name": None}
        
        if len(code) < 6:
            return {"valid": False, "referrer_name": None}
        
        user = db.query(User).filter(User.referral_code == code).first()
        if not user:
            return {"valid": False, "referrer_name": None}
        
        return {"valid": True, "referrer_name": user.name}
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error validating referral code: {e}")
        return {"valid": False, "referrer_name": None}

@app.get("/api/admin/referrals")
async def get_referral_analytics(admin_user: User = Depends(verify_admin), db: Session = Depends(get_db)):
    """Get referral analytics for admin (Admin only)"""
    try:
        # Get all users with their referral data
        users = db.query(User).all()
        
        referral_stats = []
        for user in users:
            # Count how many people this user referred
            referral_count = 0
            referred_users = []
            if user.referral_code:
                referral_count = db.query(User).filter(User.referred_by_code == user.referral_code).count()
            
            # Get the actual referred users for recent referrals display
            if user.referral_code:
                referred_users = db.query(User).filter(User.referred_by_code == user.referral_code).all()
            
            referral_stats.append({
                "id": user.id,
                "name": user.name,
                "email": user.email,
                "referral_code": user.referral_code,
                "referral_count": referral_count,
                "created_at": user.created_at.isoformat() if user.created_at else None,
                "referred_users": [{
                    "id": ru.id,
                    "name": ru.name,
                    "email": ru.email,
                    "created_at": ru.created_at.isoformat() if ru.created_at else None
                } for ru in referred_users]
            })
        
        return referral_stats
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/admin/users")
async def get_admin_users(
    role: Optional[str] = None,
    q: Optional[str] = None,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """List all users for admin (donors, recipients, and other roles)."""
    try:
        query = db.query(User)
        if role and str(role).strip().lower() not in ("", "all"):
            role_key = str(role).strip().lower()
            try:
                role_enum = UserRole(role_key)
                query = query.filter(User.role == role_enum)
            except ValueError:
                raise HTTPException(status_code=400, detail=f"Invalid role: {role}")

        users = query.order_by(User.created_at.desc()).all()
        needle = (q or "").strip().lower()
        results = []
        for user in users:
            role_val = user.role.value if hasattr(user.role, "value") else str(user.role or "")
            row = {
                "id": user.id,
                "name": user.name,
                "email": user.email,
                "role": role_val,
                "phone": user.phone,
                "address": user.address,
                "referral_code": user.referral_code,
                "referred_by_code": user.referred_by_code,
                "community_id": user.community_id,
                "approval_number": user.approval_number,
                "household_size": user.household_size,
                "email_verified": bool(user.email_verified),
                "phone_verified": bool(user.phone_verified),
                "trust_score": user.trust_score,
                "created_at": user.created_at.isoformat() if user.created_at else None,
            }
            if needle:
                hay = " ".join([
                    str(row.get("name") or ""),
                    str(row.get("email") or ""),
                    str(row.get("phone") or ""),
                    str(row.get("role") or ""),
                    str(row.get("referral_code") or ""),
                    str(row.get("approval_number") or ""),
                    str(row.get("community_id") or ""),
                    str(row.get("address") or ""),
                ]).lower()
                if needle not in hay:
                    continue
            results.append(row)

        return {
            "total": len(results),
            "users": results,
            "counts": {
                "all": db.query(User).count(),
                "donor": db.query(User).filter(User.role == UserRole.DONOR).count(),
                "recipient": db.query(User).filter(User.role == UserRole.RECIPIENT).count(),
                "admin": db.query(User).filter(User.role == UserRole.ADMIN).count(),
                "driver": db.query(User).filter(User.role == UserRole.DRIVER).count(),
                "volunteer": db.query(User).filter(User.role == UserRole.VOLUNTEER).count(),
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/approval-codes/validate")
async def validate_approval_code(
    code: str,
    request: Request,
    db: Session = Depends(get_db),
):
    """Public lookup: valid only if format matches and code is unclaimed/unrevoked."""
    enforce_approval_validate_rate_limit(request)
    normalized = _normalize_approval_code(code)
    if not _approval_code_format_ok(normalized):
        return {
            "valid": False,
            "community_id": None,
            "community_name": None,
            "school_code": None,
        }

    row = (
        db.query(ApprovalCode)
        .filter(
            ApprovalCode.code == normalized,
            ApprovalCode.is_claimed == False,  # noqa: E712
            ApprovalCode.is_revoked == False,  # noqa: E712
        )
        .first()
    )
    if not row:
        return {
            "valid": False,
            "community_id": None,
            "community_name": None,
            "school_code": None,
        }

    community_name = await _community_name_for_id(row.community_id)
    return {
        "valid": True,
        "community_id": row.community_id,
        "community_name": community_name,
        "school_code": row.school_code,
    }


@app.get("/api/user/communities")
async def get_user_communities(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
):
    """Communities the signed-in user belongs to."""
    user = _require_user_from_credentials(credentials, db)
    return {"communities": _user_memberships(db, user)}


@app.post("/api/user/communities/join")
async def join_community_with_code(
    payload: JoinCommunityRequest,
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
):
    """Join an additional community by claiming one of its approval codes."""
    enforce_approval_validate_rate_limit(request)
    user = _require_user_from_credentials(credentials, db)
    now = datetime.utcnow()
    with join_community_attempts_lock:
        attempts = [
            ts for ts in join_community_attempts_by_user.get(user.id, [])
            if ts > now - JOIN_COMMUNITY_RATE_LIMIT_WINDOW
        ]
        if len(attempts) >= JOIN_COMMUNITY_RATE_LIMIT_MAX_ATTEMPTS:
            raise HTTPException(
                status_code=429,
                detail="Too many join attempts. Please try again in a few minutes.",
            )
        attempts.append(now)
        join_community_attempts_by_user[user.id] = attempts

    code = _normalize_approval_code(payload.approval_code)
    if not _approval_code_format_ok(code):
        raise HTTPException(
            status_code=400,
            detail="Invalid approval code format. Use 3 letters followed by 6 digits (e.g. RBE123456).",
        )
    code_row = _find_open_approval_code(db, code)
    if not code_row:
        raise HTTPException(status_code=400, detail="Invalid or already used approval code")
    # Check before claiming so a duplicate join doesn't burn the code.
    if int(code_row.community_id) in _user_community_ids(db, user):
        raise HTTPException(status_code=400, detail="You're already a member of this community")

    db.add(UserCommunity(
        user_id=user.id,
        community_id=code_row.community_id,
        approval_code=code_row.code,
    ))
    if user.community_id is None:
        # First community becomes the home community, same as signup.
        user.community_id = code_row.community_id
        user.approval_number = code_row.code
    db.flush()
    if not _cas_claim_approval_code(db, code_row, user.id):
        db.rollback()
        raise HTTPException(status_code=400, detail="Invalid or already used approval code")
    db.commit()

    memberships = _user_memberships(db, user)
    joined = next(m for m in memberships if m["community_id"] == int(code_row.community_id))
    return {"success": True, "community": joined, "communities": memberships}


@app.get("/api/maps")
async def get_available_maps(
    db: Session = Depends(get_db),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(optional_security),
):
    """Maps the viewer can switch between: the public map plus private community maps."""
    maps: List[Dict[str, Any]] = [{"key": "public", "label": "Public map", "community_id": None}]
    viewer = _optional_viewer(credentials, db)
    for center in _private_maps_for_user(db, viewer):
        maps.append({"key": str(center.id), "label": center.name, "community_id": center.id})
    return {"maps": maps}


@app.put("/api/admin/communities/{community_id}/private-map")
async def update_community_private_map(
    community_id: int,
    payload: CommunityPrivateMapUpdate,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """Turn a community's private map on/off, or hide its public pin."""
    center = db.query(DistributionCenter).filter(DistributionCenter.id == community_id).first()
    if not center:
        raise HTTPException(status_code=404, detail="Community not found")
    if payload.private_map_enabled is not None:
        center.private_map_enabled = payload.private_map_enabled
    if payload.hide_from_public is not None:
        center.hide_from_public = payload.hide_from_public
    db.commit()
    db.refresh(center)
    private_listings = (
        db.query(FoodResource)
        .filter(FoodResource.is_private == True, FoodResource.community_id == center.id)  # noqa: E712
        .count()
    )
    return {
        "success": True,
        "id": center.id,
        "private_map_enabled": bool(center.private_map_enabled),
        "hide_from_public": bool(center.hide_from_public),
        "private_listing_count": private_listings,
    }


@app.get("/api/admin/communities")
async def get_admin_communities(admin_user: User = Depends(verify_admin)):
    """Active communities for approval-code generation and user assignment."""
    try:
        from backend.tools import _get_active_communities
        result = await _get_active_communities(max_results=500)
        communities = result.get("communities") or []
        if communities:
            return {
                "communities": [
                    {"id": c.get("id"), "name": c.get("name")}
                    for c in communities
                    if c.get("id") is not None and str(c.get("name") or "").strip()
                ]
            }
    except Exception as exc:
        print(f"admin communities catalog failed: {exc}")

    try:
        from backend.ai.bulk_mysql import fetch_active_communities_mysql
        rows = fetch_active_communities_mysql(max_results=500)
        return {
            "communities": [
                {"id": r.get("id"), "name": r.get("name")}
                for r in rows
                if r.get("id") is not None and str(r.get("name") or "").strip()
            ]
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to load communities: {exc}")


@app.get("/api/admin/approval-codes")
async def list_admin_approval_codes(
    community_id: Optional[int] = None,
    status: Optional[str] = None,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """List approval codes with aggregate stats (admin)."""
    query = db.query(ApprovalCode)
    if community_id is not None:
        query = query.filter(ApprovalCode.community_id == community_id)

    status_key = (status or "all").strip().lower()
    if status_key == "unclaimed":
        query = query.filter(
            ApprovalCode.is_claimed == False,  # noqa: E712
            ApprovalCode.is_revoked == False,  # noqa: E712
        )
    elif status_key == "claimed":
        query = query.filter(ApprovalCode.is_claimed == True)  # noqa: E712
    elif status_key == "revoked":
        query = query.filter(ApprovalCode.is_revoked == True)  # noqa: E712

    rows = query.order_by(ApprovalCode.created_at.desc()).limit(500).all()
    all_rows = db.query(ApprovalCode).all()
    claimed = sum(1 for r in all_rows if r.is_claimed and not r.is_revoked)
    revoked = sum(1 for r in all_rows if r.is_revoked)
    unclaimed = sum(1 for r in all_rows if not r.is_claimed and not r.is_revoked)

    return {
        "stats": {
            "total": len(all_rows),
            "claimed": claimed,
            "unclaimed": unclaimed,
            "revoked": revoked,
        },
        "codes": [
            {
                "id": r.id,
                "code": r.code,
                "school_code": r.school_code,
                "community_id": r.community_id,
                "is_claimed": bool(r.is_claimed),
                "is_revoked": bool(r.is_revoked),
                "claimed_by": r.claimed_by,
                "claimed_at": r.claimed_at.isoformat() if r.claimed_at else None,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "created_by": r.created_by,
            }
            for r in rows
        ],
    }


@app.post("/api/admin/approval-codes")
async def generate_admin_approval_codes(
    payload: ApprovalCodeGenerateRequest,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """Generate a batch of unclaimed approval codes for a community."""
    school_code = _normalize_approval_code(payload.school_code)[:3]
    if not re.match(r"^[A-Z]{3}$", school_code):
        raise HTTPException(status_code=400, detail="School code must be exactly 3 uppercase letters")

    try:
        quantity = int(payload.quantity)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid quantity")
    if quantity < 1 or quantity > 1000:
        raise HTTPException(status_code=400, detail="Quantity must be between 1 and 1000")

    community_id = int(payload.community_id)
    if community_id < 1:
        raise HTTPException(status_code=400, detail="Invalid community_id")

    existing = {
        r.code
        for r in db.query(ApprovalCode)
        .filter(ApprovalCode.school_code == school_code)
        .all()
    }

    created: List[ApprovalCode] = []
    attempts = 0
    max_attempts = quantity * 50
    while len(created) < quantity and attempts < max_attempts:
        attempts += 1
        candidate = f"{school_code}{_generate_approval_code_suffix()}"
        if candidate in existing:
            continue
        existing.add(candidate)
        row = ApprovalCode(
            code=candidate,
            school_code=school_code,
            community_id=community_id,
            is_claimed=False,
            is_revoked=False,
            created_at=datetime.utcnow(),
            created_by=admin_user.id,
        )
        db.add(row)
        created.append(row)

    if len(created) < quantity:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Could only generate {len(created)} unique codes; try a different school prefix",
        )

    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to save codes: {exc}")

    return {
        "success": True,
        "generated": len(created),
        "school_code": school_code,
        "community_id": community_id,
        "codes": [r.code for r in created],
    }


@app.get("/api/admin/approval-codes/export")
async def export_admin_approval_codes(
    community_id: Optional[int] = None,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """CSV export of unclaimed (and non-revoked) approval codes."""
    from fastapi.responses import PlainTextResponse

    query = db.query(ApprovalCode).filter(
        ApprovalCode.is_claimed == False,  # noqa: E712
        ApprovalCode.is_revoked == False,  # noqa: E712
    )
    if community_id is not None:
        query = query.filter(ApprovalCode.community_id == community_id)
    rows = query.order_by(ApprovalCode.school_code, ApprovalCode.code).all()

    lines = ["code,school_code,community_id,created_at"]
    for r in rows:
        created = r.created_at.isoformat() if r.created_at else ""
        lines.append(f"{r.code},{r.school_code},{r.community_id},{created}")

    return PlainTextResponse(
        "\n".join(lines) + ("\n" if lines else ""),
        media_type="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="foodmaps-approval-codes.csv"'
        },
    )


@app.post("/api/admin/approval-codes/{code_id}/revoke")
async def revoke_admin_approval_code(
    code_id: int,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """Soft-revoke an unclaimed approval code so it cannot be used at signup."""
    row = db.query(ApprovalCode).filter(ApprovalCode.id == code_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Approval code not found")
    if row.is_claimed:
        raise HTTPException(status_code=400, detail="Cannot revoke a claimed approval code")
    if row.is_revoked:
        return {"success": True, "id": row.id, "is_revoked": True}

    row.is_revoked = True
    db.commit()
    return {"success": True, "id": row.id, "is_revoked": True}


@app.put("/api/admin/users/{user_id}/community")
async def update_admin_user_community(
    user_id: int,
    payload: AdminUserCommunityUpdate,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """Manually assign or clear a user's community (queue assignment)."""
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if payload.community_id is not None and int(payload.community_id) < 1:
        raise HTTPException(status_code=400, detail="Invalid community_id")

    user.community_id = payload.community_id
    db.commit()
    db.refresh(user)
    community_name = await _community_name_for_id(user.community_id)
    return {
        "success": True,
        "id": user.id,
        "community_id": user.community_id,
        "community_name": community_name,
        "approval_number": user.approval_number,
    }


@app.get("/api/admin/stats")
async def get_admin_stats(admin_user: User = Depends(verify_admin), db: Session = Depends(get_db)):
    """Get admin dashboard aggregate stats from the primary database."""
    try:
        total_users = db.query(User).count()
        total_listings = db.query(FoodResource).count()
        total_schedules = db.query(DonationSchedule).count()
        active_tasks = db.query(DonationReminder).filter(
            DonationReminder.status.in_([ReminderStatus.PENDING, ReminderStatus.SENT])
        ).count()
        pending_listings = db.query(FoodResource).filter(FoodResource.status == "pending").count()

        return {
            "users": total_users,
            "listings": total_listings,
            "schedules": total_schedules,
            "tasks": active_tasks,
            "pending_listings": pending_listings,
            "connected": True,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _review_listing_status(item: FoodResource, *, approve: bool, db: Session) -> dict:
    item.status = "available" if approve else "declined"
    item.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(item)
    return serialize_listing(item, include_donor=True, include_donor_contact=False)


@app.get("/api/admin/listings/pending")
async def admin_pending_listings(
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """Queue of donation listings awaiting admin approve/decline."""
    rows = (
        db.query(FoodResource)
        .filter(FoodResource.status == "pending")
        .order_by(FoodResource.created_at.desc())
        .limit(200)
        .all()
    )
    listings = [
        serialize_listing(r, include_donor=True, include_donor_contact=True) for r in rows
    ]
    return {"count": len(listings), "listings": listings}


@app.post("/api/admin/listings/{listing_id}/approve")
async def admin_approve_listing(
    listing_id: int,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    item = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Listing not found")
    if str(item.status or "").lower() not in ("pending", "declined"):
        raise HTTPException(
            status_code=400,
            detail=f"Listing status is '{item.status}', not pending/declined",
        )
    listing = _review_listing_status(item, approve=True, db=db)
    return {"success": True, "listing": listing, "message": "Listing approved — now live on Find Food"}


@app.post("/api/admin/listings/{listing_id}/decline")
async def admin_decline_listing(
    listing_id: int,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    item = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Listing not found")
    if str(item.status or "").lower() not in ("pending", "available"):
        # Allow declining pending; also allow pulling live listings off the map.
        if str(item.status or "").lower() == "declined":
            return {"success": True, "listing": serialize_listing(item), "message": "Already declined"}
        raise HTTPException(
            status_code=400,
            detail=f"Cannot decline listing with status '{item.status}'",
        )
    listing = _review_listing_status(item, approve=False, db=db)
    return {"success": True, "listing": listing, "message": "Listing declined"}


@app.post("/api/admin/listings/bulk-review")
async def admin_bulk_review_listings(
    request: Request,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """Approve or decline many pending listings at once."""
    body = await request.json()
    ids = body.get("ids") or []
    action = str(body.get("action") or "").strip().lower()
    if action not in ("approve", "decline", "reject"):
        raise HTTPException(status_code=400, detail="action must be approve or decline")
    if not isinstance(ids, list) or not ids:
        raise HTTPException(status_code=400, detail="ids must be a non-empty list")

    approve = action == "approve"
    succeeded = []
    failed = []
    for raw_id in ids:
        try:
            lid = int(raw_id)
        except (TypeError, ValueError):
            failed.append({"id": raw_id, "error": "invalid id"})
            continue
        item = db.query(FoodResource).filter(FoodResource.id == lid).first()
        if not item:
            failed.append({"id": lid, "error": "not found"})
            continue
        st = str(item.status or "").lower()
        if approve and st not in ("pending", "declined"):
            failed.append({"id": lid, "error": f"status={st}"})
            continue
        if not approve and st not in ("pending", "available"):
            failed.append({"id": lid, "error": f"status={st}"})
            continue
        try:
            _review_listing_status(item, approve=approve, db=db)
            succeeded.append(lid)
        except Exception as exc:
            failed.append({"id": lid, "error": str(exc)})

    return {
        "success": True,
        "action": "approve" if approve else "decline",
        "succeeded": succeeded,
        "failed": failed,
        "count": len(succeeded),
    }


@app.get("/api/admin/settings/require_listing_approval")
async def admin_get_require_listing_approval(
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    from backend.platform_settings import (
        SETTING_REQUIRE_LISTING_APPROVAL,
        get_platform_setting_bool,
    )

    enabled = get_platform_setting_bool(db, SETTING_REQUIRE_LISTING_APPROVAL, default=True)
    return {"key": SETTING_REQUIRE_LISTING_APPROVAL, "value": enabled}


@app.put("/api/admin/settings/require_listing_approval")
async def admin_set_require_listing_approval(
    request: Request,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    from backend.platform_settings import (
        SETTING_REQUIRE_LISTING_APPROVAL,
        set_platform_setting,
    )

    body = await request.json()
    raw = body.get("value", body.get("enabled", body.get("require_listing_approval")))
    if isinstance(raw, str):
        enabled = raw.strip().lower() in {"1", "true", "yes", "on"}
    else:
        enabled = bool(raw)
    set_platform_setting(db, SETTING_REQUIRE_LISTING_APPROVAL, enabled)
    return {
        "key": SETTING_REQUIRE_LISTING_APPROVAL,
        "value": enabled,
        "message": (
            "New donation listings will wait for approval"
            if enabled
            else "New donation listings will go live immediately"
        ),
    }


@app.get("/api/public/stats")
@app.get("/public/stats")
async def get_public_stats(response: Response, db: Session = Depends(get_db)):
    """Lightweight, cache-friendly impact totals for the public landing page.

    Claimed pounds and families come from listings, leaving out test ones;
    recovered pounds and organizations from the admin Impact Data log; schools
    are the public centers carrying the school partner badge.
    """
    try:
        normalized_unit = func.lower(func.coalesce(FoodResource.unit, ""))
        pounds_expr = case(
            (FoodResource.est_weight_kg.isnot(None), FoodResource.est_weight_kg * 2.20462),
            (normalized_unit.in_(["lb", "lbs", "pound", "pounds"]), FoodResource.qty),
            else_=FoodResource.qty * 0.5,
        )

        totals = db.query(
            func.count(FoodResource.id).label("claimed_listings"),
            func.coalesce(func.sum(pounds_expr), 0.0).label("pounds_donated_lbs"),
            func.count(func.distinct(FoodResource.recipient_id)).label("families_helped"),
            func.max(FoodResource.claimed_at).label("updated_at"),
        ).filter(
            FoodResource.status.in_(account_stats.CONFIRMED_STATUSES),
            func.lower(func.trim(func.coalesce(FoodResource.title, ""))).notin_(account_stats.TEST_LISTING_TITLES),
        ).first()
        log = db.query(
            func.coalesce(func.sum(ImpactEntry.food_saved_from_waste_lb), 0.0).label("recovered"),
            func.count(func.distinct(func.lower(func.trim(ImpactEntry.organization)))).label("organizations"),
            func.max(ImpactEntry.date).label("last_date"),
        ).first()
        schools = db.query(func.count(DistributionCenter.id)).filter(
            DistributionCenter.is_active == True,  # noqa: E712
            DistributionCenter.school_partner == True,  # noqa: E712
            or_(DistributionCenter.hide_from_public == False, DistributionCenter.hide_from_public.is_(None)),  # noqa: E712
        ).scalar()

        claimed_lbs = max(0, int(round(float(totals.pounds_donated_lbs or 0))))
        recovered_lbs = max(0, int(round(float(log.recovered or 0))))
        # The day of the latest activity, as a calendar date (no time zone to shift it).
        days = [log.last_date.isoformat()] if log.last_date else []
        if totals.updated_at:
            days.append(local_display(totals.updated_at, zone(), "%Y-%m-%d"))

        response.headers["Cache-Control"] = "public, max-age=1800"
        return {
            "pounds_donated_lbs": claimed_lbs,
            "pounds_recovered_lbs": recovered_lbs,
            "pounds_total_lbs": claimed_lbs + recovered_lbs,
            "families_helped": int(totals.families_helped or 0),
            "schools_supported": int(schools or 0),
            "organizations_supported": int(log.organizations or 0),
            "claimed_listings": int(totals.claimed_listings or 0),
            "updated_at": totals.updated_at.isoformat() if totals.updated_at else None,
            "updated_on": max(days) if days else None,
        }
    except Exception as e:
        print(f"Public stats error: {e}")
        raise HTTPException(status_code=503, detail="Stats are unavailable right now")

# Store for pending confirmations.
# auto_release_claim runs on a threading.Timer (separate OS thread) while
# claim_listing / confirm_claim run on FastAPI's async worker. Concurrent
# access to a plain dict can race (the `if key in d ... del d[key]`
# pattern below in auto_release_claim is a classic TOCTOU). A single
# module-level Lock is enough — contention is low and operations are O(1).
pending_confirmations: dict = {}
_pending_confirmations_lock = Lock()

def generate_reset_code(length: int = 6) -> str:
    """Generate a random numeric code for SMS confirmation"""
    return ''.join(secrets.choice(string.digits) for _ in range(length))

def generate_referral_code() -> str:
    """Generate a unique referral code"""
    alphabet = string.ascii_uppercase + string.digits
    return ''.join(secrets.choice(alphabet) for _ in range(8))

def send_sms(phone: str, message: str) -> bool:
    """Send SMS using Twilio API with fallback to console logging"""
    try:
        # Check if Twilio credentials are configured
        if not TWILIO_ACCOUNT_SID or not TWILIO_AUTH_TOKEN:
            print(f"⚠️  Twilio not configured. SMS to {phone}: {message}")
            return False
        
        # Initialize Twilio client
        client = Client(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)
        
        # Format phone number (ensure it starts with +)
        formatted_phone = phone.strip()
        if not formatted_phone.startswith('+'):
            # Assume US number if no country code
            formatted_phone = '+1' + formatted_phone.replace('-', '').replace('(', '').replace(')', '').replace(' ', '').replace('.', '')
        
        # Send SMS
        message_obj = client.messages.create(
            body=message,
            from_=TWILIO_PHONE_NUMBER,
            to=formatted_phone
        )
        
        print(f"✅ SMS sent successfully to {formatted_phone} (SID: {message_obj.sid})")
        return True
        
    except Exception as e:
        print(f"❌ Failed to send SMS to {phone}: {str(e)}")
        # Log to console as fallback
        print(f"📱 SMS to {phone}: {message}")
        return False

def auto_release_claim(listing_id: int):
    """Auto-release a claim if not confirmed within time limit"""
    db = None
    try:
        db = SessionLocal()
        # Atomic check-and-remove under the lock so a concurrent
        # confirm_claim can't race us into a KeyError on `del`.
        with _pending_confirmations_lock:
            still_pending = listing_id in pending_confirmations
            if still_pending:
                pending_confirmations.pop(listing_id, None)
        if still_pending:
            item = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
            if item and item.status == "pending_confirmation":
                item.status = "available"
                item.recipient_id = None
                item.claimed_at = None
                db.commit()
                print(f"\u23f0 Auto-released listing {listing_id} due to timeout")
    except Exception as e:
        print(f"Error in auto_release_claim: {e}")
        if db is not None:
            try:
                db.rollback()
            except Exception:
                pass
    finally:
        if db is not None:
            try:
                db.close()
            except Exception:
                pass

# ============================================
# DISTRIBUTION CENTER ENDPOINTS
# ============================================

@app.get("/api/centers", response_model=List[DistributionCenterResponse])
async def get_distribution_centers(
    db: Session = Depends(get_db),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(optional_security),
):
    """Get all distribution centers (map-only communities are admin-only)."""
    try:
        query = db.query(DistributionCenter)
        viewer = _optional_viewer(credentials, db)
        if not (viewer and _user_is_admin(viewer)):
            query = query.filter(or_(
                DistributionCenter.hide_from_public == False,  # noqa: E712
                DistributionCenter.hide_from_public.is_(None),
            ))
        centers = query.all()
        return centers
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

def _require_center_text(body: dict, field: str, label: str) -> str:
    """Return a non-blank value for a column the centers table declares NOT NULL."""
    value = body.get(field)
    value = value.strip() if isinstance(value, str) else value
    if not value:
        raise HTTPException(status_code=400, detail=f"{label} is required")
    return value


def _require_center_coord(body: dict, field: str, label: str, limit: float) -> float:
    """Return a usable coordinate, rejecting the blank inputs the admin form sends.

    distribution_centers.coords_lat/lng are NOT NULL in the deployed schema and
    DistributionCenterResponse types them as plain floats, so a center saved
    without coordinates fails the INSERT outright - and would break the list
    endpoint for every client if it ever landed. The admin form posts null when
    its latitude/longitude inputs are left empty, so reject that here with a
    message the form can show instead of a 500 from the database driver.
    """
    value = body.get(field)
    if value is None or (isinstance(value, str) and not value.strip()):
        raise HTTPException(
            status_code=400,
            detail=f"{label} is required - set it manually or use the address lookup",
        )
    try:
        coord = float(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{label} must be a number")
    if coord != coord or abs(coord) > limit:  # NaN, or off the globe
        raise HTTPException(status_code=400, detail=f"{label} is out of range")
    return coord


@app.post("/api/centers")
async def create_distribution_center(request: Request, admin_user: User = Depends(verify_admin), db: Session = Depends(get_db)):
    """Create a new distribution center (Admin only)"""
    try:
        body = await request.json()
        center = DistributionCenter(
            owner_id=admin_user.id,
            name=_require_center_text(body, 'name', 'Name'),
            description=body.get('description'),
            address=_require_center_text(body, 'address', 'Address'),
            coords_lat=_require_center_coord(body, 'coords_lat', 'Latitude', 90),
            coords_lng=_require_center_coord(body, 'coords_lng', 'Longitude', 180),
            phone=body.get('phone'),
            hours=body.get('hours'),
            eligibility=body.get('eligibility'),
            languages=body.get('languages'),
            availability=body.get('availability'),
            website=body.get('website'),
            social_media=body.get('social_media'),
            coverage_areas=body.get('coverage_areas'),
            provider_types=body.get('provider_types'),
            logo_url=body.get('logo_url'),
            created_at=datetime.utcnow()
        )
        db.add(center)
        db.commit()
        db.refresh(center)
        return {"success": True, "center": center}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        print(f"Create center error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.put("/api/centers/{center_id}")
async def update_distribution_center(center_id: int, request: Request, admin_user: User = Depends(verify_admin), db: Session = Depends(get_db)):
    """Update a distribution center (Admin only)"""
    try:
        center = db.query(DistributionCenter).filter(DistributionCenter.id == center_id).first()
        if not center:
            raise HTTPException(status_code=404, detail="Center not found")
        
        body = await request.json()
        
        # Update fields if provided. The NOT NULL columns go through the same
        # guards as the create path - the admin form posts the whole record on
        # an edit too, so a cleared latitude field would otherwise fail the
        # UPDATE in the driver rather than in validation.
        if 'name' in body:
            center.name = _require_center_text(body, 'name', 'Name')
        if 'description' in body:
            center.description = body['description']
        if 'address' in body:
            center.address = _require_center_text(body, 'address', 'Address')
        if 'coords_lat' in body:
            center.coords_lat = _require_center_coord(body, 'coords_lat', 'Latitude', 90)
        if 'coords_lng' in body:
            center.coords_lng = _require_center_coord(body, 'coords_lng', 'Longitude', 180)
        if 'phone' in body:
            center.phone = body['phone']
        if 'hours' in body:
            center.hours = body['hours']
        if 'eligibility' in body:
            center.eligibility = body['eligibility']
        if 'languages' in body:
            center.languages = body['languages']
        if 'availability' in body:
            center.availability = body['availability']
        if 'website' in body:
            center.website = body['website']
        if 'social_media' in body:
            center.social_media = body['social_media']
        if 'coverage_areas' in body:
            center.coverage_areas = body['coverage_areas']
        if 'provider_types' in body:
            center.provider_types = body['provider_types']
        if 'logo_url' in body:
            center.logo_url = body['logo_url']
        if 'is_active' in body:
            center.is_active = body['is_active']
        
        db.commit()
        db.refresh(center)
        return {"success": True, "center": center}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        print(f"Update center error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/centers/{center_id}")
async def delete_distribution_center(center_id: int, admin_user: User = Depends(verify_admin), db: Session = Depends(get_db)):
    """Delete a distribution center and its inventory (Admin only)"""
    try:
        center = db.query(DistributionCenter).filter(DistributionCenter.id == center_id).first()
        if not center:
            raise HTTPException(status_code=404, detail="Center not found")
        
        # Delete associated inventory first
        db.query(CenterInventory).filter(CenterInventory.center_id == center_id).delete()
        
        # Delete the center
        db.delete(center)
        db.commit()
        return {"success": True}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        print(f"Delete center error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/centers/{center_id}", response_model=DistributionCenterWithInventory)
async def get_distribution_center(
    center_id: int,
    db: Session = Depends(get_db),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(optional_security),
):
    """Get a specific distribution center with inventory"""
    try:
        center = db.query(DistributionCenter).filter(
            DistributionCenter.id == center_id
        ).first()
        
        if not center:
            raise HTTPException(status_code=404, detail="Distribution center not found")
        if center.hide_from_public:
            viewer = _optional_viewer(credentials, db)
            if not (viewer and _user_is_admin(viewer)):
                raise HTTPException(status_code=404, detail="Distribution center not found")
        
        return center
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/centers/{center_id}/inventory", response_model=List[CenterInventoryResponse])
async def get_center_inventory(center_id: int, db: Session = Depends(get_db)):
    """Get pantry stock plus available listed food for a school/center."""
    try:
        center = db.query(DistributionCenter).filter(
            DistributionCenter.id == center_id
        ).first()

        if not center:
            raise HTTPException(status_code=404, detail="Distribution center not found")

        pantry = db.query(CenterInventory).filter(
            CenterInventory.center_id == center_id
        ).all()

        listings = (
            db.query(FoodResource)
            .filter(FoodResource.community_id == center_id)
            .filter(FoodResource.status == "available")
            .filter(public_listing_clause())
            .order_by(FoodResource.created_at.desc())
            .all()
        )
        listing_items = [
            listing_as_center_inventory_item(row, center_id)
            for row in listings
            if not _listing_deadline_passed(row)
        ]
        return [pantry_as_center_inventory_item(row) for row in pantry] + listing_items
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# Support both legacy and canonical claim routes.
@app.patch("/api/listings/get/{listing_id}")
@app.post("/api/listings/claim/{listing_id}")
async def claim_listing(listing_id: int, db: Session = Depends(get_db), credentials: HTTPAuthorizationCredentials = Depends(security)):
    """Claim a listing with SMS confirmation requirement."""
    try:
        # Authorization first — no point hitting the DB without a valid user.
        try:
            payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            user_id = str(payload.get("sub")) if payload else None
            if not user_id:
                raise HTTPException(status_code=401, detail="Invalid token")
        except Exception:
            raise HTTPException(status_code=401, detail="Invalid token")

        uid_int = int(user_id)
        now = datetime.utcnow()
        claimant = db.query(User).filter(User.id == uid_int).first()
        visible = _listing_visible_clause(db, claimant)

        # Atomic claim: only one concurrent caller can transition
        # 'available' -> 'pending_confirmation'. Prevents the read-then-
        # update race that previously let two users both win the same
        # listing.
        updated = (
            db.query(FoodResource)
            .filter(
                FoodResource.id == listing_id,
                FoodResource.status == "available",
                FoodResource.donor_id != uid_int,
                visible,
            )
            .update(
                {
                    FoodResource.status: "pending_confirmation",
                    FoodResource.recipient_id: uid_int,
                    FoodResource.claimed_at: now,
                },
                synchronize_session=False,
            )
        )
        if not updated:
            item = db.query(FoodResource).filter(FoodResource.id == listing_id, visible).first()
            db.rollback()
            if not item:
                raise HTTPException(status_code=404, detail="Listing not found")
            if item.donor_id == uid_int:
                raise HTTPException(status_code=400, detail="You cannot claim your own listing")
            raise HTTPException(status_code=400, detail="Listing is not available")

        # CRITICAL: commit the atomic status change immediately. Without
        # this, get_db()'s session.close() at request-end would roll back
        # the UPDATE, leaving the listing visible as 'available' to other
        # users during the 5-minute confirmation window — letting a
        # second user race in and claim the same listing.
        db.commit()

        item = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
        # Get user details (claimant must have a phone for SMS confirmation).
        claimant = db.query(User).filter(User.id == uid_int).first()
        if not claimant or not claimant.phone:
            # Roll back the claim so the listing goes back to 'available'.
            (
                db.query(FoodResource)
                .filter(FoodResource.id == listing_id, FoodResource.recipient_id == uid_int)
                .update(
                    {
                        FoodResource.status: "available",
                        FoodResource.recipient_id: None,
                        FoodResource.claimed_at: None,
                    },
                    synchronize_session=False,
                )
            )
            db.commit()
            raise HTTPException(status_code=400, detail="Phone number required")

        donor = db.query(User).filter(User.id == item.donor_id).first()
        
        # Generate confirmation code
        confirmation_code = generate_reset_code(4)

        # Store confirmation code (the listing was already moved to
        # pending_confirmation by the atomic update above).
        with _pending_confirmations_lock:
            pending_confirmations[listing_id] = {
                'code': confirmation_code,
                'recipient_id': uid_int,
                'expires_at': datetime.utcnow() + timedelta(minutes=5)
            }
        
        # Send SMS to recipient. Capture the delivery result — if Twilio
        # is unconfigured or the send fails, we need to surface the code
        # inline to the recipient so they can still confirm. Otherwise
        # the listing silently auto-releases after 5 minutes and the
        # user thinks "claiming is broken".
        recipient_msg = f"You claimed '{item.title}'. Reply with code {confirmation_code} within 5 minutes to confirm. Address: {item.address}"
        sms_delivered = bool(send_sms(claimant.phone, recipient_msg))

        # Send SMS to donor if they have a phone (best-effort).
        if donor and donor.phone:
            donor_msg = f"Your listing '{item.title}' was claimed by {claimant.name}. Waiting for confirmation."
            send_sms(donor.phone, donor_msg)

        # Set auto-release timer
        timer = Timer(300.0, auto_release_claim, args=[listing_id])  # 5 minutes
        timer.start()

        response: dict = {
            "success": True,
            "message": (
                "Claim initiated. Check your phone for confirmation code."
                if sms_delivered
                else "Claim initiated. SMS delivery is unavailable — use the code shown to confirm."
            ),
            "listing": serialize_listing(item),
            "sms_delivered": sms_delivered,
        }
        if not sms_delivered:
            # Safe: the request is already authenticated as the recipient
            # who just claimed, so they can confirm regardless. This
            # prevents a silent dead-end when Twilio is not configured.
            response["confirm_code"] = confirmation_code
        return response
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/listings/confirm/{listing_id}")
async def confirm_claim(listing_id: int, request: Request, db: Session = Depends(get_db), credentials: HTTPAuthorizationCredentials = Depends(security)):
    """Confirm a claim with SMS code."""
    try:
        body = await request.json()
        code = body.get('code', '').strip()
        
        if not code:
            raise HTTPException(status_code=400, detail="Confirmation code required")
        
        # Atomically pop-and-validate so the auto-release Timer can't
        # race us into a KeyError or a double-confirm.
        with _pending_confirmations_lock:
            confirmation = pending_confirmations.get(listing_id)
            if confirmation is None:
                raise HTTPException(status_code=400, detail="No pending confirmation for this listing")

        # Check if code matches. Use a constant-time compare so a
        # remote attacker can't infer the code from response timing.
        if not hmac.compare_digest(str(confirmation['code']), str(code)):
            raise HTTPException(status_code=400, detail="Invalid confirmation code")

        # Check if expired
        if datetime.utcnow() > confirmation['expires_at']:
            with _pending_confirmations_lock:
                pending_confirmations.pop(listing_id, None)
            raise HTTPException(status_code=400, detail="Confirmation code expired")
        
        # Verify user authorization
        try:
            payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
            if user_id != confirmation['recipient_id']:
                raise HTTPException(status_code=403, detail="Not authorized")
        except Exception:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        # Update listing status to claimed
        item = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
        if not item:
            raise HTTPException(status_code=404, detail="Listing not found")
        
        item.status = "claimed"
        db.commit()
        
        # Clean up confirmation
        with _pending_confirmations_lock:
            pending_confirmations.pop(listing_id, None)
        
        # Get user details for notification
        claimant = db.query(User).filter(User.id == user_id).first()
        donor = db.query(User).filter(User.id == item.donor_id).first()
        
        # Send confirmation SMS to both parties
        if claimant and claimant.phone:
            msg = f"Claim confirmed! You can now pick up '{item.title}' at {item.address}. Contact donor: {donor.phone if donor and donor.phone else 'N/A'}"
            send_sms(claimant.phone, msg)
        
        if donor and donor.phone:
            msg = f"Claim confirmed! {claimant.name if claimant else 'Recipient'} will pick up '{item.title}'. Contact: {claimant.phone if claimant and claimant.phone else 'N/A'}"
            send_sms(donor.phone, msg)
        
        return {
            "success": True,
            "message": "Claim confirmed successfully",
            "listing": serialize_listing(item)
        }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/listings/{listing_id}/verify-before")
async def verify_before_pickup(
    listing_id: int,
    request: Request,
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """Upload before-pickup verification photo"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        body = await request.json()
        photo_data = body.get('photo')
        notes = body.get('notes', '')
        
        if not photo_data:
            raise HTTPException(status_code=400, detail="Photo data required")
        
        listing = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
        if not listing:
            raise HTTPException(status_code=404, detail="Listing not found")
        
        # Verify user is the recipient
        if listing.recipient_id != user_id:
            raise HTTPException(status_code=403, detail="Not authorized")
        
        # Update listing
        listing.before_photo = photo_data
        listing.before_verified_at = datetime.utcnow()
        listing.verification_status = "before_verified"
        if notes:
            listing.pickup_notes = notes
        
        db.commit()
        
        return {
            "success": True,
            "message": "Before-pickup photo uploaded successfully",
            "verification_status": listing.verification_status
        }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/listings/{listing_id}/verify-after")
async def verify_after_pickup(
    listing_id: int,
    request: Request,
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """Upload after-pickup verification photo and complete verification"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        body = await request.json()
        photo_data = body.get('photo')
        notes = body.get('notes', '')
        
        if not photo_data:
            raise HTTPException(status_code=400, detail="Photo data required")
        
        listing = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
        if not listing:
            raise HTTPException(status_code=404, detail="Listing not found")
        
        # Verify user is the recipient
        if listing.recipient_id != user_id:
            raise HTTPException(status_code=403, detail="Not authorized")
        
        # Update listing
        listing.after_photo = photo_data
        listing.after_verified_at = datetime.utcnow()
        listing.verification_status = "completed"
        listing.status = "completed"
        if notes:
            listing.pickup_notes = (listing.pickup_notes or '') + "\n" + notes
        
        db.commit()
        
        return {
            "success": True,
            "message": "Pickup completed and verified successfully",
            "verification_status": listing.verification_status
        }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/listings/{listing_id}/verification")
async def get_verification_status(
    listing_id: int,
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """Get verification status and photos for a listing"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        listing = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
        if not listing:
            raise HTTPException(status_code=404, detail="Listing not found")
        
        # Only donor or recipient can see verification
        if listing.donor_id != user_id and listing.recipient_id != user_id:
            raise HTTPException(status_code=403, detail="Not authorized")
        
        return {
            "verification_status": listing.verification_status,
            "before_photo": listing.before_photo,
            "after_photo": listing.after_photo,
            "before_verified_at": listing.before_verified_at.isoformat() if listing.before_verified_at else None,
            "after_verified_at": listing.after_verified_at.isoformat() if listing.after_verified_at else None,
            "pickup_notes": listing.pickup_notes
        }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/user/send-verification-email")
async def send_verification_email(
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """Send verification email to user"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Generate verification token (valid for 24 hours)
        verification_token = jwt.encode(
            {
                "sub": str(user.id),
                "email": user.email,
                "purpose": "email_verification",
                "exp": datetime.utcnow() + timedelta(hours=24)
            },
            JWT_SECRET,
            algorithm=JWT_ALGORITHM
        )
        
        base_url = get_public_base_url()
        encoded_token = quote(verification_token, safe="")
        verification_link = f"{base_url}/verify-email?token={encoded_token}"
        send_verification_email_message(user.email, user.name or "there", verification_link)

        return {
            "success": True,
            "message": "Verification email sent successfully"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/verify-email")
async def verify_email_endpoint(token: str, db: Session = Depends(get_db)):
    """Verify email with token from link"""
    try:
        # Decode token
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        
        if payload.get("purpose") != "email_verification":
            raise HTTPException(status_code=400, detail="Invalid verification token")
        
        user_id = int(payload.get("sub"))
        user = db.query(User).filter(User.id == user_id).first()
        
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Mark email as verified
        user.email_verified = True
        
        # Update trust score
        current_score = getattr(user, 'trust_score', 50)
        user.trust_score = min(100, current_score + 5)
        
        db.commit()
        
        # Return HTML page with success message
        return HTMLResponse(content="""
        <!DOCTYPE html>
        <html>
        <head>
            <title>Email Verified - Do Good Food Maps</title>
            <style>
                body {
                    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
                    display: flex;
                    justify-content: center;
                    align-items: center;
                    min-height: 100vh;
                    margin: 0;
                    background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                }
                .container {
                    background: white;
                    padding: 3rem;
                    border-radius: 1rem;
                    box-shadow: 0 20px 60px rgba(0,0,0,0.3);
                    text-align: center;
                    max-width: 500px;
                }
                .icon {
                    font-size: 4rem;
                    margin-bottom: 1rem;
                }
                h1 {
                    color: #2d3748;
                    margin: 0 0 1rem 0;
                }
                p {
                    color: #4a5568;
                    margin-bottom: 2rem;
                }
                .button {
                    display: inline-block;
                    padding: 0.75rem 2rem;
                    background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                    color: white;
                    text-decoration: none;
                    border-radius: 0.5rem;
                    font-weight: 600;
                }
            </style>
        </head>
        <body>
            <div class="container">
                <div class="icon">✅</div>
                <h1>Email Verified!</h1>
                <p>Your email has been successfully verified. Your trust score has increased by 5 points!</p>
                <a href="/" class="button">Return to Do Good Food Maps</a>
            </div>
        </body>
        </html>
        """, status_code=200)
        
    except jwt.ExpiredSignatureError:
        return HTMLResponse(content="""
        <!DOCTYPE html>
        <html>
        <head>
            <title>Link Expired - Do Good Food Maps</title>
            <style>
                body {
                    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
                    display: flex;
                    justify-content: center;
                    align-items: center;
                    min-height: 100vh;
                    margin: 0;
                    background: linear-gradient(135deg, #f093fb 0%, #f5576c 100%);
                }
                .container {
                    background: white;
                    padding: 3rem;
                    border-radius: 1rem;
                    box-shadow: 0 20px 60px rgba(0,0,0,0.3);
                    text-align: center;
                    max-width: 500px;
                }
                .icon {
                    font-size: 4rem;
                    margin-bottom: 1rem;
                }
                h1 {
                    color: #2d3748;
                    margin: 0 0 1rem 0;
                }
                p {
                    color: #4a5568;
                    margin-bottom: 2rem;
                }
                .button {
                    display: inline-block;
                    padding: 0.75rem 2rem;
                    background: linear-gradient(135deg, #f093fb 0%, #f5576c 100%);
                    color: white;
                    text-decoration: none;
                    border-radius: 0.5rem;
                    font-weight: 600;
                }
            </style>
        </head>
        <body>
            <div class="container">
                <div class="icon">⏰</div>
                <h1>Link Expired</h1>
                <p>This verification link has expired. Please request a new verification email from your account settings.</p>
                <a href="/" class="button">Return to Do Good Food Maps</a>
            </div>
        </body>
        </html>
        """, status_code=400)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid or expired token")

# ============================================================================
# SAFETY AND TRUST ENDPOINTS
# ============================================================================

@app.get("/api/user/trust-score")
async def get_trust_score(
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """Get user's trust score and verification status"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        return {
            "trust_score": getattr(user, 'trust_score', 50),
            "verification_status": {
                "verified": getattr(user, 'email_verified', False) and getattr(user, 'phone_verified', False),
                "email_verified": getattr(user, 'email_verified', False),
                "phone_verified": getattr(user, 'phone_verified', False),
                "id_verified": getattr(user, 'id_verified', False),
                "address_verified": getattr(user, 'address_verified', False)
            },
            "stats": {
                "completed_exchanges": getattr(user, 'completed_exchanges', 0),
                "positive_feedback": getattr(user, 'positive_feedback', 0),
                "negative_feedback": getattr(user, 'negative_feedback', 0),
                "verified_pickups": getattr(user, 'verified_pickups', 0)
            }
        }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/safety/report")
async def submit_safety_report(
    request: Request,
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """Submit a safety report"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        data = await request.json()
        report_type = data.get('type')
        description = data.get('description')
        listing_id = data.get('listingId')
        evidence = data.get('evidence')
        
        if not report_type or not description:
            raise HTTPException(status_code=400, detail="Missing required fields")
        
        # Note: SafetyReport table exists and should work
        try:
            # Convert string to enum
            report_type_enum = ReportType[report_type.upper().replace(' ', '_')] if report_type.upper().replace(' ', '_') in ReportType.__members__ else ReportType.OTHER
            
            new_report = SafetyReport(
                reporter_id=user_id,
                report_type=report_type_enum,
                description=description,
                listing_id=int(listing_id) if listing_id else None,
                evidence=evidence
            )
            
            db.add(new_report)
            db.commit()
            db.refresh(new_report)
            
            return {
                "success": True,
                "message": "Report submitted successfully",
                "report_id": new_report.id
            }
        except Exception as inner_e:
            db.rollback()
            # If table doesn't exist yet, log the report attempt
            print(f"Safety report error: {str(inner_e)}")
            print(f"Safety report logged: {report_type} by user {user_id}")
            return {
                "success": True,
                "message": "Report received and will be reviewed"
            }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/user/update-trust-score")
async def update_trust_score(
    request: Request,
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """Update user trust score (internal use or admin)"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        data = await request.json()
        action = data.get('action')  # 'completed_exchange', 'positive_feedback', 'verified_pickup', etc.
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Update based on action
        trust_increase = 0
        if action == 'completed_exchange':
            user.completed_exchanges = getattr(user, 'completed_exchanges', 0) + 1
            trust_increase = 2
        elif action == 'positive_feedback':
            user.positive_feedback = getattr(user, 'positive_feedback', 0) + 1
            trust_increase = 3
        elif action == 'verified_pickup':
            user.verified_pickups = getattr(user, 'verified_pickups', 0) + 1
            trust_increase = 5
        elif action == 'email_verified':
            user.email_verified = True
            trust_increase = 5
        elif action == 'phone_verified':
            user.phone_verified = True
            trust_increase = 5
        
        # Update trust score (cap at 100)
        current_score = getattr(user, 'trust_score', 50)
        user.trust_score = min(100, current_score + trust_increase)
        
        db.commit()
        
        return {
            "success": True,
            "new_trust_score": user.trust_score,
            "increase": trust_increase
        }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/listings/create")
async def create_listing(title: str, desc: str, category: FoodCategory, qty: float, unit: str, perishability: PerishabilityLevel, address: str,  pickup_start: str, pickup_end: str, est_w: float = 0, images: Optional[str] = None, is_private: bool = False, map_community_id: Optional[int] = None, donor_id: Optional[int] = None, db: Session = Depends(get_db), credentials: Optional[HTTPAuthorizationCredentials] = Depends(optional_security)):
    """
    Create a FoodResource and attempt server-side geocoding using Mapbox when an address is provided
    and coords are not supplied. Returns the created listing as JSON.

    `images` may be a JSON-encoded array of URL strings (e.g. paths returned by
    /api/ai/upload_image) to attach as listing photos.

    `is_private` posts the listing only to the private map of
    `map_community_id`, which must be a private map the donor can open.

    SECURITY: a valid JWT is required and the donor is always the token's
    user. The legacy `donor_id` URL parameter is accepted but ignored, so a
    caller can't post as someone else by naming their id (S-14).
    """
    try:
        session_error = "Your session is missing or expired. Please sign in to continue."
        if not (credentials and getattr(credentials, "credentials", None)):
            raise HTTPException(status_code=401, detail=session_error)
        try:
            payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            donor_id = int(payload["sub"])
        except Exception:
            raise HTTPException(status_code=401, detail=session_error)

        # Enforce that donor has a phone number on file
        donor = db.query(User).filter(User.id == int(donor_id)).first()
        if not donor:
            raise HTTPException(status_code=404, detail="Donor not found")
        if not donor.phone or len(str(donor.phone).strip()) < 7:
            raise HTTPException(status_code=400, detail="A valid phone number is required to create a listing")

        listing_community_id = None
        if is_private:
            allowed = {c.id for c in _private_maps_for_user(db, donor)}
            if map_community_id is None or int(map_community_id) not in allowed:
                raise HTTPException(status_code=403, detail="You can't post to that private map")
            listing_community_id = int(map_community_id)

        # Validate and normalize the optional images parameter. We store a
        # JSON-encoded array of URL strings; reject anything else to avoid
        # storing arbitrary blobs (or huge data URLs) on the listing row.
        images_json = None
        if images:
            try:
                parsed = json.loads(images) if isinstance(images, str) else images
            except Exception:
                raise HTTPException(status_code=400, detail="images must be a JSON array of URL strings")
            if not isinstance(parsed, list):
                raise HTTPException(status_code=400, detail="images must be a JSON array of URL strings")
            cleaned = []
            for u in parsed:
                if not isinstance(u, str):
                    continue
                s = u.strip()
                if not s:
                    continue
                # Only accept relative /uploads/... paths or http(s) URLs.
                if not (s.startswith("/uploads/") or s.startswith("http://") or s.startswith("https://")):
                    continue
                if len(s) > 1024:
                    continue
                cleaned.append(s)
                if len(cleaned) >= 8:
                    break
            images_json = json.dumps(cleaned) if cleaned else None

        from backend.platform_settings import resolve_donation_create_status
        listing_status = resolve_donation_create_status(
            is_admin=_user_is_admin(donor),
            db=db,
        )

        item = FoodResource(
            donor_id=donor_id,
            title=title,
            description=desc,
            category=category,
            qty=qty,
            unit=unit,
            perishability=perishability,
            pickup_window_start=_parse_client_datetime(pickup_start, "pickup start"),
            pickup_window_end=_parse_client_datetime(pickup_end, "pickup end"),
            address=address,
            images=images_json,
            status=listing_status,
            is_private=bool(is_private),
            community_id=listing_community_id,
            created_at=datetime.utcnow()
        )

        # If coords are missing and address provided, attempt Mapbox geocoding
        try:
            if (item.coords_lat is None or item.coords_lng is None) and item.address:
                MAPBOX_TOKEN = os.getenv('MAPBOX_TOKEN')
                if MAPBOX_TOKEN:
                    from urllib.parse import quote as urlquote
                    import httpx
                    geocode_url = f"https://api.mapbox.com/geocoding/v5/mapbox.places/{urlquote(item.address)}.json"
                    params = {"access_token": MAPBOX_TOKEN, "limit": 1}
                    with httpx.Client(timeout=10.0) as client:
                        resp = client.get(geocode_url, params=params)
                        if resp.status_code == 200:
                            data = resp.json()
                            features = data.get('features') or []
                            if len(features) > 0:
                                center = features[0].get('center')
                                if center and len(center) >= 2:
                                    # Mapbox returns [lng, lat]
                                    item.coords_lng = float(center[0])
                                    item.coords_lat = float(center[1])
                else:
                    # No MAPBOX token configured - skip geocoding
                    pass
        except Exception as ge:
            # Don't fail the request if geocoding fails; log and continue
            try:
                print(f"Geocoding error for address {item.address}: {ge}")
            except Exception:
                pass

        db.add(item)
        db.commit()
        db.refresh(item)
        awaiting = str(item.status or "").lower() == "pending"
        return {
            "success": True,
            "listing": serialize_listing(item),
            "awaiting_approval": awaiting,
            "message": (
                "Listing submitted and waiting for admin approval before it appears on Find Food."
                if awaiting
                else "Listing created successfully."
            ),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/listings/user-details/{listing_id}")
async def get_user_details(
    listing_id: int,
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Return the counterparty contact info for a claimed listing:
    - If requester is the recipient who claimed the listing, return the donor's name/phone.
    - If requester is the donor who created the listing, return the recipient's name/phone.
    """
    try:
        try:
            payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            user_role = str(payload.get("role") or "").lower() if payload else None
            user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        except Exception:
            raise HTTPException(status_code=401, detail="Your session is missing or expired. Please sign in to continue.")

        if user_role not in ("donor", "recipient"):
            raise HTTPException(status_code=403, detail="Not authorized")

        listing = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
        if not listing:
            raise HTTPException(status_code=404, detail="Listing not found")

        # Recipient can only see donor for listings they claimed
        if user_role == "recipient":
            if listing.recipient_id is None or listing.recipient_id != user_id:
                raise HTTPException(status_code=403, detail="Not authorized for this listing")
            donor = db.query(User).filter(User.id == listing.donor_id).first()
            if not donor:
                # Return empty contact gracefully if donor record is missing
                return {"name": "", "phone": ""}
            return {"name": donor.name or "", "phone": donor.phone or ""}

        # Donor can only see recipient for their own listing
        if listing.donor_id != user_id:
            raise HTTPException(status_code=403, detail="Not authorized for this listing")
        # If not yet claimed or recipient missing, return empty contact gracefully
        if listing.recipient_id is None:
            return {"name": "", "phone": ""}
        recipient = db.query(User).filter(User.id == listing.recipient_id).first()
        if not recipient:
            return {"name": "", "phone": ""}
        return {"name": recipient.name or "", "phone": recipient.phone or ""}

    except HTTPException:
        raise
    except Exception as e:
        try:
            print(f"/api/listings/user-details error: {e}")
        except Exception:
            pass
        raise HTTPException(status_code=500, detail="Failed to fetch user details")   



# Food Safety Checklist Endpoints
@app.post("/api/food/safety-check")
async def submit_safety_check(
    listing_id: int,
    storage_temperature: Optional[float] = None,
    is_refrigerated: bool = False,
    is_frozen: bool = False,
    packaging_condition: str = 'good',
    safety_score: int = 0,
    safety_notes: Optional[str] = None,
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Submit a food safety checklist for a listing.
    Only the donor who created the listing can submit safety checks.
    """
    try:
        # Verify user
        try:
            payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        except Exception:
            raise HTTPException(status_code=401, detail="Authentication required")
        
        # Get the listing
        listing = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
        if not listing:
            raise HTTPException(status_code=404, detail="Listing not found")
        
        # Verify the user is the donor
        if listing.donor_id != user_id:
            raise HTTPException(status_code=403, detail="Only the donor can submit safety checks")
        
        # Validate safety score
        if safety_score < 0 or safety_score > 100:
            raise HTTPException(status_code=400, detail="Safety score must be between 0 and 100")
        
        # Validate packaging condition
        valid_conditions = ['excellent', 'good', 'fair', 'poor']
        if packaging_condition not in valid_conditions:
            raise HTTPException(status_code=400, detail=f"Invalid packaging condition. Must be one of: {', '.join(valid_conditions)}")
        
        # Update listing with safety information
        listing.storage_temperature = storage_temperature
        listing.is_refrigerated = is_refrigerated
        listing.is_frozen = is_frozen
        listing.packaging_condition = packaging_condition
        listing.safety_score = safety_score
        listing.safety_notes = safety_notes
        listing.safety_last_checked = datetime.utcnow()
        
        # Mark as passed if score >= 60 and packaging is not poor
        listing.safety_checklist_passed = (safety_score >= 60 and packaging_condition != 'poor')
        
        db.commit()
        db.refresh(listing)
        
        return {
            "success": True,
            "message": "Safety checklist submitted successfully",
            "listing": serialize_listing(listing),
            "safety_passed": listing.safety_checklist_passed
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/food/{listing_id}/safety-status")
async def get_safety_status(
    listing_id: int,
    db: Session = Depends(get_db)
):
    """
    Get the food safety status for a listing.
    Public endpoint - anyone can view safety information.
    """
    try:
        listing = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
        if not listing:
            raise HTTPException(status_code=404, detail="Listing not found")
        
        return {
            "listing_id": listing.id,
            "safety_checklist_passed": listing.safety_checklist_passed or False,
            "safety_score": listing.safety_score or 0,
            "storage_temperature": listing.storage_temperature,
            "is_refrigerated": listing.is_refrigerated or False,
            "is_frozen": listing.is_frozen or False,
            "packaging_condition": listing.packaging_condition or 'unknown',
            "safety_notes": listing.safety_notes,
            "safety_last_checked": listing.safety_last_checked.isoformat() if listing.safety_last_checked else None
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.patch("/api/food/{listing_id}/safety-update")
async def update_safety_info(
    listing_id: int,
    storage_temperature: Optional[float] = None,
    is_refrigerated: Optional[bool] = None,
    is_frozen: Optional[bool] = None,
    packaging_condition: Optional[str] = None,
    safety_notes: Optional[str] = None,
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Update partial safety information for a listing.
    Only the donor can update safety information.
    """
    try:
        # Verify user
        try:
            payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        except Exception:
            raise HTTPException(status_code=401, detail="Authentication required")
        
        # Get the listing
        listing = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
        if not listing:
            raise HTTPException(status_code=404, detail="Listing not found")
        
        # Verify the user is the donor
        if listing.donor_id != user_id:
            raise HTTPException(status_code=403, detail="Only the donor can update safety information")
        
        # Update only provided fields
        if storage_temperature is not None:
            listing.storage_temperature = storage_temperature
        if is_refrigerated is not None:
            listing.is_refrigerated = is_refrigerated
        if is_frozen is not None:
            listing.is_frozen = is_frozen
        if packaging_condition is not None:
            valid_conditions = ['excellent', 'good', 'fair', 'poor']
            if packaging_condition not in valid_conditions:
                raise HTTPException(status_code=400, detail=f"Invalid packaging condition. Must be one of: {', '.join(valid_conditions)}")
            listing.packaging_condition = packaging_condition
        if safety_notes is not None:
            listing.safety_notes = safety_notes
        
        # Update last checked timestamp
        listing.safety_last_checked = datetime.utcnow()
        
        db.commit()
        db.refresh(listing)
        
        return {
            "success": True,
            "message": "Safety information updated successfully",
            "listing": serialize_listing(listing)
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


# Pickup Reminder Endpoints
@app.get("/api/pickup-reminders/list")
async def get_pickup_reminders(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Get all pickup reminders for the authenticated user"""
    try:
        from backend.models import PickupReminder
        
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        
        reminders = db.query(PickupReminder).filter(
            PickupReminder.user_id == user_id
        ).order_by(PickupReminder.scheduled_time).all()
        
        # Enhance with listing details
        reminder_list = []
        for reminder in reminders:
            listing = db.query(FoodResource).filter(FoodResource.id == reminder.listing_id).first()
            reminder_list.append({
                "id": reminder.id,
                "listing_id": reminder.listing_id,
                "listing_title": listing.title if listing else "Unknown",
                "location": listing.address if listing else None,
                "scheduled_time": reminder.scheduled_time.isoformat() if reminder.scheduled_time else None,
                "reminder_sent_at": reminder.reminder_sent_at.isoformat() if reminder.reminder_sent_at else None,
                "status": reminder.status.value if reminder.status else "scheduled",
                "sms_sent": reminder.sms_sent,
                "email_sent": reminder.email_sent,
                "snooze_count": reminder.snooze_count,
                "snoozed_until": reminder.snoozed_until.isoformat() if reminder.snoozed_until else None
            })
        
        return {"success": True, "reminders": reminder_list}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/pickup-reminders/settings")
async def get_reminder_settings(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Get reminder settings for the authenticated user"""
    try:
        from backend.models import ReminderSettings
        
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        
        settings = db.query(ReminderSettings).filter(
            ReminderSettings.user_id == user_id
        ).first()
        
        if not settings:
            # Create default settings
            settings = ReminderSettings(
                user_id=user_id,
                enabled=True,
                advance_notice_hours=2.0,
                sms_enabled=True,
                email_enabled=False,
                auto_reminder=True
            )
            db.add(settings)
            db.commit()
            db.refresh(settings)
        
        return {
            "success": True,
            "settings": {
                "enabled": settings.enabled,
                "advance_notice_hours": settings.advance_notice_hours,
                "sms_enabled": settings.sms_enabled,
                "email_enabled": settings.email_enabled,
                "auto_reminder": settings.auto_reminder
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/pickup-reminders/settings")
async def update_reminder_settings(
    enabled: bool = True,
    advance_notice_hours: float = 2.0,
    sms_enabled: bool = True,
    email_enabled: bool = False,
    auto_reminder: bool = True,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Update reminder settings for the authenticated user"""
    try:
        from backend.models import ReminderSettings
        
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        
        settings = db.query(ReminderSettings).filter(
            ReminderSettings.user_id == user_id
        ).first()
        
        if not settings:
            settings = ReminderSettings(user_id=user_id)
            db.add(settings)
        
        settings.enabled = enabled
        settings.advance_notice_hours = advance_notice_hours
        settings.sms_enabled = sms_enabled
        settings.email_enabled = email_enabled
        settings.auto_reminder = auto_reminder
        settings.updated_at = datetime.utcnow()
        
        db.commit()
        
        return {"success": True, "message": "Settings updated successfully"}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/pickup-reminders/schedule")
async def schedule_pickup_reminder(
    listing_id: int,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Schedule a pickup reminder for a listing"""
    try:
        from backend.models import PickupReminder, ReminderSettings, PickupReminderStatus
        
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        
        # Get the listing
        listing = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
        if not listing:
            raise HTTPException(status_code=404, detail="Listing not found")
        
        # Verify user claimed this listing
        if listing.recipient_id != user_id:
            raise HTTPException(status_code=403, detail="You haven't claimed this listing")
        
        # Check if reminder already exists
        existing = db.query(PickupReminder).filter(
            PickupReminder.listing_id == listing_id,
            PickupReminder.user_id == user_id,
            PickupReminder.status.in_([PickupReminderStatus.SCHEDULED, PickupReminderStatus.SNOOZED])
        ).first()
        
        if existing:
            raise HTTPException(status_code=400, detail="Reminder already scheduled for this listing")
        
        # Get user settings
        settings = db.query(ReminderSettings).filter(
            ReminderSettings.user_id == user_id
        ).first()
        
        if not settings:
            settings = ReminderSettings(user_id=user_id)
            db.add(settings)
            db.commit()
            db.refresh(settings)
        
        # Calculate reminder time (advance_notice_hours before pickup)
        from datetime import timedelta
        pickup_time = listing.pickup_window_start
        reminder_time = pickup_time - timedelta(hours=settings.advance_notice_hours)
        
        # Create reminder
        reminder = PickupReminder(
            user_id=user_id,
            listing_id=listing_id,
            scheduled_time=reminder_time,
            status=PickupReminderStatus.SCHEDULED
        )
        
        db.add(reminder)
        db.commit()
        db.refresh(reminder)
        
        return {
            "success": True,
            "message": "Reminder scheduled successfully",
            "reminder_id": reminder.id,
            "scheduled_time": reminder_time.isoformat()
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/pickup-reminders/{reminder_id}/cancel")
async def cancel_pickup_reminder(
    reminder_id: int,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Cancel a scheduled pickup reminder"""
    try:
        from backend.models import PickupReminder, PickupReminderStatus
        
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        
        reminder = db.query(PickupReminder).filter(
            PickupReminder.id == reminder_id,
            PickupReminder.user_id == user_id
        ).first()
        
        if not reminder:
            raise HTTPException(status_code=404, detail="Reminder not found")
        
        reminder.status = PickupReminderStatus.CANCELLED
        reminder.updated_at = datetime.utcnow()
        
        db.commit()
        
        return {"success": True, "message": "Reminder cancelled"}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/pickup-reminders/{reminder_id}/snooze")
async def snooze_pickup_reminder(
    reminder_id: int,
    minutes: int = 30,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Snooze a pickup reminder"""
    try:
        from backend.models import PickupReminder, PickupReminderStatus
        from datetime import timedelta
        
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        
        reminder = db.query(PickupReminder).filter(
            PickupReminder.id == reminder_id,
            PickupReminder.user_id == user_id
        ).first()
        
        if not reminder:
            raise HTTPException(status_code=404, detail="Reminder not found")
        
        # Calculate snooze time
        snooze_until = datetime.utcnow() + timedelta(minutes=minutes)
        
        reminder.status = PickupReminderStatus.SNOOZED
        reminder.snoozed_until = snooze_until
        reminder.snooze_count += 1
        reminder.updated_at = datetime.utcnow()
        
        db.commit()
        
        return {
            "success": True,
            "message": f"Reminder snoozed for {minutes} minutes",
            "snoozed_until": snooze_until.isoformat()
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


# Referral System Endpoints
@app.get("/api/referrals/stats")
async def get_referral_stats(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Get referral statistics for admin"""
    try:
        # NOTE: verify_token() only takes a HTTPAuthorizationCredentials
        # arg and returns the raw JWT payload — not a User object. The
        # previous `verify_token(credentials.credentials, db)` call was
        # passing two positional args and treating the dict as a User,
        # which raised TypeError on every request and made this endpoint
        # 500 unconditionally.
        try:
            payload = jwt.decode(
                credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM]
            )
            uid = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        except (jwt.PyJWTError, ValueError, TypeError):
            raise HTTPException(status_code=401, detail="Invalid token")
        if uid is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        user = db.query(User).filter(User.id == uid).first()
        if not user:
            raise HTTPException(status_code=401, detail="User not found")
        
        # Check if user is admin
        if not _user_is_admin(user):
            raise HTTPException(status_code=403, detail="Admin access required")
        
        # Get all users with referral codes
        users_with_referrals = db.query(User).filter(User.referred_by_code.isnot(None)).all()
        
        # Build referral tree
        referral_data = []
        for user_item in users_with_referrals:
            referrer = db.query(User).filter(User.referral_code == user_item.referred_by_code).first()
            referral_data.append({
                "id": user_item.id,
                "name": user_item.name,
                "email": user_item.email,
                "role": user_item.role.value,
                "referral_code": user_item.referral_code,
                "referred_by_code": user_item.referred_by_code,
                "referrer_name": referrer.name if referrer else "Unknown",
                "referrer_email": referrer.email if referrer else "Unknown",
                "created_at": user_item.created_at.isoformat() if user_item.created_at else None
            })
        
        # Count total referrals per user
        referral_counts = {}
        all_users = db.query(User).filter(User.referral_code.isnot(None)).all()
        for user_item in all_users:
            count = db.query(User).filter(User.referred_by_code == user_item.referral_code).count()
            if count > 0:
                referral_counts[user_item.referral_code] = {
                    "referrer_id": user_item.id,
                    "referrer_name": user_item.name,
                    "referrer_email": user_item.email,
                    "referrer_role": user_item.role.value,
                    "total_referrals": count
                }
        
        return {
            "success": True,
            "total_referred_users": len(referral_data),
            "referral_details": referral_data,
            "top_referrers": dict(sorted(referral_counts.items(), key=lambda x: x[1]['total_referrals'], reverse=True))
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/referrals/user/{user_id}")
async def get_user_referrals(
    user_id: int,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Get all users referred by a specific user"""
    try:
        # See note in get_referral_stats: verify_token() returns the JWT
        # payload, not a User. Resolve the User ourselves.
        try:
            payload = jwt.decode(
                credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM]
            )
            uid = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        except (jwt.PyJWTError, ValueError, TypeError):
            raise HTTPException(status_code=401, detail="Invalid token")
        if uid is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        user = db.query(User).filter(User.id == uid).first()
        if not user:
            raise HTTPException(status_code=401, detail="User not found")
        
        # Check if user is admin or the user themselves
        if not _user_is_admin(user) and user.id != user_id:
            raise HTTPException(status_code=403, detail="Access denied")
        
        # Get the user's referral code
        target_user = db.query(User).filter(User.id == user_id).first()
        if not target_user:
            raise HTTPException(status_code=404, detail="User not found")
        
        if not target_user.referral_code:
            # Generate one if missing
            new_code = generate_referral_code()
            while db.query(User).filter(User.referral_code == new_code).first():
                new_code = generate_referral_code()
            target_user.referral_code = new_code
            db.add(target_user)
            db.commit()
        
        # Get all users referred by this code
        referred_users = db.query(User).filter(User.referred_by_code == target_user.referral_code).all()
        
        return {
            "success": True,
            "referral_code": target_user.referral_code,
            "referred_users": [
                {
                    "id": u.id,
                    "name": u.name,
                    "email": u.email,
                    "role": u.role.value,
                    "created_at": u.created_at.isoformat() if u.created_at else None
                }
                for u in referred_users
            ],
            "total_referrals": len(referred_users)
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/user/referral-code")
async def get_my_referral_code(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Get current user's referral code"""
    try:
        # See note in get_referral_stats: verify_token() returns the JWT
        # payload, not a User. Resolve the User ourselves.
        try:
            payload = jwt.decode(
                credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM]
            )
            uid = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        except (jwt.PyJWTError, ValueError, TypeError):
            raise HTTPException(status_code=401, detail="Invalid token")
        if uid is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        user = db.query(User).filter(User.id == uid).first()
        if not user:
            raise HTTPException(status_code=401, detail="User not found")
        
        # Generate referral code if user doesn't have one
        if not user.referral_code:
            new_code = generate_referral_code()
            while db.query(User).filter(User.referral_code == new_code).first():
                new_code = generate_referral_code()
            
            user.referral_code = new_code
            db.add(user)
            db.commit()
            db.refresh(user)
        
        return {
            "success": True,
            "referral_code": user.referral_code,
            "referral_link": f"https://foodmaps.com/register?ref={user.referral_code}"
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ============================================
# MESSAGING ENDPOINTS
# ============================================

@app.post("/api/messages/send")
async def send_message(request: Request, credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Send a message to admin or reply as admin"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        body = await request.json()
        content = body.get('content', '').strip()
        conversation_id = body.get('conversation_id')
        
        if not content:
            raise HTTPException(status_code=400, detail="Message content required")
        
        # If no conversation_id provided, create one based on user_id
        if not conversation_id:
            conversation_id = f"user_{user_id}"
        
        is_from_admin = _user_is_admin(user)
        
        message = Message(
            sender_id=user_id,
            conversation_id=conversation_id,
            content=content,
            is_from_admin=is_from_admin,
            is_read=False,
            created_at=datetime.utcnow()
        )
        
        db.add(message)
        db.commit()
        db.refresh(message)
        
        return {
            "success": True,
            "message": {
                "id": message.id,
                "sender_id": message.sender_id,
                "sender_name": user.name,
                "conversation_id": message.conversation_id,
                "content": message.content,
                "is_from_admin": message.is_from_admin,
                "is_read": message.is_read,
                "created_at": message.created_at.isoformat()
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/messages/conversations")
async def get_conversations(credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Get all conversations (admin only) or user's conversation"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        if _user_is_admin(user):
            # Admin sees all conversations
            conversations = db.query(Message.conversation_id).distinct().all()
            conversation_list = []
            
            for (conv_id,) in conversations:
                # Get latest message and unread count for each conversation
                latest_msg = db.query(Message).filter(
                    Message.conversation_id == conv_id
                ).order_by(Message.created_at.desc()).first()
                
                unread_count = db.query(Message).filter(
                    Message.conversation_id == conv_id,
                    Message.is_from_admin == False,
                    Message.is_read == False
                ).count()
                
                # Get user info from conversation_id
                user_id_from_conv = conv_id.replace("user_", "")
                conv_user = db.query(User).filter(User.id == int(user_id_from_conv)).first() if user_id_from_conv.isdigit() else None
                
                conversation_list.append({
                    "conversation_id": conv_id,
                    "user_name": conv_user.name if conv_user else "Unknown",
                    "user_id": conv_user.id if conv_user else None,
                    "latest_message": latest_msg.content if latest_msg else "",
                    "latest_message_time": latest_msg.created_at.isoformat() if latest_msg else None,
                    "unread_count": unread_count,
                    "is_from_admin": latest_msg.is_from_admin if latest_msg else False
                })
            
            # Sort by latest message time
            conversation_list.sort(key=lambda x: x['latest_message_time'] or '', reverse=True)
            return conversation_list
        else:
            # Regular user sees only their conversation
            conversation_id = f"user_{user_id}"
            messages = db.query(Message).filter(
                Message.conversation_id == conversation_id
            ).order_by(Message.created_at.desc()).limit(1).all()
            
            if messages:
                latest_msg = messages[0]
                unread_count = db.query(Message).filter(
                    Message.conversation_id == conversation_id,
                    Message.is_from_admin == True,
                    Message.is_read == False
                ).count()
                
                return [{
                    "conversation_id": conversation_id,
                    "user_name": "Admin Support",
                    "latest_message": latest_msg.content,
                    "latest_message_time": latest_msg.created_at.isoformat(),
                    "unread_count": unread_count,
                    "is_from_admin": latest_msg.is_from_admin
                }]
            return []
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/messages/{conversation_id}")
async def get_messages(conversation_id: str, credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Get all messages in a conversation"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Check authorization
        if not _user_is_admin(user) and conversation_id != f"user_{user_id}":
            raise HTTPException(status_code=403, detail="Not authorized")
        
        messages = db.query(Message).filter(
            Message.conversation_id == conversation_id
        ).order_by(Message.created_at.asc()).all()
        
        # Mark messages as read
        if _user_is_admin(user):
            # Admin reading user messages
            for msg in messages:
                if not msg.is_from_admin and not msg.is_read:
                    msg.is_read = True
        else:
            # User reading admin messages
            for msg in messages:
                if msg.is_from_admin and not msg.is_read:
                    msg.is_read = True
        
        db.commit()
        
        result = []
        for msg in messages:
            sender = db.query(User).filter(User.id == msg.sender_id).first()
            result.append({
                "id": msg.id,
                "sender_id": msg.sender_id,
                "sender_name": sender.name if sender else "Unknown",
                "content": msg.content,
                "is_from_admin": msg.is_from_admin,
                "is_read": msg.is_read,
                "created_at": msg.created_at.isoformat()
            })
        
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ============================================
# DONATION SCHEDULE & REMINDER ENDPOINTS
# ============================================

@app.post("/api/schedules/donations")
async def create_donation_schedule(request: Request, credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Create a recurring donation schedule"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user or user.role != UserRole.DONOR:
            raise HTTPException(status_code=403, detail="Only donors can create donation schedules")
        
        body = await request.json()
        
        # Calculate next donation date based on frequency
        next_date = calculate_next_donation_date(
            body.get('frequency'),
            body.get('day_of_week'),
            body.get('day_of_month'),
            body.get('time_of_day', '09:00'),
            body.get('custom_interval_days')
        )
        
        schedule = DonationSchedule(
            user_id=user_id,
            title=body.get('title'),
            description=body.get('description'),
            category=FoodCategory[body.get('category').upper()],
            estimated_quantity=float(body.get('estimated_quantity', 0)),
            unit=body.get('unit', 'items'),
            perishability=PerishabilityLevel[body.get('perishability', 'MEDIUM').upper()] if body.get('perishability') else None,
            frequency=RecurrenceFrequency[body.get('frequency').upper()],
            day_of_week=body.get('day_of_week'),
            day_of_month=body.get('day_of_month'),
            time_of_day=body.get('time_of_day', '09:00'),
            custom_interval_days=body.get('custom_interval_days'),
            start_date=datetime.fromisoformat(body.get('start_date')) if body.get('start_date') else datetime.utcnow(),
            end_date=datetime.fromisoformat(body.get('end_date')) if body.get('end_date') else None,
            next_donation_date=next_date,
            send_reminders=body.get('send_reminders', True),
            reminder_hours_before=body.get('reminder_hours_before', 24)
        )
        
        db.add(schedule)
        db.commit()
        db.refresh(schedule)
        
        # Create first reminder if enabled
        if schedule.send_reminders:
            create_reminder_for_schedule(db, schedule)
        
        return {
            "id": schedule.id,
            "title": schedule.title,
            "frequency": schedule.frequency.value,
            "next_donation_date": schedule.next_donation_date.isoformat(),
            "is_active": schedule.is_active
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/schedules/donations")
async def get_donation_schedules(credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Get all donation schedules for the current user"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        schedules = db.query(DonationSchedule).filter(DonationSchedule.user_id == user_id).order_by(DonationSchedule.next_donation_date).all()
        
        result = []
        for schedule in schedules:
            result.append({
                "id": schedule.id,
                "title": schedule.title,
                "description": schedule.description,
                "category": schedule.category.value,
                "estimated_quantity": schedule.estimated_quantity,
                "unit": schedule.unit,
                "perishability": schedule.perishability.value if schedule.perishability else None,
                "frequency": schedule.frequency.value,
                "day_of_week": schedule.day_of_week,
                "day_of_month": schedule.day_of_month,
                "time_of_day": schedule.time_of_day,
                "next_donation_date": schedule.next_donation_date.isoformat() if schedule.next_donation_date else None,
                "last_donation_date": schedule.last_donation_date.isoformat() if schedule.last_donation_date else None,
                "is_active": schedule.is_active,
                "send_reminders": schedule.send_reminders,
                "reminder_hours_before": schedule.reminder_hours_before,
                "created_at": schedule.created_at.isoformat()
            })
        
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.put("/api/schedules/donations/{schedule_id}")
async def update_donation_schedule(schedule_id: int, request: Request, credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Update a donation schedule"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        schedule = db.query(DonationSchedule).filter(DonationSchedule.id == schedule_id, DonationSchedule.user_id == user_id).first()
        if not schedule:
            raise HTTPException(status_code=404, detail="Schedule not found")
        
        body = await request.json()
        
        # Update fields
        if 'title' in body:
            schedule.title = body['title']
        if 'description' in body:
            schedule.description = body['description']
        if 'category' in body:
            schedule.category = FoodCategory[body['category'].upper()]
        if 'estimated_quantity' in body:
            schedule.estimated_quantity = float(body['estimated_quantity'])
        if 'unit' in body:
            schedule.unit = body['unit']
        if 'is_active' in body:
            schedule.is_active = body['is_active']
        if 'send_reminders' in body:
            schedule.send_reminders = body['send_reminders']
        if 'reminder_hours_before' in body:
            schedule.reminder_hours_before = body['reminder_hours_before']
        
        # Recalculate next donation date if frequency changed
        if any(key in body for key in ['frequency', 'day_of_week', 'day_of_month', 'time_of_day', 'custom_interval_days']):
            if 'frequency' in body:
                schedule.frequency = RecurrenceFrequency[body['frequency'].upper()]
            if 'day_of_week' in body:
                schedule.day_of_week = body['day_of_week']
            if 'day_of_month' in body:
                schedule.day_of_month = body['day_of_month']
            if 'time_of_day' in body:
                schedule.time_of_day = body['time_of_day']
            if 'custom_interval_days' in body:
                schedule.custom_interval_days = body['custom_interval_days']
            
            schedule.next_donation_date = calculate_next_donation_date(
                schedule.frequency.value,
                schedule.day_of_week,
                schedule.day_of_month,
                schedule.time_of_day,
                schedule.custom_interval_days
            )
        
        db.commit()
        db.refresh(schedule)
        
        return {"success": True, "schedule": {"id": schedule.id, "next_donation_date": schedule.next_donation_date.isoformat()}}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/schedules/donations/{schedule_id}")
async def delete_donation_schedule(schedule_id: int, credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Delete a donation schedule"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        schedule = db.query(DonationSchedule).filter(DonationSchedule.id == schedule_id, DonationSchedule.user_id == user_id).first()
        if not schedule:
            raise HTTPException(status_code=404, detail="Schedule not found")
        
        db.delete(schedule)
        db.commit()
        
        return {"success": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/reminders")
async def get_reminders(credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Get all pending reminders for the current user"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        reminders = db.query(DonationReminder).filter(
            DonationReminder.user_id == user_id,
            DonationReminder.status.in_([ReminderStatus.PENDING, ReminderStatus.SENT])
        ).order_by(DonationReminder.scheduled_for).all()
        
        result = []
        for reminder in reminders:
            result.append({
                "id": reminder.id,
                "schedule_id": reminder.schedule_id,
                "title": reminder.title,
                "message": reminder.message,
                "scheduled_for": reminder.scheduled_for.isoformat(),
                "donation_date": reminder.donation_date.isoformat(),
                "status": reminder.status.value,
                "sent_at": reminder.sent_at.isoformat() if reminder.sent_at else None
            })
        
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/reminders/{reminder_id}/dismiss")
async def dismiss_reminder(reminder_id: int, credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Dismiss a reminder"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        reminder = db.query(DonationReminder).filter(DonationReminder.id == reminder_id, DonationReminder.user_id == user_id).first()
        if not reminder:
            raise HTTPException(status_code=404, detail="Reminder not found")
        
        reminder.status = ReminderStatus.DISMISSED
        reminder.dismissed_at = datetime.utcnow()
        db.commit()
        
        return {"success": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/reminders/{reminder_id}/complete")
async def complete_reminder(reminder_id: int, credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Mark a reminder as completed and update the schedule"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub")) if payload and payload.get("sub") is not None else None
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        reminder = db.query(DonationReminder).filter(DonationReminder.id == reminder_id, DonationReminder.user_id == user_id).first()
        if not reminder:
            raise HTTPException(status_code=404, detail="Reminder not found")
        
        reminder.status = ReminderStatus.COMPLETED
        reminder.completed_at = datetime.utcnow()
        
        # Update schedule's last donation date and calculate next
        schedule = db.query(DonationSchedule).filter(DonationSchedule.id == reminder.schedule_id).first()
        if schedule:
            schedule.last_donation_date = reminder.donation_date
            schedule.next_donation_date = calculate_next_donation_date(
                schedule.frequency.value,
                schedule.day_of_week,
                schedule.day_of_month,
                schedule.time_of_day,
                schedule.custom_interval_days,
                from_date=reminder.donation_date
            )
            
            # Create next reminder
            if schedule.send_reminders and schedule.is_active:
                create_reminder_for_schedule(db, schedule)
        
        db.commit()
        
        return {"success": True, "next_donation_date": schedule.next_donation_date.isoformat() if schedule else None}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# Helper functions for schedule calculations
def calculate_next_donation_date(frequency, day_of_week=None, day_of_month=None, time_of_day='09:00', custom_interval_days=None, from_date=None):
    """Calculate the next donation date based on frequency"""
    base_date = from_date if from_date else datetime.utcnow()
    hour, minute = map(int, time_of_day.split(':'))
    
    if frequency == 'daily' or frequency == RecurrenceFrequency.DAILY.value:
        next_date = base_date + timedelta(days=1)
    elif frequency == 'weekly' or frequency == RecurrenceFrequency.WEEKLY.value:
        # Calculate days until next occurrence
        current_day = base_date.weekday()
        if day_of_week is None:
            day_of_week = current_day
        
        days_ahead = day_of_week - current_day
        # If we're on the same day or past it, schedule for next week
        if days_ahead <= 0:
            days_ahead += 7
        next_date = base_date + timedelta(days=days_ahead)
    elif frequency == 'biweekly' or frequency == RecurrenceFrequency.BIWEEKLY.value:
        # Calculate days until next occurrence (2 weeks)
        current_day = base_date.weekday()
        if day_of_week is None:
            day_of_week = current_day
        
        days_ahead = day_of_week - current_day
        # If we're on the same day or past it, schedule for 2 weeks from now
        if days_ahead <= 0:
            days_ahead += 14
        next_date = base_date + timedelta(days=days_ahead)
    elif frequency == 'monthly' or frequency == RecurrenceFrequency.MONTHLY.value:
        # Handle month boundaries and invalid days
        target_day = day_of_month if day_of_month else 1
        
        # Start with next month
        if base_date.month == 12:
            next_month = 1
            next_year = base_date.year + 1
        else:
            next_month = base_date.month + 1
            next_year = base_date.year
        
        # Handle days that don't exist in target month (e.g., Feb 30)
        max_day_in_month = 31
        if next_month in [4, 6, 9, 11]:
            max_day_in_month = 30
        elif next_month == 2:
            # Check for leap year
            is_leap = (next_year % 4 == 0 and next_year % 100 != 0) or (next_year % 400 == 0)
            max_day_in_month = 29 if is_leap else 28
        
        safe_day = min(target_day, max_day_in_month)
        next_date = base_date.replace(year=next_year, month=next_month, day=safe_day)
        
        # If we somehow ended up in the past, move to next month
        if next_date <= base_date:
            if next_date.month == 12:
                next_date = next_date.replace(year=next_date.year + 1, month=1, day=safe_day)
            else:
                next_month = next_date.month + 1
                # Recalculate safe day for the new month
                if next_month in [4, 6, 9, 11]:
                    max_day_in_month = 30
                elif next_month == 2:
                    is_leap = (next_date.year % 4 == 0 and next_date.year % 100 != 0) or (next_date.year % 400 == 0)
                    max_day_in_month = 29 if is_leap else 28
                else:
                    max_day_in_month = 31
                safe_day = min(target_day, max_day_in_month)
                next_date = next_date.replace(month=next_month, day=safe_day)
    elif frequency == 'custom' or frequency == RecurrenceFrequency.CUSTOM.value:
        interval = custom_interval_days or 7
        next_date = base_date + timedelta(days=interval)
    else:
        # Default to weekly
        next_date = base_date + timedelta(days=7)
    
    return next_date.replace(hour=hour, minute=minute, second=0, microsecond=0)

def create_reminder_for_schedule(db: Session, schedule: DonationSchedule):
    """Create a reminder for an upcoming donation"""
    if not schedule.next_donation_date or not schedule.send_reminders:
        return
    
    scheduled_for = schedule.next_donation_date - timedelta(hours=schedule.reminder_hours_before)
    
    # Don't create reminder if it's in the past
    if scheduled_for < datetime.utcnow():
        return
    
    reminder = DonationReminder(
        schedule_id=schedule.id,
        user_id=schedule.user_id,
        title=f"Donation Reminder: {schedule.title}",
        message=f"You have a scheduled donation of {schedule.estimated_quantity} {schedule.unit} of {schedule.category.value} coming up.",
        scheduled_for=scheduled_for,
        donation_date=schedule.next_donation_date
    )
    
    db.add(reminder)
    db.commit()


# -----------------------------
# Newsletter Subscriptions
# -----------------------------

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@app.post("/api/newsletter/subscribe")
async def newsletter_subscribe(request: Request, db: Session = Depends(get_db)):
    """Public newsletter signup. Dedupes by email (case-insensitive)."""
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    email = str(data.get("email") or "").strip().lower()
    if not email or not _EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")

    first_name = (str(data.get("first_name") or data.get("firstName") or "").strip() or None)
    last_name = (str(data.get("last_name") or data.get("lastName") or "").strip() or None)
    source = (str(data.get("source") or "website").strip() or "website")[:100]
    if first_name:
        first_name = first_name[:100]
    if last_name:
        last_name = last_name[:100]

    existing = db.query(NewsletterSubscription).filter(
        NewsletterSubscription.email == email
    ).first()

    if existing:
        existing.is_active = True
        if first_name:
            existing.first_name = first_name
        if last_name:
            existing.last_name = last_name
        if source:
            existing.source = source
        existing.updated_at = datetime.utcnow()
        db.commit()
        return {
            "success": True,
            "message": "You're already on the list — we've kept your subscription active.",
            "already_subscribed": True,
        }

    row = NewsletterSubscription(
        email=email,
        first_name=first_name,
        last_name=last_name,
        source=source,
        is_active=True,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {
        "success": True,
        "message": "Thanks for subscribing! You'll hear from us soon.",
        "already_subscribed": False,
        "id": row.id,
    }


@app.get("/api/newsletter/subscribers")
async def list_newsletter_subscribers(
    active_only: bool = True,
    limit: int = 500,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """List newsletter subscribers (admin only)."""
    limit = max(1, min(int(limit or 500), 2000))
    query = db.query(NewsletterSubscription)
    if active_only:
        query = query.filter(NewsletterSubscription.is_active == True)  # noqa: E712
    total = query.count()
    rows = query.order_by(NewsletterSubscription.created_at.desc()).limit(limit).all()
    return {
        "total": total,
        "subscribers": [
            {
                "id": r.id,
                "email": r.email,
                "first_name": r.first_name,
                "last_name": r.last_name,
                "source": r.source,
                "is_active": bool(r.is_active),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
    }


@app.delete("/api/newsletter/subscribers/{subscriber_id}")
async def deactivate_newsletter_subscriber(
    subscriber_id: int,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """Soft-unsubscribe a newsletter email (admin only)."""
    row = db.query(NewsletterSubscription).filter(
        NewsletterSubscription.id == subscriber_id
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Subscriber not found")
    row.is_active = False
    row.updated_at = datetime.utcnow()
    db.commit()
    return {"success": True, "message": "Subscriber deactivated"}


# -----------------------------
# Volunteer signups
# -----------------------------

VOLUNTEER_HELP = {
    "verify_listings": "Verify food listings",
    "delivery_driver": "Home delivery driver",
    "outreach": "Community outreach",
    "data_entry": "Data entry & site updates",
    "translation": "Translation",
    "events": "Events & tabling",
}
VOLUNTEER_AVAILABILITY = {
    "weekday_mornings": "Weekday mornings",
    "weekday_afternoons": "Weekday afternoons",
    "evenings": "Evenings",
    "weekends": "Weekends",
}
VOLUNTEER_CITIES = {
    "Alameda",
    "Oakland",
    "Berkeley",
    "San Leandro",
    "Hayward",
    "Fremont",
    "Other East Bay",
    "Outside the East Bay",
}
VOLUNTEER_CAR = {"Yes", "No", "Sometimes"}


def _volunteer_choices(raw, allowed: dict, label: str) -> list:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HTTPException(status_code=400, detail=f"Choose {label} from the list.")
    cleaned = []
    for item in raw:
        value = str(item or "").strip()
        if not value:
            continue
        if value not in allowed:
            raise HTTPException(status_code=400, detail=f"Choose {label} from the list.")
        if value not in cleaned:
            cleaned.append(value)
    return cleaned


def _notify_volunteer_admins(db: Session, fields: dict) -> None:
    admins = db.query(User).filter(
        or_(User.is_admin.is_(True), User.role == UserRole.ADMIN)
    ).all()
    seen = set()
    for admin in admins:
        address = (admin.email or "").strip()
        key = address.lower()
        if not address or key in seen:
            continue
        seen.add(key)
        try:
            send_volunteer_signup_email(address, fields)
        except Exception as exc:
            print(f"Volunteer signup email failed for {address}: {exc}")


@app.post("/api/volunteer-signups")
async def create_volunteer_signup(request: Request, db: Session = Depends(get_db)):
    """Public volunteer form. Saves the signup, then emails admins."""
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    full_name = str(data.get("full_name") or "").strip()
    email = str(data.get("email") or "").strip().lower()
    if not full_name:
        raise HTTPException(status_code=400, detail="Please enter your full name.")
    if not email or not _EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")

    phone = str(data.get("phone") or "").strip()[:50] or None
    languages = str(data.get("languages") or "").strip()[:255] or None
    notes = str(data.get("notes") or "").strip()[:4000] or None
    city = str(data.get("city") or "").strip() or None
    has_car = str(data.get("has_car") or "").strip() or None
    if city and city not in VOLUNTEER_CITIES:
        raise HTTPException(status_code=400, detail="Please choose a city from the list.")
    if has_car and has_car not in VOLUNTEER_CAR:
        raise HTTPException(status_code=400, detail="Please choose whether you have a car.")

    help_ids = _volunteer_choices(data.get("help"), VOLUNTEER_HELP, "a way to help")
    if not help_ids:
        raise HTTPException(status_code=400, detail="Choose at least one way you'd like to help.")
    availability_ids = _volunteer_choices(
        data.get("availability"), VOLUNTEER_AVAILABILITY, "your availability"
    )

    row = VolunteerSignup(
        full_name=full_name[:255],
        email=email[:255],
        phone=phone,
        city=city,
        languages=languages,
        help_choices=json.dumps(help_ids),
        availability=json.dumps(availability_ids),
        has_car=has_car,
        notes=notes,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    _notify_volunteer_admins(db, {
        "full_name": row.full_name,
        "email": row.email,
        "phone": row.phone or "",
        "city": row.city or "",
        "languages": row.languages or "",
        "help": ", ".join(VOLUNTEER_HELP[item] for item in help_ids),
        "availability": ", ".join(VOLUNTEER_AVAILABILITY[item] for item in availability_ids),
        "has_car": row.has_car or "",
        "notes": row.notes or "",
    })
    return {
        "success": True,
        "message": "Thanks for signing up to volunteer.",
        "id": row.id,
    }


# -----------------------------
# Contact messages
# -----------------------------

CONTACT_TOPICS = {
    "story": "Share a local story",
    "question": "General question",
    "partner": "Partner with us",
    "listing": "Update a food listing",
    "other": "Something else",
}


def _notify_contact_admins(db: Session, fields: dict) -> None:
    admins = db.query(User).filter(
        or_(User.is_admin.is_(True), User.role == UserRole.ADMIN)
    ).all()
    seen = set()
    for admin in admins:
        address = (admin.email or "").strip()
        key = address.lower()
        if not address or key in seen:
            continue
        seen.add(key)
        try:
            send_contact_message_email(address, fields)
        except Exception as exc:
            print(f"Contact message email failed for {address}: {exc}")


@app.post("/api/contact-messages")
async def create_contact_message(request: Request, db: Session = Depends(get_db)):
    """Public contact form. Saves the message, then emails admins."""
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    full_name = str(data.get("full_name") or "").strip()
    email = str(data.get("email") or "").strip().lower()
    message = str(data.get("message") or "").strip()
    topic = str(data.get("topic") or "").strip()
    if not full_name:
        raise HTTPException(status_code=400, detail="Please enter your full name.")
    if not email or not _EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")
    if topic not in CONTACT_TOPICS:
        raise HTTPException(status_code=400, detail="Please choose a topic from the list.")
    if not message:
        raise HTTPException(status_code=400, detail="Please write a message.")

    city = str(data.get("city") or "").strip() or None
    if city and city not in VOLUNTEER_CITIES:
        raise HTTPException(status_code=400, detail="Please choose a city from the list.")

    row = ContactMessage(
        full_name=full_name[:255],
        email=email[:255],
        phone=str(data.get("phone") or "").strip()[:50] or None,
        city=city,
        topic=topic,
        message=message[:8000],
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    _notify_contact_admins(db, {
        "full_name": row.full_name,
        "email": row.email,
        "phone": row.phone or "",
        "city": row.city or "",
        "topic": CONTACT_TOPICS[topic],
        "message": row.message,
    })
    return {
        "success": True,
        "message": "Thanks for reaching out.",
        "id": row.id,
    }


# -----------------------------
# Impact Data Entry (admin)
# -----------------------------
# Port of DoGoods /admin/impact. Organization rows log food saved / donated
# by a partner; community rows log families and school staff helped and food
# given at a distribution center. Totals are aggregated on read
# (/api/admin/impact/summary) instead of DoGoods' "Sync Metrics" copy step.

# Organizations offered in the entry form before any have been used here
# (DoGoods utils/organizations.js). Names already entered are added on top.
DEFAULT_IMPACT_ORGANIZATIONS = (
    "The Cheese Board Collective",
    "Alameda County Community Food Bank",
    "Semifreddi's",
    "Alameda Food Bank",
    "Community Kitchen",
    "Berkeley Pizza Collective",
    "Food Shift",
    "Food Recovery",
)

_IMPACT_ORG_FIELDS = {"organization", "food_saved_from_waste_lb", "food_donated_lb"}
_IMPACT_COMMUNITY_FIELDS = {"community_id", "families_helped", "school_staff_helped", "food_given_lb"}


def _impact_entry_dict(row: ImpactEntry) -> dict:
    return {
        "id": row.id,
        "date": row.date.isoformat() if row.date else None,
        "kind": "organization" if row.organization else "community",
        "organization": row.organization,
        "food_saved_from_waste_lb": row.food_saved_from_waste_lb or 0,
        "food_donated_lb": row.food_donated_lb or 0,
        "community_id": row.community_id,
        "community_name": row.community_name,
        "families_helped": row.families_helped or 0,
        "school_staff_helped": row.school_staff_helped or 0,
        "food_given_lb": row.food_given_lb or 0,
        "notes": row.notes,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _impact_community_or_400(db: Session, community_id: int) -> DistributionCenter:
    center = db.query(DistributionCenter).filter(DistributionCenter.id == community_id).first()
    if center is None:
        raise HTTPException(status_code=400, detail="Unknown community")
    return center


def _impact_date_range(start: Optional[str], end: Optional[str]):
    def parse(value, name):
        if not value:
            return None
        try:
            return datetime.strptime(value, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(status_code=400, detail=f"{name} must be YYYY-MM-DD")
    return parse(start, "start"), parse(end, "end")


@app.get("/api/admin/impact")
async def list_impact_entries(
    start: Optional[str] = Query(None),
    end: Optional[str] = Query(None),
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """All impact entries, newest first; optional inclusive date range."""
    start_d, end_d = _impact_date_range(start, end)
    query = db.query(ImpactEntry)
    if start_d:
        query = query.filter(ImpactEntry.date >= start_d)
    if end_d:
        query = query.filter(ImpactEntry.date <= end_d)
    rows = query.order_by(ImpactEntry.date.desc(), ImpactEntry.id.desc()).all()
    return {
        "entries": [_impact_entry_dict(r) for r in rows],
        "total": db.query(func.count(ImpactEntry.id)).scalar() or 0,
    }


@app.get("/api/admin/impact/options")
async def impact_entry_options(
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """Choices for the entry form: active communities and known organizations."""
    centers = (
        db.query(DistributionCenter.id, DistributionCenter.name)
        .filter(DistributionCenter.is_active == True)  # noqa: E712
        .order_by(DistributionCenter.name.asc())
        .all()
    )
    used = [
        name for (name,) in db.query(ImpactEntry.organization)
        .filter(ImpactEntry.organization.isnot(None)).distinct().all()
        if name
    ]
    seen, organizations = set(), []
    for name in [*DEFAULT_IMPACT_ORGANIZATIONS, *used]:
        if name.lower() not in seen:
            seen.add(name.lower())
            organizations.append(name)
    return {
        "communities": [{"id": c.id, "name": c.name} for c in centers if c.name],
        "organizations": sorted(organizations, key=str.lower),
    }


@app.post("/api/admin/impact")
async def create_impact_entry(
    payload: ImpactEntryCreate,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    data = payload.model_dump()
    if payload.organization:
        # Organization rows carry no community metrics, and vice versa.
        for field in _IMPACT_COMMUNITY_FIELDS:
            data.pop(field, None)
        row = ImpactEntry(**data, created_by=admin_user.id)
    else:
        center = _impact_community_or_400(db, payload.community_id)
        for field in _IMPACT_ORG_FIELDS:
            data.pop(field, None)
        row = ImpactEntry(**data, community_name=center.name, created_by=admin_user.id)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _impact_entry_dict(row)


@app.patch("/api/admin/impact/{entry_id}")
async def update_impact_entry(
    entry_id: int,
    payload: ImpactEntryUpdate,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    row = db.query(ImpactEntry).filter(ImpactEntry.id == entry_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Impact entry not found")
    changes = payload.model_dump(exclude_unset=True)
    is_org = bool(row.organization)
    wrong_kind = changes.keys() & (_IMPACT_COMMUNITY_FIELDS if is_org else _IMPACT_ORG_FIELDS)
    if wrong_kind:
        raise HTTPException(
            status_code=400,
            detail=f"{'Organization' if is_org else 'Community'} entries have no {sorted(wrong_kind)[0]} field",
        )
    for field in ("date", "organization", "community_id"):
        if field in changes and changes[field] is None:
            raise HTTPException(status_code=400, detail=f"{field} cannot be empty")
    if "community_id" in changes:
        row.community_name = _impact_community_or_400(db, changes["community_id"]).name
    for field, value in changes.items():
        setattr(row, field, value)
    db.commit()
    db.refresh(row)
    return _impact_entry_dict(row)


@app.delete("/api/admin/impact/{entry_id}")
async def delete_impact_entry(
    entry_id: int,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    row = db.query(ImpactEntry).filter(ImpactEntry.id == entry_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Impact entry not found")
    db.delete(row)
    db.commit()
    return {"deleted": entry_id}


@app.get("/api/admin/impact/summary")
async def impact_summary(
    start: Optional[str] = Query(None),
    end: Optional[str] = Query(None),
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db),
):
    """Totals per community, per organization and overall for a date range."""
    start_d, end_d = _impact_date_range(start, end)

    def scoped(query):
        if start_d:
            query = query.filter(ImpactEntry.date >= start_d)
        if end_d:
            query = query.filter(ImpactEntry.date <= end_d)
        return query

    community_rows = scoped(
        db.query(
            ImpactEntry.community_id,
            func.max(ImpactEntry.community_name),
            func.coalesce(func.sum(ImpactEntry.food_given_lb), 0),
            func.coalesce(func.sum(ImpactEntry.families_helped), 0),
            func.coalesce(func.sum(ImpactEntry.school_staff_helped), 0),
            func.count(ImpactEntry.id),
        ).filter(ImpactEntry.community_id.isnot(None))
    ).group_by(ImpactEntry.community_id).all()
    org_rows = scoped(
        db.query(
            ImpactEntry.organization,
            func.coalesce(func.sum(ImpactEntry.food_saved_from_waste_lb), 0),
            func.coalesce(func.sum(ImpactEntry.food_donated_lb), 0),
            func.count(ImpactEntry.id),
        ).filter(ImpactEntry.organization.isnot(None))
    ).group_by(ImpactEntry.organization).all()

    communities = [
        {"community_id": cid, "community_name": name, "food_given_lb": float(food),
         "families_helped": int(fam), "school_staff_helped": int(staff), "entries": n}
        for cid, name, food, fam, staff, n in community_rows
    ]
    organizations = [
        {"organization": org, "food_saved_from_waste_lb": float(saved),
         "food_donated_lb": float(donated), "entries": n}
        for org, saved, donated, n in org_rows
    ]
    communities.sort(key=lambda c: (c["community_name"] or "").lower())
    organizations.sort(key=lambda o: o["organization"].lower())
    return {
        "communities": communities,
        "organizations": organizations,
        "totals": {
            "food_saved_from_waste_lb": sum(o["food_saved_from_waste_lb"] for o in organizations),
            "food_donated_lb": sum(o["food_donated_lb"] for o in organizations),
            "food_given_lb": sum(c["food_given_lb"] for c in communities),
            "families_helped": sum(c["families_helped"] for c in communities),
            "school_staff_helped": sum(c["school_staff_helped"] for c in communities),
        },
    }


# -----------------------------
# Feedback System Endpoints
# -----------------------------

@app.post("/api/feedback/submit")
async def submit_feedback(
    request: Request,
    db: Session = Depends(get_db)
):
    """Submit user feedback, error report, or feature request (auth optional)"""
    try:
        data = await request.json()
        
        # Try to get user if authenticated
        user_id = None
        try:
            auth_header = request.headers.get("Authorization")
            if auth_header and auth_header.startswith("Bearer "):
                token = auth_header.split(" ")[1]
                payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
                user_id = payload.get("sub")
        except:
            pass  # Anonymous feedback is allowed
        
        # Validate feedback type
        feedback_type = data.get("type", "general")
        if feedback_type not in ["bug", "feature_request", "general", "error_report", "improvement"]:
            feedback_type = "general"
        
        # Create feedback record
        feedback = Feedback(
            user_id=user_id,
            type=FeedbackType[feedback_type.upper()],
            subject=data.get("subject", "User Feedback"),
            message=data.get("message", ""),
            url=data.get("url"),
            user_agent=data.get("userAgent"),
            screenshot=data.get("screenshot"),
            error_stack=data.get("errorStack"),
            email=data.get("email"),
            status=FeedbackStatus.NEW
        )
        
        db.add(feedback)
        db.commit()
        db.refresh(feedback)
        
        return {
            "success": True,
            "message": "Thank you for your feedback!",
            "feedback_id": feedback.id
        }
        
    except Exception as e:
        print(f"Error submitting feedback: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/feedback/list")
async def list_feedback(
    status: Optional[str] = None,
    type: Optional[str] = None,
    limit: int = 50,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """List all feedback (admin only)"""
    try:
        # Verify admin
        token = credentials.credentials
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = payload.get("sub")
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user or not _user_is_admin(user):
            raise HTTPException(status_code=403, detail="Admin access required")
        
        # Build query
        query = db.query(Feedback)
        
        if status:
            query = query.filter(Feedback.status == FeedbackStatus[status.upper()])
        
        if type:
            query = query.filter(Feedback.type == FeedbackType[type.upper()])
        
        feedback_list = query.order_by(Feedback.created_at.desc()).limit(limit).all()
        
        return {
            "success": True,
            "feedback": [
                {
                    "id": f.id,
                    "user_id": f.user_id,
                    "type": f.type.value,
                    "subject": f.subject,
                    "message": f.message,
                    "url": f.url,
                    "status": f.status.value,
                    "email": f.email,
                    "created_at": f.created_at.isoformat(),
                    "has_screenshot": bool(f.screenshot),
                    "screenshot": f.screenshot if f.screenshot else None,
                    "has_error_stack": bool(f.error_stack),
                    "error_stack": f.error_stack if f.error_stack else None
                }
                for f in feedback_list
            ]
        }
        
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        print(f"Error listing feedback: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/api/feedback/{feedback_id}/status")
async def update_feedback_status(
    feedback_id: int,
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Update feedback status (admin only)"""
    try:
        # Verify admin
        token = credentials.credentials
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = payload.get("sub")
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user or not _user_is_admin(user):
            raise HTTPException(status_code=403, detail="Admin access required")
        
        data = await request.json()
        new_status = data.get("status")
        admin_notes = data.get("admin_notes")
        
        feedback = db.query(Feedback).filter(Feedback.id == feedback_id).first()
        if not feedback:
            raise HTTPException(status_code=404, detail="Feedback not found")
        
        if new_status:
            feedback.status = FeedbackStatus[new_status.upper()]
        
        if admin_notes:
            feedback.admin_notes = admin_notes
        
        feedback.updated_at = datetime.utcnow()
        db.commit()
        
        return {"success": True, "message": "Feedback updated"}
        
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        print(f"Error updating feedback: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# -----------------------------
# Donor Impact Statistics
# -----------------------------

DASHBOARD_LIST_LIMIT = 10


def _dashboard_user(credentials: HTTPAuthorizationCredentials, db: Session) -> User:
    try:
        return _require_user_from_credentials(credentials, db)
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")


@app.get("/api/user/dashboard")
def get_user_dashboard(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
):
    """The signed-in user's own listings and claims, with their counts."""
    user = _dashboard_user(credentials, db)
    listings = (
        db.query(FoodResource)
        .filter(FoodResource.donor_id == user.id)
        .order_by(FoodResource.created_at.desc(), FoodResource.id.desc())
        .all()
    )
    claims = (
        db.query(FoodResource)
        .filter(
            FoodResource.recipient_id == user.id,
            FoodResource.status.in_(account_stats.CLAIM_STATUSES),
        )
        .order_by(FoodResource.claimed_at.desc(), FoodResource.id.desc())
        .all()
    )
    return {
        "donor": {
            **account_stats.donor_summary(listings),
            "total_listings": len(listings),
            "listings": [
                {**serialize_listing(item), "status": account_stats.listing_status(item)}
                for item in listings[:DASHBOARD_LIST_LIMIT]
            ],
        },
        "recipient": {
            **account_stats.recipient_summary(claims),
            "total_claims": len(claims),
            "claims": [
                {**serialize_listing(item), "claim_status": account_stats.claim_status(item)}
                for item in claims[:DASHBOARD_LIST_LIMIT]
            ],
        },
    }


@app.get("/api/donor/impact")
async def get_donor_impact(
    timeframe: str = "all",
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Get donor's personal impact statistics"""
    user = _dashboard_user(credentials, db)
    try:
        now = datetime.utcnow()
        days = {"week": 7, "month": 30, "year": 365}.get(timeframe)
        start_date = now - timedelta(days=days) if days else None

        every_donation = db.query(FoodResource).filter(FoodResource.donor_id == user.id).all()
        donations = [
            d for d in every_donation
            if start_date is None or (d.created_at and d.created_at >= start_date)
        ]
        claimed_donations = [
            d for d in donations
            if account_stats.status_of(d) in account_stats.CONFIRMED_STATUSES
        ]
        summary = account_stats.donor_summary(donations)

        total_donations = len(donations)
        total_pounds = sum(account_stats.listing_pounds(d) for d in claimed_donations)
        meals_provided = summary["meals_shared"]

        # Estimate people helped (assuming 1 person = 13 meals on average)
        people_helped = max(1, int(meals_provided / 13)) if meals_provided > 0 else 0

        # Calculate impact score (0-100)
        impact_score = min(100, int((
            total_donations * 2 +
            meals_provided * 0.05 +
            people_helped * 0.5 +
            (100 if total_donations >= 50 else 0)
        ) * 0.8))

        # Streak and badges are all-time, whatever timeframe is selected.
        streak_days, longest_streak = account_stats.donation_streaks(
            (d.created_at for d in every_donation), zone()
        )

        recent_donations = sorted(
            claimed_donations,
            key=lambda d: d.claimed_at or d.created_at or datetime.min,
            reverse=True,
        )[:5]
        recent_donations_list = []
        for donation in recent_donations:
            recipient = db.query(User).filter(User.id == donation.recipient_id).first() if donation.recipient_id else None
            recent_donations_list.append({
                "id": donation.id,
                "title": donation.title,
                "qty": donation.qty,
                "unit": donation.unit,
                "claimed_by": recipient.name if recipient else "Anonymous",
                "claimed_at": utc_iso(donation.claimed_at or donation.created_at),
                "meals_provided": account_stats.estimated_meals([donation]),
            })

        return {
            "success": True,
            "stats": {
                "total_donations": total_donations,
                "total_pounds": int(total_pounds),
                "meals_provided": meals_provided,
                "people_helped": people_helped,
                "active_listings": summary["active_listings"],
                "claimed_listings": len(claimed_donations),
                "impact_score": impact_score,
                "streak_days": streak_days,
            },
            "badges": account_stats.earned_badges(every_donation, longest_streak),
            "recent_donations": recent_donations_list
        }

    except Exception as e:
        print(f"Error fetching donor impact: {e}")
        raise HTTPException(status_code=500, detail="Failed to load donor impact")


# =====================================================
# FAVORITES / BOOKMARKS ENDPOINTS
# =====================================================

@app.get("/api/favorites")
async def get_favorites(credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Get all favorite locations for the authenticated user"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        
        favorites = db.query(FavoriteLocation).filter(
            FavoriteLocation.user_id == user_id,
            FavoriteLocation.is_active == True
        ).order_by(FavoriteLocation.visit_count.desc(), FavoriteLocation.created_at.desc()).all()
        
        result = []
        for fav in favorites:
            fav_data = {
                "id": fav.id,
                "name": fav.name,
                "address": fav.address,
                "coords_lat": fav.coords_lat,
                "coords_lng": fav.coords_lng,
                "location_type": fav.location_type,
                "notes": fav.notes,
                "tags": fav.tags,
                "visit_count": fav.visit_count,
                "last_visited": fav.last_visited.isoformat() if fav.last_visited else None,
                "notify_new_listings": fav.notify_new_listings,
                "notification_radius_km": fav.notification_radius_km,
                "created_at": fav.created_at.isoformat(),
                "updated_at": fav.updated_at.isoformat()
            }
            
            # Add donor details if it's a donor favorite
            if fav.location_type == 'donor' and fav.donor_id:
                donor = db.query(User).filter(User.id == fav.donor_id).first()
                if donor:
                    fav_data["donor"] = {
                        "id": donor.id,
                        "name": donor.name,
                        "trust_score": donor.trust_score
                    }
            
            # Add center details if it's a distribution center favorite
            elif fav.location_type == 'distribution_center' and fav.center_id:
                center = db.query(DistributionCenter).filter(DistributionCenter.id == fav.center_id).first()
                if center:
                    fav_data["center"] = {
                        "id": center.id,
                        "name": center.name,
                        "hours": getattr(center, 'hours', None)
                    }
            
            result.append(fav_data)
        
        return result
        
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        print(f"Error fetching favorites: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/favorites")
async def add_favorite(request: Request, credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Add a new favorite location for the authenticated user"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        body = await request.json()

        # Donors cannot favorite their own listings.
        if body.get('location_type') == 'donor':
            donor_id = body.get('donor_id')
            if donor_id is None and body.get('location_id') is not None:
                try:
                    listing_id = int(body.get('location_id'))
                    item = db.query(FoodResource).filter(FoodResource.id == listing_id).first()
                    donor_id = item.donor_id if item else None
                except Exception:
                    donor_id = None

            if donor_id is not None and str(donor_id) == str(user_id):
                raise HTTPException(status_code=400, detail="You cannot favorite your own listing")
        
        # Validate required fields
        if not body.get('name') or not body.get('address'):
            raise HTTPException(status_code=400, detail="Name and address are required")
        
        # Check for duplicates based on location type and reference ID
        existing = None
        if body.get('donor_id'):
            existing = db.query(FavoriteLocation).filter(
                FavoriteLocation.user_id == user_id,
                FavoriteLocation.donor_id == body.get('donor_id'),
                FavoriteLocation.is_active == True
            ).first()
        elif body.get('center_id'):
            existing = db.query(FavoriteLocation).filter(
                FavoriteLocation.user_id == user_id,
                FavoriteLocation.center_id == body.get('center_id'),
                FavoriteLocation.is_active == True
            ).first()
        else:
            # For general locations, check by coordinates proximity (within 50 meters)
            favorites = db.query(FavoriteLocation).filter(
                FavoriteLocation.user_id == user_id,
                FavoriteLocation.location_type == 'general',
                FavoriteLocation.is_active == True
            ).all()
            
            for fav in favorites:
                # Simple distance check (approximate)
                lat_diff = abs(fav.coords_lat - body.get('coords_lat', 0))
                lng_diff = abs(fav.coords_lng - body.get('coords_lng', 0))
                if lat_diff < 0.0005 and lng_diff < 0.0005:  # ~50 meters
                    existing = fav
                    break
        
        if existing:
            return {"success": False, "message": "This location is already in your favorites", "favorite_id": existing.id}
        
        # Create new favorite
        favorite = FavoriteLocation(
            user_id=user_id,
            name=body.get('name'),
            address=body.get('address'),
            coords_lat=body.get('coords_lat'),
            coords_lng=body.get('coords_lng'),
            location_type=body.get('location_type', 'general'),
            donor_id=body.get('donor_id'),
            center_id=body.get('center_id'),
            notes=body.get('notes', ''),
            tags=body.get('tags'),
            notify_new_listings=body.get('notify_new_listings', False),
            notification_radius_km=body.get('notification_radius_km', 5.0),
            created_at=datetime.utcnow()
        )
        
        db.add(favorite)
        db.commit()
        db.refresh(favorite)
        
        return {
            "success": True,
            "message": "Location added to favorites",
            "favorite_id": favorite.id,
            "favorite": {
                "id": favorite.id,
                "name": favorite.name,
                "address": favorite.address,
                "location_type": favorite.location_type
            }
        }
        
    except HTTPException:
        raise
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        print(f"Error adding favorite: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/api/favorites/{favorite_id}")
async def update_favorite(favorite_id: int, request: Request, credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Update a favorite location (notes, tags, notifications)"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        body = await request.json()
        
        favorite = db.query(FavoriteLocation).filter(
            FavoriteLocation.id == favorite_id,
            FavoriteLocation.user_id == user_id
        ).first()
        
        if not favorite:
            raise HTTPException(status_code=404, detail="Favorite not found")
        
        # Update allowed fields
        if 'name' in body:
            favorite.name = body['name']
        if 'notes' in body:
            favorite.notes = body['notes']
        if 'tags' in body:
            favorite.tags = body['tags']
        if 'notify_new_listings' in body:
            favorite.notify_new_listings = body['notify_new_listings']
        if 'notification_radius_km' in body:
            favorite.notification_radius_km = body['notification_radius_km']
        
        favorite.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(favorite)
        
        return {
            "success": True,
            "message": "Favorite updated successfully",
            "favorite": {
                "id": favorite.id,
                "name": favorite.name,
                "notes": favorite.notes,
                "tags": favorite.tags,
                "notify_new_listings": favorite.notify_new_listings
            }
        }
        
    except HTTPException:
        raise
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        print(f"Error updating favorite: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/favorites/{favorite_id}/visit")
async def record_visit(favorite_id: int, credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Record a visit to a favorite location"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        
        favorite = db.query(FavoriteLocation).filter(
            FavoriteLocation.id == favorite_id,
            FavoriteLocation.user_id == user_id
        ).first()
        
        if not favorite:
            raise HTTPException(status_code=404, detail="Favorite not found")
        
        favorite.visit_count += 1
        favorite.last_visited = datetime.utcnow()
        favorite.updated_at = datetime.utcnow()
        
        db.commit()
        
        return {
            "success": True,
            "visit_count": favorite.visit_count,
            "last_visited": favorite.last_visited.isoformat()
        }
        
    except HTTPException:
        raise
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        print(f"Error recording visit: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/api/favorites/{favorite_id}")
async def remove_favorite(favorite_id: int, credentials: HTTPAuthorizationCredentials = Depends(security), db: Session = Depends(get_db)):
    """Remove a favorite location (soft delete)"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        
        favorite = db.query(FavoriteLocation).filter(
            FavoriteLocation.id == favorite_id,
            FavoriteLocation.user_id == user_id
        ).first()
        
        if not favorite:
            raise HTTPException(status_code=404, detail="Favorite not found")
        
        # Soft delete
        favorite.is_active = False
        favorite.updated_at = datetime.utcnow()
        db.commit()
        
        return {"success": True, "message": "Favorite removed"}
        
    except HTTPException:
        raise
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        print(f"Error removing favorite: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# =====================================================
# ADMIN: TRUST BADGE MANAGEMENT
# =====================================================

@app.put("/api/admin/users/{user_id}/trust-badges")
async def update_user_trust_badges(
    user_id: int,
    request: Request,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db)
):
    """Admin endpoint to assign/update trust badges for users"""
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        body = await request.json()
        
        # Update trust badge fields
        if 'verified_by_aglf' in body:
            user.verified_by_aglf = body['verified_by_aglf']
        if 'school_partner' in body:
            user.school_partner = body['school_partner']
        if 'partner_badge' in body:
            user.partner_badge = body['partner_badge']
        if 'partner_since' in body and body['partner_since']:
            user.partner_since = datetime.fromisoformat(body['partner_since'].replace('Z', '+00:00'))
        
        # Set partner_since if becoming a partner for the first time
        if (user.verified_by_aglf or user.school_partner) and not user.partner_since:
            user.partner_since = datetime.utcnow()
        
        db.commit()
        db.refresh(user)
        
        return serialize_user(user)
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error updating trust badges: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/api/admin/centers/{center_id}/trust-badges")
async def update_center_trust_badges(
    center_id: int,
    request: Request,
    admin_user: User = Depends(verify_admin),
    db: Session = Depends(get_db)
):
    """Admin endpoint to assign/update trust badges for distribution centers"""
    try:
        center = db.query(DistributionCenter).filter(DistributionCenter.id == center_id).first()
        if not center:
            raise HTTPException(status_code=404, detail="Center not found")
        
        body = await request.json()
        
        # Update trust badge fields
        if 'verified_by_aglf' in body:
            center.verified_by_aglf = body['verified_by_aglf']
        if 'school_partner' in body:
            center.school_partner = body['school_partner']
        if 'partner_badge' in body:
            center.partner_badge = body['partner_badge']
        if 'partner_since' in body and body['partner_since']:
            center.partner_since = datetime.fromisoformat(body['partner_since'].replace('Z', '+00:00'))
        
        # Set partner_since if becoming a partner for the first time
        if (center.verified_by_aglf or center.school_partner) and not center.partner_since:
            center.partner_since = datetime.utcnow()
        
        # Update last_updated timestamp
        center.last_updated = datetime.utcnow()
        
        db.commit()
        db.refresh(center)
        
        return {
            "id": center.id,
            "name": center.name,
            "verified_by_aglf": center.verified_by_aglf,
            "school_partner": center.school_partner,
            "partner_badge": center.partner_badge,
            "partner_since": center.partner_since.isoformat() if center.partner_since else None,
            "last_updated": center.last_updated.isoformat() if center.last_updated else None
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error updating center trust badges: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/users/{user_id}/activity")
async def update_user_activity(
    user_id: int,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Update user's last_active timestamp (called automatically by frontend)"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        requesting_user_id = int(payload.get("sub"))
        
        # Users can only update their own activity
        if requesting_user_id != user_id:
            raise HTTPException(status_code=403, detail="Cannot update other users' activity")
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        user.last_active = datetime.utcnow()
        db.commit()
        
        return {"success": True, "last_active": user.last_active.isoformat()}
        
    except HTTPException:
        raise
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        print(f"Error updating user activity: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ============================================================================
# SMART NOTIFICATIONS
# ============================================================================

@app.get("/api/notification-preferences")
async def get_notification_preferences(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Get user's notification preferences"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Parse JSON string if needed
        if user.notification_preferences:
            if isinstance(user.notification_preferences, str):
                prefs = json.loads(user.notification_preferences)
            else:
                prefs = user.notification_preferences
        else:
            prefs = {
                "enabled": False,
                "maxDistance": 2,
                "categories": [],
                "dietaryTags": [],
                "favoriteLocations": [],
                "quietHours": {"start": "22:00", "end": "08:00"},
                "maxPerDay": 3,
                "urgencyOnly": False
            }
        
        return prefs
        
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        print(f"Error getting notification preferences: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/api/notification-preferences")
async def update_notification_preferences(
    preferences: dict,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Update user's notification preferences"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Store as JSON string
        user.notification_preferences = json.dumps(preferences)
        db.commit()
        
        return {"success": True, "preferences": preferences}
        
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        db.rollback()
        print(f"Error updating notification preferences: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/notification-behavior")
async def get_notification_behavior(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Get learned behavior data for AI notification filtering"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Parse JSON string if needed
        if user.notification_behavior:
            if isinstance(user.notification_behavior, str):
                behavior = json.loads(user.notification_behavior)
            else:
                behavior = user.notification_behavior
        else:
            behavior = {
                "clickedCategories": {},
                "ignoredCategories": {},
                "clickedTimes": [],
                "preferredDistance": 2,
                "responseRate": 0
            }
        
        return behavior
        
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        print(f"Error getting notification behavior: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/notification-sent")
async def track_notification_sent(
    notification: dict,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Track that a notification was sent (for learning)"""
    try:
        jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])

        # Store notification history
        # In production, you'd want a dedicated notifications table
        # For now, we'll just return success
        
        return {"success": True}
        
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        print(f"Error tracking notification: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/notification-clicked")
async def track_notification_clicked(
    click_data: dict,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Track that a notification was clicked (for AI learning)"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Parse behavior data
        if user.notification_behavior:
            if isinstance(user.notification_behavior, str):
                behavior = json.loads(user.notification_behavior)
            else:
                behavior = user.notification_behavior
        else:
            behavior = {
                "clickedCategories": {},
                "ignoredCategories": {},
                "clickedTimes": [],
                "preferredDistance": 2,
                "responseRate": 0
            }
        
        category = click_data.get("category")
        if category:
            behavior["clickedCategories"][category] = behavior["clickedCategories"].get(category, 0) + 1
        
        # Add click time for pattern analysis
        behavior["clickedTimes"].append(click_data.get("clicked_at"))
        
        # Calculate response rate
        total_sent = sum(behavior["clickedCategories"].values()) + sum(behavior["ignoredCategories"].values())
        total_clicked = sum(behavior["clickedCategories"].values())
        if total_sent > 0:
            behavior["responseRate"] = total_clicked / total_sent
        
        # Store as JSON string
        user.notification_behavior = json.dumps(behavior)
        db.commit()
        
        return {"success": True, "behavior": behavior}
        
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        db.rollback()
        print(f"Error tracking notification click: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/listings/recent")
async def get_recent_listings(
    minutes: int = 30,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Get listings created in the last N minutes (for notification checking)"""
    try:
        jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])

        # Calculate time threshold
        time_threshold = datetime.utcnow() - timedelta(minutes=minutes)
        
        # Get recent listings
        listings = db.query(FoodResource).filter(
            FoodResource.created_at >= time_threshold,
            FoodResource.available == True,
            public_listing_clause(),
        ).all()
        
        # Serialize listings
        result = []
        for listing in listings:
            item = serialize_listing(listing)
            
            # Calculate distance (would need user location)
            # For now, use a placeholder
            item["distance"] = 1.5
            
            # Calculate hours until expiry
            if listing.expiration_date:
                hours_left = (listing.expiration_date - datetime.utcnow()).total_seconds() / 3600
                item["hours_until_expiry"] = max(0, hours_left)
            
            result.append(item)
        
        return result
        
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        print(f"Error getting recent listings: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/sms-consent")
async def get_sms_consent(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Get user's SMS consent status and preferences"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Parse notification types
        notification_types = []
        if user.sms_notification_types:
            if isinstance(user.sms_notification_types, str):
                notification_types = json.loads(user.sms_notification_types)
            else:
                notification_types = user.sms_notification_types
        
        return {
            "consent_given": user.sms_consent_given or False,
            "consent_date": user.sms_consent_date.isoformat() if user.sms_consent_date else None,
            "notification_types": notification_types,
            "opt_out_date": user.sms_opt_out_date.isoformat() if user.sms_opt_out_date else None,
            "phone": user.phone,
            "phone_verified": user.phone_verified or False
        }
        
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        print(f"Error getting SMS consent: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/api/sms-consent")
async def update_sms_consent(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    """Update user's SMS consent and notification preferences"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
        
        consent_data = await request.json()
        
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Get client IP for compliance logging
        client_ip = request.client.host
        
        # Update consent status
        consent_given = consent_data.get("consent_given", False)
        notification_types = consent_data.get("notification_types", [])
        
        if consent_given:
            # User is opting IN
            user.sms_consent_given = True
            user.sms_consent_date = datetime.utcnow()
            user.sms_consent_ip = client_ip
            user.sms_opt_out_date = None  # Clear any previous opt-out
            user.sms_notification_types = json.dumps(notification_types)
        else:
            # User is opting OUT
            user.sms_consent_given = False
            user.sms_opt_out_date = datetime.utcnow()
            user.sms_notification_types = json.dumps([])  # Clear notification types
        
        db.commit()
        
        return {
            "success": True,
            "consent_given": user.sms_consent_given,
            "consent_date": user.sms_consent_date.isoformat() if user.sms_consent_date else None,
            "notification_types": notification_types if consent_given else [],
            "message": "SMS preferences updated successfully"
        }
        
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    except Exception as e:
        db.rollback()
        print(f"Error updating SMS consent: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# Stop AI background jobs on shutdown
@app.on_event("shutdown")
async def shutdown_event():
    try:
        await ai_stop_jobs()
    except Exception as _ai_exc:
        print(f"AI shutdown error: {_ai_exc}")

# Mount static files at the end to allow API routes to take precedence
# /uploads serves user-uploaded photos (chat attachments, listing images)
# from a writable directory outside the source tree.
_UPLOADS_DIR = os.path.join(PROJECT_ROOT, "uploads")
os.makedirs(_UPLOADS_DIR, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=_UPLOADS_DIR), name="uploads")
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="root")



