"""Hardware-bound, 14-day free trial & 25-char Microsoft-style product key verification for RecallDesk."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac as std_hmac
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


DEFAULT_TRIAL_DAYS = 14
DEFAULT_BETA_DAYS = 30
PERPETUAL_KEY_DAYS = 1023
LICENSE_FILENAME = "beta_license.key"
TRIAL_FILENAME = "trial_state.json"
TOKEN_PREFIX = "RDK1"

# Microsoft-style 25-character Base32 alphabet (32 unambiguous characters = 5 bits each)
_SHORT_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_SHORT_CHAR_TO_VAL = {ch: idx for idx, ch in enumerate(_SHORT_ALPHABET)}
_SHORT_EPOCH = dt.date(2025, 1, 1)

# Asymmetric verify-only parameters (signing secrets stay strictly outside binaries in private_keys/)
EMBEDDED_PUBLIC_KEY_B64 = "1IxS1QpJH3HtR3lySCoetzxFW1Hij9C_aqQp57QbgCo"
SHORT_PUBLIC_P = 0xCE1A3A8C313C330C64D04F190709074A9B1F9CF3AA10C6E0459E0221C596CE4BDF5ACE65E53463540CB1387B1FCBD0BAB8A207455B9A414C9649B782FD18FC63
SHORT_PUBLIC_Q = 0xD0E4E9279DF3AB
SHORT_PUBLIC_G = 0x567EAA50882D39909101E29392F54ED36B40A9066805EE9E9D03D141226D9790CBF353DED987317D7972DB3074C20F4DE17FFF6B2CB246F264F71F4F7DD7942
SHORT_PUBLIC_Y = 0x8E77D8E4651CDDC05F5A2330D421210DE33D05DA648914E63CEF06229425235BF28BD670956C6BC9283B02F05D266D4922DBB8EE778344119EE4FBD367F01297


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
    is_trial: bool = False
    trial_days_left: int = 0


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


def get_default_trial_path() -> Path:
    return get_user_data_dir() / TRIAL_FILENAME


def load_public_key(public_key_b64: str = EMBEDDED_PUBLIC_KEY_B64) -> Ed25519PublicKey:
    return Ed25519PublicKey.from_public_bytes(_b64u_decode(public_key_b64))


def _short_challenge(r_val: int, ver: int, iat_days: int, duration_days: int, norm_dev: str) -> int:
    msg = f"RDK2|{r_val}|{ver}|{iat_days}|{duration_days}|{norm_dev}".encode("utf-8")
    digest = hashlib.sha256(msg).digest()
    return int.from_bytes(digest[:6], "big") & ((1 << 42) - 1)


def normalize_short_key(raw: str) -> str:
    """Strip whitespace/dashes from a 25-char product key and format as XXXXX-XXXXX-XXXXX-XXXXX-XXXXX."""
    cleaned = "".join(ch for ch in (raw or "").upper() if ch.isalnum())
    if len(cleaned) != 25 or any(ch not in _SHORT_CHAR_TO_VAL for ch in cleaned):
        raise ValueError("Expected 25-character Product Key (XXXXX-XXXXX-XXXXX-XXXXX-XXXXX)")
    return "-".join(cleaned[i : i + 5] for i in range(0, 25, 5))


def sign_short_license_key(
    short_key_source: dict | Path,
    *,
    device_id: str,
    days: int = DEFAULT_BETA_DAYS,
    issued_date: dt.date | None = None,
) -> str:
    """Sign a compact 25-character Microsoft-style Product Key locked to one device."""
    if isinstance(short_key_source, Path):
        data = json.loads(short_key_source.read_text(encoding="utf-8"))
    else:
        data = short_key_source

    p = int(data["p_hex"], 16) if isinstance(data["p_hex"], str) else int(data["p"])
    q = int(data["q_hex"], 16) if isinstance(data["q_hex"], str) else int(data["q"])
    g = int(data["g_hex"], 16) if isinstance(data["g_hex"], str) else int(data["g"])
    d = int(data["d_hex"], 16) if isinstance(data["d_hex"], str) else int(data["d"])

    norm_dev = normalize_device_id(device_id)
    today = issued_date or dt.datetime.now(dt.timezone.utc).date()
    iat_days = max(0, min(8191, (today - _SHORT_EPOCH).days))
    dur_days = PERPETUAL_KEY_DAYS if days <= 0 or days >= PERPETUAL_KEY_DAYS else max(1, int(days))
    ver = 2

    k_seed = std_hmac.new(
        d.to_bytes(8, "big"),
        f"{ver}|{iat_days}|{dur_days}|{norm_dev}".encode("utf-8"),
        hashlib.sha256,
    ).digest()
    k = (int.from_bytes(k_seed[:8], "big") % (q - 1)) + 1
    r_val = pow(g, k, p)
    e = _short_challenge(r_val, ver, iat_days, dur_days, norm_dev)
    s = (k - (e * d)) % q

    packed = (ver << 121) | (iat_days << 108) | (dur_days << 98) | (e << 56) | s
    chars = []
    for shift in range(120, -1, -5):
        chars.append(_SHORT_ALPHABET[(packed >> shift) & 0x1F])
    raw_key = "".join(chars)
    return "-".join(raw_key[i : i + 5] for i in range(0, 25, 5))


def verify_short_license_key(
    key: str,
    *,
    device_id: str | None = None,
    public_params: tuple[int, int, int, int] | None = None,
    today: dt.date | None = None,
    max_seen_date: str | None = None,
) -> LicenseStatus:
    """Verify a 25-character Microsoft-style Product Key (asymmetric signature, device & expiry)."""
    cur_dev = normalize_device_id(device_id) if device_id else get_device_id()
    try:
        formatted = normalize_short_key(key)
    except ValueError as exc:
        return LicenseStatus(False, str(exc), cur_dev)

    packed = 0
    for ch in formatted.replace("-", ""):
        packed = (packed << 5) | _SHORT_CHAR_TO_VAL[ch]

    ver = (packed >> 121) & 0xF
    iat_days = (packed >> 108) & 0x1FFF
    dur_days = (packed >> 98) & 0x3FF
    e = (packed >> 56) & ((1 << 42) - 1)
    s = packed & ((1 << 56) - 1)

    if ver != 2 or dur_days <= 0:
        return LicenseStatus(False, "Invalid Product Key version or payload.", cur_dev)

    p, q, g, y = public_params or (SHORT_PUBLIC_P, SHORT_PUBLIC_Q, SHORT_PUBLIC_G, SHORT_PUBLIC_Y)
    if s >= q:
        return LicenseStatus(False, "Product Key signature out of range.", cur_dev)

    r_prime = (pow(g, s, p) * pow(y, e, p)) % p
    expected_e = _short_challenge(r_prime, ver, iat_days, dur_days, cur_dev)
    if expected_e != e:
        return LicenseStatus(
            False,
            "Invalid Product Key for this Windows PC (check characters or verify Device ID).",
            cur_dev,
        )

    issued = _SHORT_EPOCH + dt.timedelta(days=iat_days)
    is_perpetual = dur_days >= PERPETUAL_KEY_DAYS
    exp_date = dt.date(2099, 12, 31) if is_perpetual else (issued + dt.timedelta(days=dur_days))

    cur_date = today or dt.datetime.now(dt.timezone.utc).date()
    effective_date = cur_date
    if max_seen_date:
        try:
            seen_d = dt.date.fromisoformat(max_seen_date.strip())
            if seen_d > effective_date:
                effective_date = seen_d
        except ValueError:
            pass

    if not is_perpetual and effective_date > exp_date:
        return LicenseStatus(
            False,
            f"This Product Key expired on {exp_date.isoformat()}.",
            cur_dev,
        )

    payload = LicensePayload(
        version=ver,
        device_id=cur_dev,
        tester_name="Licensed User",
        issued_at=issued.isoformat(),
        expires_at="Perpetual" if is_perpetual else exp_date.isoformat(),
    )
    if is_perpetual:
        msg = "Activated (Perpetual License)"
    else:
        days_left = (exp_date - effective_date).days
        msg = f"Activated until {exp_date.isoformat()} ({days_left} day(s) remaining)."
    return LicenseStatus(True, msg, cur_dev, payload=payload)


def sign_license_token(
    private_key: Ed25519PrivateKey | Path,
    *,
    device_id: str,
    tester_name: str = "Beta Tester",
    days: int = DEFAULT_BETA_DAYS,
    issued_date: dt.date | None = None,
) -> str:
    """Sign a device-bound + time-limited Ed25519 RDK1 token (legacy long format)."""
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
    public_params: tuple[int, int, int, int] | None = None,
    today: dt.date | None = None,
    max_seen_date: str | None = None,
) -> LicenseStatus:
    """Verify either a 25-char Microsoft-style Product Key or a legacy RDK1 Ed25519 token."""
    cur_dev = normalize_device_id(device_id) if device_id else get_device_id()
    raw = "".join((token or "").split())
    if not raw:
        return LicenseStatus(False, "No activation key entered.", cur_dev)

    if not raw.startswith(f"{TOKEN_PREFIX}."):
        return verify_short_license_key(
            raw,
            device_id=cur_dev,
            public_params=public_params,
            today=today,
            max_seen_date=max_seen_date,
        )

    parts = raw.split(".")
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        return LicenseStatus(False, "Invalid activation key format.", cur_dev)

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
            f"This activation key expired on {exp_date.isoformat()}.",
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


def _sync_trial_dates(
    db: DocumentDatabase | None,
    trial_path: Path,
    today_iso: str,
) -> tuple[str, str]:
    """Read/initialize trial start date & anti-rollback max-seen date across DB + trial file."""
    file_started = ""
    file_seen = ""
    if trial_path.exists():
        try:
            raw = json.loads(trial_path.read_text(encoding="utf-8"))
            file_started = str(raw.get("started_utc", "")).strip()
            file_seen = str(raw.get("last_seen_utc", "")).strip()
        except Exception:
            pass

    db_started = db.get_setting("trial_started_utc", "") if db is not None else ""
    db_seen = db.get_setting("beta_last_seen_utc", "") if db is not None else ""

    started_candidates = [d for d in (file_started, db_started, today_iso) if d]
    started = min(started_candidates)

    seen_candidates = [d for d in (file_seen, db_seen, today_iso) if d]
    max_seen = max(seen_candidates)

    if db is not None:
        if db_started != started:
            db.set_setting("trial_started_utc", started)
        if db_seen != max_seen:
            db.set_setting("beta_last_seen_utc", max_seen)

    if file_started != started or file_seen != max_seen:
        try:
            trial_path.parent.mkdir(parents=True, exist_ok=True)
            trial_path.write_text(
                json.dumps({"started_utc": started, "last_seen_utc": max_seen}),
                encoding="utf-8",
            )
        except OSError:
            pass

    return started, max_seen


def load_and_verify_installed_license(
    db: DocumentDatabase | None = None,
    *,
    license_path: Path | None = None,
    trial_path: Path | None = None,
    today: dt.date | None = None,
) -> LicenseStatus:
    """Allow automatic 14-day free trial without activation prompts; enforce Product Key once trial ends."""
    cur_dev = get_device_id()
    path = license_path or get_default_license_path()
    t_path = trial_path or (path.parent / TRIAL_FILENAME if license_path else get_default_trial_path())
    cur_date = today or dt.datetime.now(dt.timezone.utc).date()
    today_iso = cur_date.isoformat()

    started_str, max_seen = _sync_trial_dates(db, t_path, today_iso)

    if path.exists():
        try:
            token = path.read_text(encoding="utf-8").strip()
            if token:
                status = verify_license_token(
                    token,
                    device_id=cur_dev,
                    today=cur_date,
                    max_seen_date=max_seen or None,
                )
                if status.valid:
                    return status
        except OSError:
            pass

    try:
        started_date = dt.date.fromisoformat(started_str)
    except ValueError:
        started_date = cur_date
    try:
        effective_date = max(cur_date, dt.date.fromisoformat(max_seen))
    except ValueError:
        effective_date = cur_date

    trial_end = started_date + dt.timedelta(days=DEFAULT_TRIAL_DAYS)
    days_left = (trial_end - effective_date).days
    if days_left > 0:
        return LicenseStatus(
            True,
            f"14-day Free Trial active ({days_left} day(s) remaining — no activation key needed yet).",
            cur_dev,
            is_trial=True,
            trial_days_left=days_left,
        )

    return LicenseStatus(
        False,
        "Your 14-day free trial has ended. Enter a 25-character Activation Key to continue.",
        cur_dev,
        is_trial=False,
        trial_days_left=0,
    )


def activate_license_token(
    token: str,
    *,
    db: DocumentDatabase | None = None,
    license_path: Path | None = None,
) -> LicenseStatus:
    """Validate and persist a short 25-char Product Key or legacy token if valid for this PC."""
    cur_dev = get_device_id()
    max_seen = db.get_setting("beta_last_seen_utc", "") if db is not None else ""
    status = verify_license_token(token, device_id=cur_dev, max_seen_date=max_seen or None)
    if not status.valid:
        return status

    target = license_path or get_default_license_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    cleaned = token.strip()
    if not cleaned.startswith(f"{TOKEN_PREFIX}."):
        try:
            cleaned = normalize_short_key(cleaned)
        except ValueError:
            cleaned = "".join(cleaned.split())
    else:
        cleaned = "".join(cleaned.split())
    target.write_text(cleaned, encoding="utf-8")
    if db is not None:
        today_iso = dt.datetime.now(dt.timezone.utc).date().isoformat()
        db.set_setting("beta_last_seen_utc", max(max_seen, today_iso) if max_seen else today_iso)
    return status


def is_license_enforced() -> bool:
    """Enforce trial/activation gate automatically in packaged .exe builds or when RECALLDESK_REQUIRE_LICENSE=1."""
    if os.environ.get("RECALLDESK_REQUIRE_LICENSE") == "1":
        return True
    return bool(getattr(sys, "frozen", False))
