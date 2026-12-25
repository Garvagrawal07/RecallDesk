"""Local salted PBKDF2-HMAC-SHA256 account authentication & offline recovery for RecallDesk."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import os
import re
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from doc_finder.database import DocumentDatabase

PBKDF2_ITERATIONS = 200_000
MIN_PASSWORD_LEN = 6
_LOGIN_ID_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


@dataclass(frozen=True)
class LocalAccountInfo:
    login_id: str
    display_name: str
    credential_version: int
    created_utc: str
    updated_utc: str
    keep_signed_in: bool


@dataclass(frozen=True)
class AccountCreateResult:
    login_id: str
    recovery_key: str
    credential_version: int
    salt_b64: str
    verifier_b64: str
    iterations: int


@dataclass(frozen=True)
class AccountAuthResult:
    ok: bool
    reason: str
    login_id: str = ""
    salt_b64: str = ""
    verifier_b64: str = ""
    iterations: int = PBKDF2_ITERATIONS
    credential_version: int = 0


def normalize_login_id(raw: str) -> str:
    """Validate and normalize a Login ID (lowercase, 3-32 chars [a-z0-9_.-])."""
    cleaned = (raw or "").strip().lower()
    if not _LOGIN_ID_RE.match(cleaned):
        raise ValueError("Login ID must be 3–32 characters using letters, digits, '.', '_' or '-'.")
    return cleaned


def validate_password(password: str) -> str:
    """Ensure password meets minimum length without stripping meaningful trailing spaces unintentionally."""
    pw = str(password or "")
    if len(pw) < MIN_PASSWORD_LEN:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LEN} characters.")
    return pw


def _b64_encode(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _b64_decode(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def _hash_secret(secret: str, salt: bytes, iterations: int = PBKDF2_ITERATIONS) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, iterations)


def _generate_recovery_key() -> str:
    """Generate a human-friendly 16-char unambiguous recovery code: REC-XXXX-XXXX-XXXX-XXXX."""
    groups = [
        "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(4))
        for _ in range(4)
    ]
    return "REC-" + "-".join(groups)


def _normalize_recovery_key(raw: str) -> str:
    cleaned = "".join(ch for ch in (raw or "").strip().upper() if ch.isalnum())
    if cleaned.startswith("REC"):
        cleaned = cleaned[3:]
    if len(cleaned) != 16:
        raise ValueError("Recovery Key must be 16 characters (REC-XXXX-XXXX-XXXX-XXXX).")
    return f"REC-{cleaned[0:4]}-{cleaned[4:8]}-{cleaned[8:12]}-{cleaned[12:16]}"


def _now_utc_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def has_local_account(db: DocumentDatabase) -> bool:
    with db._connect() as conn:
        row = conn.execute("SELECT 1 FROM users LIMIT 1").fetchone()
        return row is not None


def get_active_account(db: DocumentDatabase) -> LocalAccountInfo | None:
    """Return the owner local account if configured."""
    owner = db.get_setting("owner_login_id", "").strip().lower()
    with db._connect() as conn:
        if owner:
            row = conn.execute(
                "SELECT login_id, display_name, credential_version, created_utc, updated_utc FROM users WHERE login_id = ?",
                (owner,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT login_id, display_name, credential_version, created_utc, updated_utc FROM users ORDER BY id ASC LIMIT 1"
            ).fetchone()
    if row is None:
        return None
    keep_signed_in = db.get_setting("keep_signed_in", "1") != "0"
    return LocalAccountInfo(
        login_id=str(row["login_id"]),
        display_name=str(row["display_name"] or row["login_id"]),
        credential_version=int(row["credential_version"]),
        created_utc=str(row["created_utc"]),
        updated_utc=str(row["updated_utc"]),
        keep_signed_in=keep_signed_in,
    )


def should_prompt_login_on_launch(db: DocumentDatabase) -> tuple[bool, bool]:
    """Return (needs_signup, needs_signin) for GUI startup gate."""
    acc = get_active_account(db)
    if acc is None:
        return True, False
    locked = db.get_setting("session_locked", "0") == "1"
    if not acc.keep_signed_in or locked:
        return False, True
    return False, False


def create_local_account(
    db: DocumentDatabase,
    login_id: str,
    password: str,
    *,
    display_name: str = "",
    keep_signed_in: bool = True,
) -> AccountCreateResult:
    """Create the single personal owner account (or initialize if empty) preserving existing DB items."""
    norm_id = normalize_login_id(login_id)
    pw = validate_password(password)
    salt = os.urandom(16)
    pw_hash = _hash_secret(pw, salt, PBKDF2_ITERATIONS)
    rec_key = _generate_recovery_key()
    rec_salt = os.urandom(16)
    rec_hash = _hash_secret(rec_key, rec_salt, PBKDF2_ITERATIONS)
    now_iso = _now_utc_iso()

    salt_b64 = _b64_encode(salt)
    pw_hash_b64 = _b64_encode(pw_hash)
    rec_salt_b64 = _b64_encode(rec_salt)
    rec_hash_b64 = _b64_encode(rec_hash)

    with db._connect() as conn:
        existing = conn.execute("SELECT id, login_id FROM users LIMIT 1").fetchone()
        if existing is not None:
            raise ValueError(f"An account ('{existing['login_id']}') already exists on this PC.")
        conn.execute(
            """
            INSERT INTO users(
                login_id, display_name, salt_b64, password_hash_b64,
                recovery_salt_b64, recovery_hash_b64, iterations,
                credential_version, created_utc, updated_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                norm_id,
                (display_name or norm_id).strip()[:64],
                salt_b64,
                pw_hash_b64,
                rec_salt_b64,
                rec_hash_b64,
                PBKDF2_ITERATIONS,
                now_iso,
                now_iso,
            ),
        )
    db.set_setting("owner_login_id", norm_id)
    db.set_setting("keep_signed_in", "1" if keep_signed_in else "0")
    db.set_setting("session_locked", "0")
    db.set_setting("bridge_stopped_by_user", "0")
    return AccountCreateResult(
        login_id=norm_id,
        recovery_key=rec_key,
        credential_version=1,
        salt_b64=salt_b64,
        verifier_b64=pw_hash_b64,
        iterations=PBKDF2_ITERATIONS,
    )


def authenticate_local_account(
    db: DocumentDatabase,
    login_id: str,
    password: str,
    *,
    keep_signed_in: bool | None = None,
    unlock_session: bool = True,
) -> AccountAuthResult:
    """Verify credentials in constant time and optionally update session lock/persistence flags."""
    try:
        norm_id = normalize_login_id(login_id)
    except ValueError as exc:
        return AccountAuthResult(False, str(exc))

    with db._connect() as conn:
        row = conn.execute(
            "SELECT login_id, salt_b64, password_hash_b64, iterations, credential_version FROM users WHERE login_id = ?",
            (norm_id,),
        ).fetchone()
    if row is None:
        return AccountAuthResult(False, "Invalid Login ID or password.")

    iters = int(row["iterations"] or PBKDF2_ITERATIONS)
    salt = _b64_decode(str(row["salt_b64"]))
    expected_hash = _b64_decode(str(row["password_hash_b64"]))
    candidate = _hash_secret(str(password or ""), salt, iters)
    if not hmac.compare_digest(candidate, expected_hash):
        return AccountAuthResult(False, "Invalid Login ID or password.")

    if unlock_session:
        if keep_signed_in is not None:
            db.set_setting("keep_signed_in", "1" if keep_signed_in else "0")
        db.set_setting("session_locked", "0")
        db.set_setting("bridge_stopped_by_user", "0")
    return AccountAuthResult(
        ok=True,
        reason="Signed in.",
        login_id=str(row["login_id"]),
        salt_b64=str(row["salt_b64"]),
        verifier_b64=str(row["password_hash_b64"]),
        iterations=iters,
        credential_version=int(row["credential_version"]),
    )


def change_local_password(
    db: DocumentDatabase,
    login_id: str,
    current_password: str,
    new_password: str,
) -> int:
    """Verify current password, rotate salt/hash, bump credential_version, and return new version."""
    auth = authenticate_local_account(db, login_id, current_password, unlock_session=False)
    if not auth.ok:
        raise ValueError("Current password is incorrect.")
    new_pw = validate_password(new_password)
    salt = os.urandom(16)
    new_hash = _hash_secret(new_pw, salt, PBKDF2_ITERATIONS)
    new_ver = auth.credential_version + 1
    now_iso = _now_utc_iso()
    with db._connect() as conn:
        conn.execute(
            """
            UPDATE users
            SET salt_b64 = ?, password_hash_b64 = ?, iterations = ?, credential_version = ?, updated_utc = ?
            WHERE login_id = ?
            """,
            (_b64_encode(salt), _b64_encode(new_hash), PBKDF2_ITERATIONS, new_ver, now_iso, auth.login_id),
        )
    return new_ver


def reset_password_with_recovery_key(
    db: DocumentDatabase,
    login_id: str,
    recovery_key: str,
    new_password: str,
) -> AccountCreateResult:
    """Reset forgotten password offline using the one-time Recovery Key, rotating both password & recovery key."""
    norm_id = normalize_login_id(login_id)
    norm_rec = _normalize_recovery_key(recovery_key)
    new_pw = validate_password(new_password)

    with db._connect() as conn:
        row = conn.execute(
            "SELECT recovery_salt_b64, recovery_hash_b64, iterations, credential_version FROM users WHERE login_id = ?",
            (norm_id,),
        ).fetchone()
    if row is None:
        raise ValueError("Login ID not found on this PC.")

    iters = int(row["iterations"] or PBKDF2_ITERATIONS)
    rec_salt = _b64_decode(str(row["recovery_salt_b64"]))
    expected_rec = _b64_decode(str(row["recovery_hash_b64"]))
    candidate_rec = _hash_secret(norm_rec, rec_salt, iters)
    if not hmac.compare_digest(candidate_rec, expected_rec):
        raise ValueError("Invalid Recovery Key for this Login ID.")

    salt = os.urandom(16)
    pw_hash = _hash_secret(new_pw, salt, PBKDF2_ITERATIONS)
    new_rec = _generate_recovery_key()
    new_rec_salt = os.urandom(16)
    new_rec_hash = _hash_secret(new_rec, new_rec_salt, PBKDF2_ITERATIONS)
    new_ver = int(row["credential_version"]) + 1
    now_iso = _now_utc_iso()

    salt_b64 = _b64_encode(salt)
    pw_hash_b64 = _b64_encode(pw_hash)
    with db._connect() as conn:
        conn.execute(
            """
            UPDATE users
            SET salt_b64 = ?, password_hash_b64 = ?, recovery_salt_b64 = ?, recovery_hash_b64 = ?,
                iterations = ?, credential_version = ?, updated_utc = ?
            WHERE login_id = ?
            """,
            (
                salt_b64,
                pw_hash_b64,
                _b64_encode(new_rec_salt),
                _b64_encode(new_rec_hash),
                PBKDF2_ITERATIONS,
                new_ver,
                now_iso,
                norm_id,
            ),
        )
    db.set_setting("session_locked", "0")
    db.set_setting("bridge_stopped_by_user", "0")
    return AccountCreateResult(
        login_id=norm_id,
        recovery_key=new_rec,
        credential_version=new_ver,
        salt_b64=salt_b64,
        verifier_b64=pw_hash_b64,
        iterations=PBKDF2_ITERATIONS,
    )


def regenerate_recovery_key(db: DocumentDatabase, login_id: str, current_password: str) -> str:
    """Issue a fresh one-time Recovery Key after verifying the current password."""
    auth = authenticate_local_account(db, login_id, current_password, unlock_session=False)
    if not auth.ok:
        raise ValueError("Current password is incorrect.")
    new_rec = _generate_recovery_key()
    rec_salt = os.urandom(16)
    rec_hash = _hash_secret(new_rec, rec_salt, PBKDF2_ITERATIONS)
    now_iso = _now_utc_iso()
    with db._connect() as conn:
        conn.execute(
            "UPDATE users SET recovery_salt_b64 = ?, recovery_hash_b64 = ?, updated_utc = ? WHERE login_id = ?",
            (_b64_encode(rec_salt), _b64_encode(rec_hash), now_iso, auth.login_id),
        )
    return new_rec


def lock_local_session(db: DocumentDatabase) -> None:
    """Lock the UI while preserving 24h background sync daemon."""
    db.set_setting("session_locked", "1")
    db.set_setting("bridge_stopped_by_user", "0")


def sign_out_and_stop_sync(db: DocumentDatabase) -> None:
    """Lock the UI and disable automatic background bridge daemon until next sign-in."""
    db.set_setting("session_locked", "1")
    db.set_setting("keep_signed_in", "0")
    db.set_setting("bridge_stopped_by_user", "1")
