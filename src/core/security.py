import base64
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from cryptography.fernet import Fernet, InvalidToken
import jwt
from passlib.context import CryptContext

from src.core.config import settings
from src.core.exceptions import AuthenticationError

logger = logging.getLogger(__name__)

# Password hashing context using bcrypt
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

ENC_SECRET_PREFIX = "enc:v1:"


def _build_fernet() -> Fernet:
    """Build a Fernet instance from ENCRYPTION_KEY (or deterministically derived from JWT_SECRET_KEY)."""
    raw_key = (settings.ENCRYPTION_KEY or "").strip()
    if raw_key:
        try:
            # Accept a direct 44-char Fernet key when valid
            return Fernet(raw_key.encode("utf-8"))
        except Exception:
            derived = base64.urlsafe_b64encode(hashlib.sha256(raw_key.encode("utf-8")).digest())
            return Fernet(derived)

    # Fallback derivation ensures encryption at rest works immediately without breaking legacy configs
    fallback_seed = f"nvr-soc-fernet-v1:{settings.JWT_SECRET_KEY}".encode("utf-8")
    derived = base64.urlsafe_b64encode(hashlib.sha256(fallback_seed).digest())
    return Fernet(derived)


def is_encrypted_secret(value: Optional[str]) -> bool:
    """Return True if a stored value is already wrapped with our Fernet prefix."""
    return isinstance(value, str) and value.startswith(ENC_SECRET_PREFIX)


def encrypt_secret(value: Optional[str]) -> str:
    """Encrypt a plaintext secret for at-rest database storage (idempotent if already encrypted)."""
    if not value:
        return ""
    if is_encrypted_secret(value):
        return value
    token = _build_fernet().encrypt(value.encode("utf-8")).decode("ascii")
    return f"{ENC_SECRET_PREFIX}{token}"


def decrypt_secret(value: Optional[str]) -> str:
    """Decrypt an at-rest secret, with transparent fallback for legacy plaintext rows."""
    if not value:
        return ""
    if not is_encrypted_secret(value):
        return value
    ciphertext = value[len(ENC_SECRET_PREFIX):].encode("ascii")
    try:
        return _build_fernet().decrypt(ciphertext).decode("utf-8")
    except InvalidToken:
        logger.error("Failed to decrypt stored secret — verify ENCRYPTION_KEY / JWT_SECRET_KEY matches.")
        raise ValueError("Unable to decrypt stored secret with current ENCRYPTION_KEY.")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plain password against the stored bcrypt hash."""
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    """Generate bcrypt password hash."""
    return pwd_context.hash(password)


def create_access_token(
    subject: str,
    role: str,
    expires_delta: Optional[timedelta] = None,
    extra_claims: Optional[Dict[str, Any]] = None,
) -> str:
    """Generate signed JWT access token."""
    now = datetime.now(timezone.utc)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)

    to_encode: Dict[str, Any] = {
        "sub": subject,
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
        "iss": settings.PROJECT_NAME,
    }
    if extra_claims:
        to_encode.update(extra_claims)

    encoded_jwt = jwt.encode(
        to_encode,
        settings.JWT_SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )
    return encoded_jwt


def decode_access_token(token: str) -> Dict[str, Any]:
    """Decode and validate a JWT access token."""
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
        )
        return payload
    except jwt.ExpiredSignatureError:
        raise AuthenticationError("Authentication token has expired.")
    except jwt.InvalidTokenError:
        raise AuthenticationError("Invalid authentication token format or signature.")

