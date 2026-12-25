"""Owner CLI to generate short 25-char Microsoft-style Product Keys for RecallDesk."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from doc_finder.licensing import (  # noqa: E402
    DEFAULT_BETA_DAYS,
    PERPETUAL_KEY_DAYS,
    get_device_id,
    normalize_device_id,
    sign_license_token,
    sign_short_license_key,
    verify_license_token,
)

DEFAULT_SHORT_KEY = ROOT_DIR / "private_keys" / "recalldesk_short_signing.json"
DEFAULT_LEGACY_KEY = ROOT_DIR / "private_keys" / "recalldesk_beta_signing.pem"


def _copy_clipboard(text: str) -> bool:
    try:
        import tkinter as tk

        r = tk.Tk()
        r.withdraw()
        r.clipboard_clear()
        r.clipboard_append(text)
        r.update()
        r.destroy()
        return True
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Issue a 25-character hardware-locked RecallDesk Product Key")
    parser.add_argument("--device-id", type=str, default=None, help="User Device ID (RDK-XXXX-XXXX-XXXX-XXXX)")
    parser.add_argument("--this-pc", action="store_true", help="Use this PC's own Device ID")
    parser.add_argument("--days", type=int, default=DEFAULT_BETA_DAYS, help="Valid days from today (default 30, or 0 for Perpetual)")
    parser.add_argument("--long", action="store_true", help="Generate legacy RDK1 Ed25519 key instead of 25-char key")
    parser.add_argument("--name", type=str, default="Licensed User", help="Optional label for legacy --long keys")
    parser.add_argument("--key-file", type=Path, default=None, help="Private signing key file")
    args = parser.parse_args(argv)

    key_file = args.key_file or (DEFAULT_LEGACY_KEY if args.long else DEFAULT_SHORT_KEY)
    if not key_file.exists():
        print(f"ERROR: Signing key not found at {key_file}", file=sys.stderr)
        return 1

    if args.this_pc:
        raw_dev = get_device_id()
    elif args.device_id:
        raw_dev = args.device_id
    else:
        print(f"Your own PC Device ID: {get_device_id()}")
        raw_dev = input("Paste User Device ID (e.g. RDK-XXXX-XXXX-XXXX-XXXX): ").strip()

    try:
        dev_id = normalize_device_id(raw_dev)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.long:
        token = sign_license_token(
            key_file,
            device_id=dev_id,
            tester_name=args.name,
            days=max(1, args.days),
        )
    else:
        days_val = PERPETUAL_KEY_DAYS if args.days <= 0 else args.days
        token = sign_short_license_key(key_file, device_id=dev_id, days=days_val)

    check = verify_license_token(token, device_id=dev_id)
    copied = _copy_clipboard(token)
    print("\n" + "=" * 60)
    print(f"Device ID   : {dev_id}")
    print(f"Status      : {check.reason}")
    print(f"Product Key : {token}")
    print("=" * 60)
    if copied:
        print("(Copied Product Key to clipboard.)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
