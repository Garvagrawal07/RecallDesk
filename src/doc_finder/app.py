"""CLI and GUI entry point for RecallDesk."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from doc_finder.database import DEFAULT_DB_PATH, DocumentDatabase
from doc_finder.indexer import sync_database
from doc_finder.licensing import is_license_enforced, load_and_verify_installed_license
from doc_finder.share_server import save_link_from_payload
from doc_finder.whatsapp_importer import import_whatsapp_chat


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="RecallDesk — Knowledge, Documents & Reels Search")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="SQLite database path")
    parser.add_argument("--index-once", action="store_true", help="Scan & index watched folders without GUI")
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

    from doc_finder.ui import RecallDeskApp

    app = RecallDeskApp(db)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
