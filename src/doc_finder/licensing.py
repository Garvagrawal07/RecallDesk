"""Ed25519 hardware-bound & time-limited beta license verification for RecallDesk."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from doc_finder.paths import get_user_data_dir

if TYPE_CHECKING:
    from doc_finder.database import DocumentDatabase


DEFAULT_BETA_DAYS = 30
LICENSE_FILENAME = "beta_license.key"
TOKEN_PREFIX = "RDK1"

# Public verify-only Ed25519 key (signing private key stays strictly local in private_keys/)
EMBEDDED_PUBLIC_KEY_B64 = "1IxS1QpJH3HtR3lySCoetzxFW1Hij9C_aqQp57QbgCo"


@dataclass(frozen=True)
class LicensePayload:
    version: int
    device_id: str
    tester_name: str
    issued_at: str
    expires_at: str


@dataclass(frozen=True)
class LicenseStatus:
    valid: bool
    reason: str
    device_id: str
    payload: LicensePayload | None = None


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64u_decode(text: str) -> bytes:
    cleaned = text.strip()
    pad = "=" * (-len(cleaned) % 4)
    return base64.urlsafe_b64decode(cleaned + pad)


def normalize_device_id(raw: str) -> str:
    """Normalize a RecallDesk device code (case-insensitive, returns RDK-XXXX-XXXX-XXXX-XXXX)."""
    cleaned = (raw or "").strip().upper()
    if cleaned.startswith("RDK"):
        cleaned = cleaned[3:].lstrip("- ")
    hex_only = "".join(ch for ch in cleaned if ch in "0123456789ABCDEF")
    if len(hex_only) != 16:
        raise ValueError("Invalid Device ID format (expected RDK-XXXX-XXXX-XXXX-XXXX)")
    return f"RDK-{hex_only[0:4]}-{hex_only[4:8]}-{hex_only[8:12]}-{hex_only[12:16]}"


def _read_machine_secret_id() -> str:
    """Return stable OS-level machine identifier for this PC."""
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
                0,
                winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0),
            ) as key:
                val, _ = winreg.QueryValueEx(key, "MachineGuid")
                if isinstance(val, str) and val.strip():
                    return f"win-guid:{val.strip().lower()}"
        except OSError:
            pass
    else:
        for cand in (Path("/etc/machine-id"), Path("/var/lib/dbus/machine-id")):
            try:
                if cand.exists():
                    txt = cand.read_text(encoding="utf-8").strip()
                    if txt:
                        return f"linux-id:{txt.lower()}"
            except OSError:
                pass
    return f"node:{uuid.getnode():012x}"


def get_device_id() -> str:
    """Compute crisp hardware-locked Device ID formatted as RDK-XXXX-XXXX-XXXX-XXXX."""
    override = os.environ.get("RECALLDESK_TEST_DEVICE_ID", "").strip()
    if override:
        return normalize_device_id(override)
    raw = _read_machine_secret_id()
    digest = hashlib.sha256(f"RecallDesk-Hardware-v1|{raw}".encode("utf-8")).hexdigest().upper()
    h16 = digest[:16]
    return f"RDK-{h16[0:4]}-{h16[4:8]}-{h16[8:12]}-{h16[12:16]}"


def get_default_license_path() -> Path:
    return get_user_data_dir() / LICENSE_FILENAME


def load_public_key(public_key_b64: str = EMBEDDED_PUBLIC_KEY_B64) -> Ed25519PublicKey:
    return Ed25519PublicKey.from_public_bytes(_b64u_decode(public_key_b64))


def sign_license_token(
    private_key: Ed25519PrivateKey | Path,
    *,
    device_id: str,
    tester_name: str = "Beta Tester",
    days: int = DEFAULT_BETA_DAYS,
    issued_date: dt.date | None = None,
) -> str:
    """Sign a device-bound + time-limited beta activation token (used strictly offline by owner)."""
    if isinstance(private_key, Path):
        key_obj = serialization.load_pem_private_key(private_key.read_bytes(), password=None)
        if not isinstance(key_obj, Ed25519PrivateKey):
            raise TypeError("Expected an Ed25519 private key")
    else:
        key_obj = private_key

    norm_dev = normalize_device_id(device_id)
    today = issued_date or dt.datetime.now(dt.timezone.utc).date()
    exp = today + dt.timedelta(days=max(1, int(days)))
    payload_dict = {
        "v": 1,
        "dev": norm_dev,
        "name": (tester_name or "Beta Tester").strip()[:64],
        "iat": today.isoformat(),
        "exp": exp.isoformat(),
    }
    payload_bytes = json.dumps(payload_dict, separators=(",", ":"), sort_keys=True).encode("utf-8")
    sig = key_obj.sign(payload_bytes)
    return f"{TOKEN_PREFIX}.{_b64u_encode(payload_bytes)}.{_b64u_encode(sig)}"


def verify_license_token(
    token: str,
    *,
    device_id: str | None = None,
    public_key_b64: str = EMBEDDED_PUBLIC_KEY_B64,
    today: dt.date | None = None,
    max_seen_date: str | None = None,
) -> LicenseStatus:
    """Verify Ed25519 signature, device hardware binding, and beta expiration window."""
    cur_dev = normalize_device_id(device_id) if device_id else get_device_id()
    raw = "".join((token or "").split())
    if not raw:
        return LicenseStatus(False, "No activation key entered.", cur_dev)

    parts = raw.split(".")
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        return LicenseStatus(False, "Invalid activation key format (expected RDK1.<payload>.<sig>).", cur_dev)

    try:
        payload_bytes = _b64u_decode(parts[1])
        sig_bytes = _b64u_decode(parts[2])
        pub = load_public_key(public_key_b64)
        pub.verify(sig_bytes, payload_bytes)
    except InvalidSignature:
        return LicenseStatus(False, "Activation key signature is invalid or tampered.", cur_dev)
    except Exception:
        return LicenseStatus(False, "Could not decode activation key.", cur_dev)

    try:
        data = json.loads(payload_bytes.decode("utf-8"))
        token_dev = normalize_device_id(str(data.get("dev", "")))
        exp_str = str(data.get("exp", "")).strip()
        iat_str = str(data.get("iat", "")).strip()
        exp_date = dt.date.fromisoformat(exp_str)
        _ = dt.date.fromisoformat(iat_str)
        ver = int(data.get("v", 0))
    except Exception:
        return LicenseStatus(False, "Activation key payload is malformed.", cur_dev)

    if ver != 1:
        return LicenseStatus(False, f"Unsupported license version: {ver}", cur_dev)

    if token_dev != cur_dev:
        return LicenseStatus(
            False,
            f"This key belongs to another Windows device ({token_dev}) and cannot be used on this PC.",
            cur_dev,
        )

    cur_date = today or dt.datetime.now(dt.timezone.utc).date()
    effective_date = cur_date
    if max_seen_date:
        try:
            seen_d = dt.date.fromisoformat(max_seen_date.strip())
            if seen_d > effective_date:
                effective_date = seen_d
        except ValueError:
            pass

    if effective_date > exp_date:
        return LicenseStatus(
            False,
            f"This beta activation key expired on {exp_date.isoformat()}.",
            cur_dev,
        )

    payload = LicensePayload(
        version=ver,
        device_id=token_dev,
        tester_name=str(data.get("name") or "Beta Tester"),
        issued_at=iat_str,
        expires_at=exp_str,
    )
    days_left = (exp_date - effective_date).days
    return LicenseStatus(
        True,
        f"Licensed to {payload.tester_name} until {payload.expires_at} ({days_left} day(s) remaining).",
        cur_dev,
        payload=payload,
    )


def load_and_verify_installed_license(
    db: DocumentDatabase | None = None,
    *,
    license_path: Path | None = None,
) -> LicenseStatus:
    """Read persisted license file for this user/PC and verify device & expiry."""
    cur_dev = get_device_id()
    path = license_path or get_default_license_path()
    today_iso = dt.datetime.now(dt.timezone.utc).date().isoformat()
    max_seen = ""
    if db is not None:
        prev_seen = db.get_setting("beta_last_seen_utc", "")
        max_seen = max(prev_seen, today_iso) if prev_seen else today_iso
        if max_seen != prev_seen:
            db.set_setting("beta_last_seen_utc", max_seen)

    if not path.exists():
        return LicenseStatus(False, "RecallDesk requires a device activation key.", cur_dev)

    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        return LicenseStatus(False, f"Could not read license file: {exc}", cur_dev)

    return verify_license_token(token, device_id=cur_dev, max_seen_date=max_seen or None)


def activate_license_token(
    token: str,
    *,
    db: DocumentDatabase | None = None,
    license_path: Path | None = None,
) -> LicenseStatus:
    """Validate and persist a signed beta activation token if valid for this PC."""
    cur_dev = get_device_id()
    max_seen = db.get_setting("beta_last_seen_utc", "") if db is not None else ""
    status = verify_license_token(token, device_id=cur_dev, max_seen_date=max_seen or None)
    if not status.valid:
        return status

    target = license_path or get_default_license_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("".join(token.split()), encoding="utf-8")
    if db is not None:
        today_iso = dt.datetime.now(dt.timezone.utc).date().isoformat()
        db.set_setting("beta_last_seen_utc", max(max_seen, today_iso) if max_seen else today_iso)
    return status


def is_license_enforced() -> bool:
    """Enforce device activation automatically in packaged .exe builds or when RECALLDESK_REQUIRE_LICENSE=1."""
    if os.environ.get("RECALLDESK_REQUIRE_LICENSE") == "1":
        return True
    return bool(getattr(sys, "frozen", False))
