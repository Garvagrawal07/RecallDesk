"""Owner CLI to generate device-bound + 30-day expiring beta keys for RecallDesk testers."""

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
    get_device_id,
    normalize_device_id,
    sign_license_token,
    verify_license_token,
)

DEFAULT_PRIVATE_KEY = ROOT_DIR / "private_keys" / "recalldesk_beta_signing.pem"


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
    parser = argparse.ArgumentParser(description="Issue a hardware-locked RecallDesk Beta Activation Key")
    parser.add_argument("--device-id", type=str, default=None, help="Tester Device ID (RDK-XXXX-XXXX-XXXX-XXXX)")
    parser.add_argument("--this-pc", action="store_true", help="Use this PC's own Device ID")
    parser.add_argument("--name", type=str, default=None, help="Tester label (e.g. 'Rahul')")
    parser.add_argument("--days", type=int, default=DEFAULT_BETA_DAYS, help="Valid days from today (default 30)")
    parser.add_argument("--key-file", type=Path, default=DEFAULT_PRIVATE_KEY, help="Ed25519 signing private key PEM")
    args = parser.parse_args(argv)

    if not args.key_file.exists():
        print(f"ERROR: Private signing key not found at {args.key_file}", file=sys.stderr)
        return 1

    if args.this_pc:
        raw_dev = get_device_id()
    elif args.device_id:
        raw_dev = args.device_id
    else:
        print(f"Your own PC Device ID: {get_device_id()}")
        raw_dev = input("Paste Tester Device ID (e.g. RDK-XXXX-XXXX-XXXX-XXXX): ").strip()

    try:
        dev_id = normalize_device_id(raw_dev)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    tester_name = args.name
    if tester_name is None:
        tester_name = input("Tester Name / Label [Beta Tester]: ").strip() or "Beta Tester"

    token = sign_license_token(
        args.key_file,
        device_id=dev_id,
        tester_name=tester_name,
        days=args.days,
    )
    check = verify_license_token(token, device_id=dev_id)

    copied = _copy_clipboard(token)
    print("\n" + "=" * 68)
    print(f"Device ID      : {dev_id}")
    print(f"Status         : {check.reason}")
    print(f"Activation Key :\n{token}")
    print("=" * 68)
    if copied:
        print("(Copied Activation Key to clipboard.)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
