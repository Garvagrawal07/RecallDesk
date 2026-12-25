"""CLI, background 24-hour bridge daemon, and GUI entry point for RecallDesk."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from doc_finder.auth import should_prompt_login_on_launch
from doc_finder.cloud_backup import create_cloud_backup, should_run_auto_backup
from doc_finder.database import DEFAULT_DB_PATH, DocumentDatabase
from doc_finder.indexer import import_cloud_inbox, sync_database
from doc_finder.licensing import is_license_enforced, load_and_verify_installed_license
from doc_finder.share_server import DEFAULT_SHARE_PORT, ShareServerManager, save_link_from_payload
from doc_finder.tunnel_manager import TunnelManager
from doc_finder.whatsapp_importer import import_whatsapp_chat


def request_daemon_handover(token: str, port: int = DEFAULT_SHARE_PORT) -> bool:
    """Ask a running headless --bridge-daemon on localhost to release port so the GUI can claim it."""
    if not token:
        return False
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/bridge/handover",
        data=b"{}",
        headers={"X-RecallDesk-Token": token},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            if 200 <= resp.status < 300:
                time.sleep(0.45)
                return True
    except Exception:
        pass
    return False


def spawn_bridge_daemon(db_path: Path = DEFAULT_DB_PATH, *, delay_seconds: float = 0.4) -> None:
    """Spawn headless 24-hour bridge daemon in background so sync keeps running after GUI closes."""
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        cmd = [str(exe), "--db", str(db_path), "--bridge-daemon"]
    else:
        if exe.name.lower() == "python.exe":
            pyw = exe.with_name("pythonw.exe")
            if pyw.is_file():
                exe = pyw
        cmd = [str(exe), "-m", "doc_finder.app", "--db", str(db_path), "--bridge-daemon"]
    if delay_seconds > 0:
        cmd.extend(["--wait-sec", f"{delay_seconds:.2f}"])
    kwargs: dict = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        )
    subprocess.Popen(cmd, **kwargs)


def should_spawn_bridge_daemon(db: DocumentDatabase) -> bool:
    """Return True when 24h background sync daemon is enabled and not stopped via explicit Sign Out."""
    if db.get_setting("bridge_stopped_by_user", "0") == "1":
        return False
    return db.get_setting("remote_tunnel_enabled", "1") != "0"


def run_bridge_daemon(db: DocumentDatabase, *, wait_sec: float = 0.0) -> int:
    """Keep RecallDesk Bridge server, Cloudflare HTTPS tunnel, and file sync running 24/7."""
    if db.get_setting("bridge_stopped_by_user", "0") == "1":
        return 0
    if wait_sec > 0:
        time.sleep(min(wait_sec, 10.0))

    stop_event = threading.Event()
    token = db.get_or_create_share_token()
    lan_enabled = db.get_setting("lan_sharing_enabled", "1") != "0"
    remote_enabled = db.get_setting("remote_tunnel_enabled", "1") != "0"

    tunnel_mgr = (
        TunnelManager(
            DEFAULT_SHARE_PORT,
            token,
            on_url_ready=lambda url: db.set_setting("remote_tunnel_url", url),
        )
        if remote_enabled
        else None
    )

    server = ShareServerManager(
        db,
        port=DEFAULT_SHARE_PORT,
        lan_enabled=lan_enabled,
        auth_token=token,
        tunnel_manager=tunnel_mgr,
        on_handover=stop_event.set,
    )
    if not server.start():
        return 1

    if tunnel_mgr is not None:
        tunnel_mgr.local_port = server.port
        tunnel_mgr.start()

    try:
        ticks = 0
        while not stop_event.wait(20.0):
            ticks += 1
            try:
                import_cloud_inbox(db)
            except Exception:
                pass
            if ticks % 6 == 0:
                try:
                    sync_database(db)
                except Exception:
                    pass
                try:
                    if should_run_auto_backup(db):
                        create_cloud_backup(db)
                except Exception:
                    pass
    finally:
        if tunnel_mgr is not None:
            tunnel_mgr.stop()
        server.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="RecallDesk — Knowledge, Documents & Reels Search")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="SQLite database path")
    parser.add_argument("--index-once", action="store_true", help="Scan & index watched folders without GUI")
    parser.add_argument("--bridge-daemon", action="store_true", help="Run headless 24h Bridge & Remote Tunnel daemon")
    parser.add_argument("--wait-sec", type=float, default=0.0, help=argparse.SUPPRESS)
    parser.add_argument("--save-link", type=str, default=None, help="Save & summarize a Reel/Short/Post URL")
    parser.add_argument("--note", type=str, default="", help="Optional takeaway note for --save-link")
    parser.add_argument("--import-whatsapp", type=Path, default=None, help="Import links from a WhatsApp .txt or .zip export")
    parser.add_argument("--search", type=str, default=None, help="Search indexed docs and saved reels/links")
    args = parser.parse_args(argv)

    db = DocumentDatabase(args.db)

    is_cli_mode = any(
        (
            args.save_link is not None,
            args.import_whatsapp is not None,
            args.index_once,
            args.search is not None,
            args.bridge_daemon,
        )
    )
    if is_license_enforced():
        lic_status = load_and_verify_installed_license(db)
        if not lic_status.valid:
            if is_cli_mode:
                print(
                    f"Activation required: {lic_status.reason} (Device ID: {lic_status.device_id})",
                    file=sys.stderr,
                )
                return 2
            from doc_finder.ui import prompt_for_activation

            msg = "" if "requires a device" in lic_status.reason else lic_status.reason
            if not prompt_for_activation(db, initial_message=msg):
                return 2

    if args.bridge_daemon:
        return run_bridge_daemon(db, wait_sec=args.wait_sec)

    if args.save_link is not None:
        _lid, title, fetch_note = save_link_from_payload(
            db,
            raw_url_or_text=args.save_link,
            note=args.note,
        )
        print(f"Saved: {title} ({fetch_note})")
        return 0

    if args.import_whatsapp is not None:
        stats = import_whatsapp_chat(db, args.import_whatsapp, on_progress=print)
        print(
            f"WhatsApp import complete: messages={stats.messages_scanned} "
            f"links_found={stats.links_found} imported={stats.imported} errors={stats.errors}"
        )
        return 0

    if args.index_once:
        stats = sync_database(db, on_progress=print)
        print(
            f"Indexed={stats.scanned} updated={stats.added_or_updated} "
            f"links={stats.links_imported} removed={stats.removed} errors={stats.errors}"
        )
        return 0

    if args.search is not None:
        results = db.search(args.search, limit=20)
        for res in results:
            badge = res.ext.lstrip(".").upper()
            loc = res.url if res.is_link else str(res.path)
            print(f"[{badge}] {res.filename} ({res.category})")
            print(f"  Location: {loc}")
            print(f"  About: {res.description}")
        return 0

    needs_signup, needs_signin = should_prompt_login_on_launch(db)
    if needs_signup or needs_signin:
        from doc_finder.ui import prompt_for_account_login

        if not prompt_for_account_login(db):
            return 0

    token = db.get_or_create_share_token()
    request_daemon_handover(token, DEFAULT_SHARE_PORT)

    from doc_finder.ui import RecallDeskApp

    app = RecallDeskApp(db, allow_background_handover=True)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
