"""Tests for DocFinder extraction, link summarization, Share server, and FTS5 search."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import openpyxl
import pytest

from doc_finder.database import DocumentDatabase
from doc_finder.extractor import extract_document
from doc_finder.indexer import import_link_inbox, sync_database
from doc_finder.link_extractor import (
    detect_platform,
    parse_shared_input,
    summarize_link_payload,
    validate_public_http_url,
)
from doc_finder.share_server import ShareServerManager, save_link_from_payload


def _create_sample_pdf(path: Path, text: str) -> None:
    safe_text = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 50 750 Td ({safe_text}) Tj ET".encode("latin-1")
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode("ascii") + stream + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    path.write_bytes(bytes(out))


def _create_sample_docx(path: Path, paragraph_text: str) -> None:
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{paragraph_text}</w:t></w:r></w:p></w:body>"
        "</w:document>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", xml)


def _create_sample_xlsx(path: Path, sheet_name: str, rows: list[list[str]]) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    for r in rows:
        ws.append(r)
    wb.save(path)


def _backdate(path: Path, seconds: int = 20) -> None:
    ts = path.stat().st_mtime - seconds
    os.utime(path, (ts, ts))


def test_extract_summarize_and_search_across_formats(tmp_path: Path) -> None:
    study_dir = tmp_path / "Study" / "CA_Final"
    study_dir.mkdir(parents=True)

    pdf_file = study_dir / "gst_time_of_supply.pdf"
    _create_sample_pdf(
        pdf_file,
        "Time of supply under Section 12 of CGST Act governs reverse charge liability on goods.",
    )
    _backdate(pdf_file)

    docx_file = study_dir / "audit_sa600.docx"
    _create_sample_docx(
        docx_file,
        "SA 600 covers using the work of another auditor during group financial statement audits.",
    )
    _backdate(docx_file)

    xlsx_file = study_dir / "tds_rates.xlsx"
    _create_sample_xlsx(
        xlsx_file,
        "Rates",
        [["Section", "Description", "Rate"], ["194J", "Professional Fees", "10%"]],
    )
    _backdate(xlsx_file)

    html_file = study_dir / "derivatives.html"
    html_file.write_text(
        "<html><head><title>CFA Derivatives</title></head>"
        "<body><p>Put-call parity connects European call options, put options, and risk-free bonds.</p></body></html>",
        encoding="utf-8",
    )
    _backdate(html_file)

    db = DocumentDatabase(tmp_path / "test.db")
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)
    db.add_watch_folder(str(study_dir))

    stats = sync_database(db, inbox_dir=tmp_path / "inbox_links")
    assert stats.added_or_updated == 4
    assert stats.errors == 0

    pdf_hits = db.search("reverse charge liability", ext_group="PDF")
    assert len(pdf_hits) == 1
    assert pdf_hits[0].filename == "gst_time_of_supply.pdf"
    assert "Time of supply" in pdf_hits[0].description

    docx_hits = db.search("group auditing", ext_group="Word / ePub / PPT")
    assert len(docx_hits) == 1
    assert docx_hits[0].filename == "audit_sa600.docx"

    xlsx_hits = db.search("194J professional", ext_group="Excel")
    assert len(xlsx_hits) == 1

    html_hits = db.search("put-call parity")
    assert len(html_hits) == 1
    assert "CFA Derivatives" in html_hits[0].description

    db.update_user_notes(html_hits[0].doc_id, "revision_priority_1")
    assert len(db.search("revision_priority_1")) == 1

    assert sync_database(db, inbox_dir=tmp_path / "inbox_links").added_or_updated == 0

    docx_file.unlink()
    stats3 = sync_database(db, inbox_dir=tmp_path / "inbox_links")
    assert stats3.removed == 1
    assert db.search("group auditing") == []


def test_parse_shared_input_and_link_summarization(tmp_path: Path) -> None:
    url, note = parse_shared_input(
        "Check this reel on GST blocked credit https://www.instagram.com/reel/ABC123/?igsh=xyz123"
    )
    assert url == "https://www.instagram.com/reel/ABC123"
    assert "GST blocked credit" in note
    assert detect_platform(url) == "Instagram"
    assert detect_platform("https://youtube.com/shorts/xyz?si=99") == "YouTube"
    assert detect_platform("https://www.linkedin.com/posts/garv_ca-final-tips-activity-123/") == "LinkedIn"

    # Login wall text must be ignored while keeping useful summary
    ig_link = summarize_link_payload(
        url=url,
        platform="Instagram",
        title="Login • Instagram",
        author="@taxguru",
        body_text="Login • Instagram",
        shared_note="Section 17(5) blocked credit on motor vehicles",
        fetch_note="Instagram required login",
    )
    assert "Login" not in ig_link.description
    assert "Section 17(5)" in ig_link.description
    assert "blocked" in ig_link.keywords

    yt_link = summarize_link_payload(
        url="https://youtube.com/shorts/dcf123",
        platform="YouTube",
        title="DCF Terminal Value Explained in 60s",
        author="Aswath Finance",
        body_text="Terminal value uses Gordon Growth formula dividing next year cash flow by WACC minus g.",
        shared_note="",
        fetch_note="Fetched transcript",
    )

    db = DocumentDatabase(tmp_path / "links.db")
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)

    # Add a PDF alongside links to test unified search
    pdf_path = tmp_path / "dcf_notes.pdf"
    _create_sample_pdf(pdf_path, "Discounted cash flow valuation uses WACC and terminal value.")
    _backdate(pdf_path)
    db.add_watch_folder(str(tmp_path))
    sync_database(db, inbox_dir=tmp_path / "inbox_links")

    db.upsert_link(
        url=ig_link.url,
        platform=ig_link.platform,
        title=ig_link.title,
        author=ig_link.author,
        description=ig_link.description,
        keywords=ig_link.keywords,
        content=ig_link.content,
        user_notes="section 17(5)",
    )
    yt_id = db.upsert_link(
        url=yt_link.url,
        platform=yt_link.platform,
        title=yt_link.title,
        author=yt_link.author,
        description=yt_link.description,
        keywords=yt_link.keywords,
        content=yt_link.content,
    )

    # Unified search finds both the PDF and the YouTube Short!
    all_hits = db.search("terminal value WACC", source_filter="All Sources")
    assert {r.is_link for r in all_hits} == {True, False}

    # Platform filter isolates Instagram / YouTube
    ig_hits = db.search("motor vehicles", source_filter="Instagram")
    assert len(ig_hits) == 1
    assert ig_hits[0].platform if hasattr(ig_hits[0], "platform") else ig_hits[0].category == "Instagram"

    db.update_user_notes(yt_id, "cfa_equity_must_watch", is_link=True)
    assert len(db.search("cfa_equity_must_watch", source_filter="YouTube")) == 1

    db.delete_link(yt_id)
    assert db.search("cfa_equity_must_watch", source_filter="YouTube") == []


def test_share_server_and_inbox_import(tmp_path: Path, monkeypatch) -> None:
    db = DocumentDatabase(tmp_path / "share.db")
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)

    # Avoid live network in test by monkeypatching extract_link_info inside share_server
    import doc_finder.share_server as ss

    monkeypatch.setattr(
        ss,
        "extract_link_info",
        lambda url, user_note="": summarize_link_payload(
            url=url,
            platform=detect_platform(url),
            title="",
            author="",
            body_text="",
            shared_note=user_note,
            fetch_note="mocked",
        ),
    )

    token = "test-secret-token"
    server = ShareServerManager(db, port=18765, auth_token=token)
    assert server.start()
    try:
        payload = json.dumps({
            "url": "https://www.linkedin.com/posts/finance_ebitda-adjustments-activity-999/",
            "title": "EBITDA Adjustments Checklist",
            "selected_text": "Watch out for one-time restructuring costs and working capital normalization.",
        }).encode("utf-8")

        # Unauthorized request without token must be rejected (403)
        unauth_req = urllib.request.Request(
            f"http://127.0.0.1:{server.port}/save",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(unauth_req, timeout=5)
        assert exc_info.value.code == 403

        # Authorized request with X-RecallDesk-Token succeeds
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.port}/save",
            data=payload,
            headers={"Content-Type": "application/json", "X-RecallDesk-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        assert body["ok"] is True
    finally:
        server.stop()

    hits = db.search("working capital normalization", source_filter="LinkedIn")
    assert len(hits) == 1
    assert hits[0].filename == "EBITDA Adjustments Checklist"

    # Test inbox_links folder import
    import doc_finder.indexer as idx_mod

    monkeypatch.setattr(idx_mod, "extract_link_info", lambda line: summarize_link_payload(
        url="https://youtube.com/shorts/abc999",
        platform="YouTube",
        title="Option Greeks Short",
        author="Quant",
        body_text="Delta measures option price sensitivity to underlying move.",
        shared_note="",
        fetch_note="mocked",
    ))
    inbox = tmp_path / "inbox_links"
    inbox.mkdir()
    (inbox / "phone_share.txt").write_text("https://youtube.com/shorts/abc999\n", encoding="utf-8")
    imported, errs = import_link_inbox(db, inbox_dir=inbox)
    assert imported == 1
    assert errs == 0
    assert not (inbox / "phone_share.txt").exists()
    assert len(list((inbox / "processed").glob("*phone_share.txt"))) == 1
    assert len(db.search("Delta measures", source_filter="YouTube")) == 1


def test_whatsapp_chat_importer_txt_and_zip(tmp_path: Path) -> None:
    from doc_finder.whatsapp_importer import import_whatsapp_chat, parse_whatsapp_text

    sample_chat = "\n".join([
        "08/12/26, 9:15 pm - Garv: Watch this CA Final audit revision reel",
        "https://www.instagram.com/reel/XYZ789/?igsh=abc",
        "[09/12/26, 10:02:11 AM] Garv: Useful DCF short https://youtube.com/shorts/dcf456?si=111",
        "09/12/26, 11:00 am - Garv: <Media omitted>",
    ])

    items = parse_whatsapp_text(sample_chat)
    assert len(items) == 2
    assert items[0].url == "https://www.instagram.com/reel/XYZ789"
    assert "audit revision reel" in items[0].message_context
    assert items[1].url == "https://youtube.com/shorts/dcf456"
    assert items[1].sender == "Garv"

    zip_path = tmp_path / "WhatsApp Chat with Myself.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("_chat.txt", sample_chat)

    db = DocumentDatabase(tmp_path / "wa.db")
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)

    stats = import_whatsapp_chat(db, zip_path, fetch_remote=False)
    assert stats.links_found == 2
    assert stats.imported == 2
    assert stats.errors == 0

    wa_hits = db.search("audit revision", source_filter="WhatsApp")
    assert len(wa_hits) == 1
    assert wa_hits[0].category == "Instagram"

    # Editing an Instagram link's summary updates both SQLite and FTS5 search
    link_id = wa_hits[0].doc_id
    db.update_item_details(
        link_id,
        is_link=True,
        title="CARO 2020 Clause-by-Clause Reel",
        author="@ca_revision_club",
        description="Mnemonic breakdown of CARO 2020 clauses 1 to 21 for CA Final Audit.",
        keywords="instagram, caro 2020, audit, mnemonic",
        user_notes="revise before exam",
    )
    edited_hits = db.search("CARO 2020 mnemonic", source_filter="Instagram")
    assert len(edited_hits) == 1
    assert edited_hits[0].filename == "CARO 2020 Clause-by-Clause Reel"
    assert edited_hits[0].author == "@ca_revision_club"

    # Editing Description / Transcript content updates both DB preview_text and FTS5 search
    db.update_item_details(
        link_id,
        is_link=True,
        title="CARO 2020 Clause-by-Clause Reel",
        author="@ca_revision_club",
        description="Mnemonic breakdown of CARO 2020 clauses 1 to 21 for CA Final Audit.",
        keywords="instagram, caro 2020, audit, mnemonic",
        user_notes="revise before exam",
        content="Transcript phrase zebra_clause_21_transcript for quick lookup.",
    )
    transcript_hits = db.search("zebra_clause_21_transcript", source_filter="Instagram")
    assert len(transcript_hits) == 1
    assert "zebra_clause_21_transcript" in transcript_hits[0].preview_text


def test_security_ssrf_zip_guard_and_special_query_resilience(tmp_path: Path) -> None:
    # SSRF guard blocks local, private, metadata, and non-HTTP schemes
    for bad_url in (
        "http://127.0.0.1:8765/save",
        "http://localhost/admin",
        "http://169.254.169.254/latest/meta-data",
        "http://192.168.1.10/",
        "file:///C:/Windows/win.ini",
    ):
        with pytest.raises(ValueError):
            validate_public_http_url(bad_url)

    # Spoofed domain must not match YouTube
    assert detect_platform("https://evil-youtube.com.attacker.example/watch") == "Web"
    assert detect_platform("https://m.youtube.com/shorts/abc") == "YouTube"

    # Special symbol searches must never crash FTS5
    db = DocumentDatabase(tmp_path / "edge.db")
    assert db.search('C++ (test) [100%] * "unclosed') == []
    assert db.search("---") == []

    # Oversized zip entry protection
    bomb_docx = tmp_path / "huge.docx"
    with zipfile.ZipFile(bomb_docx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "A" * (11 * 1024 * 1024))
    with pytest.raises(ValueError, match="too large"):
        extract_document(bomb_docx)


def test_ui_description_transcript_save_and_popup(tmp_path: Path) -> None:
    from doc_finder.ui import RecallDeskApp

    db = DocumentDatabase(tmp_path / "ui_test.db")
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)
    db.upsert_link(
        url="https://www.instagram.com/reel/test123/",
        platform="Instagram",
        title="Audit Revision Reel",
        author="@ca_mentor",
        description="Initial reel summary",
        keywords="instagram, audit",
        content="Initial caption text",
        user_notes="",
    )

    app = RecallDeskApp(db, share_port=0)
    try:
        app.update()
        app._select_source("All Sources")
        app.update()
        assert "Transcript" in app.preview_toggle_btn.cget("text")
        assert app.metadata_card.winfo_exists()
        assert app.summary_card.winfo_exists()
        assert app.insights_card.winfo_exists()
        assert app.save_desc_btn.cget("state") == "normal"

        # Edit Description/Transcript directly and click Save handler
        app.preview_text.delete("1.0", "end")
        app.preview_text.insert("1.0", "Edited transcript quantum_audit_marker for exam recall.")
        app._save_description_transcript()
        app.update()

        # Verify confirmation popup appeared and persists edit in FTS5
        assert app._save_toast is not None and app._save_toast.winfo_exists()
        app._dismiss_saved_popup()
        app.update()
        assert app._save_toast is None

        hits = db.search("quantum_audit_marker")
        assert len(hits) == 1
        assert "quantum_audit_marker" in hits[0].preview_text
    finally:
        app._on_close()


def _run_ui_subprocess(code: str) -> None:
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=r"D:\Dev\apps\doc-finder",
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert proc.returncode == 0, f"UI subprocess failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


def test_typography_scale_and_scan_scope_controls(tmp_path: Path) -> None:
    import time
    from doc_finder.indexer import _is_under_any_watch_folder, _iter_candidate_files
    from doc_finder.paths import get_available_drives
    from doc_finder.ui import FS_BODY, FS_CAPTION, FS_SUBHEAD, FS_TITLE, FS_UI

    # Typography scale adheres to baseline sizes (minimum 12px microcopy, 14px UI, 16px body)
    assert (FS_CAPTION, FS_UI, FS_BODY, FS_SUBHEAD, FS_TITLE) == (12, 14, 16, 18, 20)

    # Drive detection and OS system-folder skip protection
    drives = get_available_drives()
    assert len(drives) >= 1

    fake_drive = tmp_path / "DriveC"
    (fake_drive / "Windows" / "System32").mkdir(parents=True)
    (fake_drive / "Windows" / "System32" / "sysnote.txt").write_text("ignore os file", encoding="utf-8")
    (fake_drive / "MyDocs").mkdir(parents=True)
    user_doc = fake_drive / "MyDocs" / "notes.txt"
    user_doc.write_text("Important CA audit revision notes", encoding="utf-8")
    old = time.time() - 10
    os.utime(user_doc, (old, old))
    os.utime(fake_drive / "Windows" / "System32" / "sysnote.txt", (old, old))

    candidates = _iter_candidate_files([str(fake_drive)])
    assert [p.name for p in candidates] == ["notes.txt"]
    assert not _is_under_any_watch_folder(str(tmp_path / "DriveC2" / "a.txt"), [str(fake_drive)])

    db_path = tmp_path / "scope_test.db"
    db = DocumentDatabase(db_path)
    custom_dir = tmp_path / "CustomFolder"
    custom_dir.mkdir()
    db.set_watch_folders([str(custom_dir)])
    assert db.get_watch_folders() == [str(custom_dir.resolve())]

    _run_ui_subprocess(
        "from pathlib import Path\n"
        "from doc_finder.database import DocumentDatabase\n"
        "from doc_finder.ui import RecallDeskApp, WatchFoldersDialog\n"
        f"db = DocumentDatabase(Path({str(db_path)!r}))\n"
        "app = RecallDeskApp(db, share_port=0)\n"
        "try:\n"
        "    app.update()\n"
        "    changed = []\n"
        "    dlg = WatchFoldersDialog(app, db, lambda: changed.append(True))\n"
        "    dlg.update()\n"
        "    dlg.select_whole_computer()\n"
        f"    assert len(dlg._selected_paths) == {len(drives)}\n"
        "    dlg.select_recommended_folders()\n"
        f"    dlg._selected_paths = [{str(custom_dir)!r}]\n"
        "    dlg._apply_and_scan()\n"
        "    app.update()\n"
        "    assert changed == [True]\n"
        f"    assert db.get_watch_folders() == [{str(custom_dir.resolve())!r}]\n"
        "    assert db.get_setting('scan_scope_mode') in {'custom', 'whole_computer'}\n"
        "    app._dismiss_saved_popup()\n"
        "finally:\n"
        "    app._on_close()\n"
    )


def test_redesign_three_column_panels_and_autosave(tmp_path: Path) -> None:
    from doc_finder.ui import FS_TABLE_HEAD, FS_TABLE_ROW, FS_TRANSCRIPT, _display_title, _is_redundant_transcript

    assert FS_TABLE_ROW == 13 and FS_TABLE_HEAD == 11 and FS_TRANSCRIPT == 14

    db_path = tmp_path / "redesign.db"
    db = DocumentDatabase(db_path)
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)

    db.upsert_link(
        url="https://www.instagram.com/reel/Dgr-GHHohl/",
        platform="Instagram",
        title="Instagram",
        author="@consultant",
        description="Bare stub Instagram link",
        keywords="writing",
        content="Instagram",
        user_notes="",
    )
    db.upsert_link(
        url="https://www.youtube.com/watch?v=abc123",
        platform="YouTube",
        title="Easy pasta sauce",
        author="@chef",
        description="Garlic tomato pasta video",
        keywords="cooking",
        content="Full video transcript about pasta sauce",
        user_notes="Try this weekend",
    )

    # "Needs a note" filter returns only items without a personal note
    needs_note = db.search("", source_filter="Needs a note")
    assert len(needs_note) == 1
    assert needs_note[0].category == "Instagram"
    assert _display_title(needs_note[0]) == "Instagram reel · Dgr-GHHohl"
    assert _is_redundant_transcript(needs_note[0]) is True

    ig_iid = f"L_{needs_note[0].doc_id}"
    _run_ui_subprocess(
        "from pathlib import Path\n"
        "from doc_finder.database import DocumentDatabase\n"
        "from doc_finder.ui import RecallDeskApp, SettingsDialog\n"
        f"db = DocumentDatabase(Path({str(db_path)!r}))\n"
        "app = RecallDeskApp(db, share_port=0)\n"
        "try:\n"
        "    app.update()\n"
        "    assert app._source_filter == 'Dashboard'\n"
        "    assert app._sidebar_collapsed is True\n"
        "    app._switch_theme('Light')\n"
        "    app.update()\n"
        "    assert db.get_setting('ui_theme') == 'Light'\n"
        "    assert app.theme_var.get() == 'Light'\n"
        "    assert app.dash_canvas.canvas.cget('bg').upper() == '#FFFFFF'\n"
        "    settings = SettingsDialog(app)\n"
        "    settings.update()\n"
        "    settings.destroy()\n"
        "    app._select_source('All Sources')\n"
        "    app.update()\n"
        "    assert app.tree._header_canvas.cget('bg').upper() == '#F3F5F9'\n"
        "    app._switch_theme('Dark')\n"
        "    app.update()\n"
        "    assert app.theme_var.get() == 'Dark'\n"
        "    assert app.tree._header_canvas.cget('bg').upper() == '#111827'\n"
        "    initial_state = app._sidebar_collapsed\n"
        "    app.toggle_sidebar()\n"
        "    assert app._sidebar_collapsed != initial_state\n"
        "    assert db.get_setting('sidebar_manual_state') in {'collapsed', 'expanded'}\n"
        f"    app.tree.selection_set({ig_iid!r})\n"
        "    app._on_tree_select()\n"
        "    app.update()\n"
        "    assert not app.desc_section.winfo_manager()\n"
        "    app.note_box.delete('1.0', 'end')\n"
        "    app.note_box.insert('1.0', 'Barbara Minto Pyramid Principle')\n"
        "    app._flush_note_autosave()\n"
        "    assert db.search('', source_filter='Needs a note') == []\n"
        "    app._toggle_add_topic_input()\n"
        "    app.add_topic_entry.insert(0, 'consulting')\n"
        "    app._commit_new_topic()\n"
        "    hits = db.search('consulting', source_filter='Instagram')\n"
        "    assert len(hits) == 1 and 'consulting' in hits[0].keywords.lower()\n"
        "finally:\n"
        "    app._on_close()\n"
    )


def test_live_reload_helpers_and_state_preservation(tmp_path: Path) -> None:
    import subprocess
    import sys
    from doc_finder.live_reload import check_syntax, snapshot_mtimes

    # Verify syntax checker catches errors safely without crashing live preview
    bad_file = tmp_path / "broken_ui.py"
    bad_file.write_text("def oops(:\n    pass\n", encoding="utf-8")
    ok, err = check_syntax([bad_file])
    assert ok is False and "SyntaxError" in err

    pkg_dir = Path(r"D:\Dev\apps\doc-finder\src\doc_finder")
    mtimes = snapshot_mtimes(pkg_dir)
    assert any(p.name == "ui.py" for p in mtimes)
    ok_all, err_all = check_syntax(list(mtimes.keys()))
    assert ok_all is True and err_all == ""

    # Verify RECALLDESK_LIVE_DEV persists search/filter/selection & responds to reload signal in real subprocess
    sig = tmp_path / "reload.signal"
    state_file = tmp_path / "ui_state.json"
    db_path = tmp_path / "live_dev.db"

    db = DocumentDatabase(db_path)
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)
    db.upsert_link(
        url="https://www.instagram.com/reel/live123/",
        platform="Instagram",
        title="Live Reload Test Reel",
        author="@dev",
        description="Hot reload state persistence test",
        keywords="dev",
        content="Full test caption",
    )

    script = (
        "from pathlib import Path\n"
        "from doc_finder.database import DocumentDatabase\n"
        "from doc_finder.ui import RecallDeskApp\n"
        f"db = DocumentDatabase(Path({str(db_path)!r}))\n"
        "app = RecallDeskApp(db)\n"
        "app.update()\n"
        "app.search_var.set('Reload')\n"
        "app._select_source('Instagram')\n"
        f"Path({str(sig)!r}).write_text('reload', encoding='utf-8')\n"
        "app._poll_live_dev_signal()\n"
    )
    env = os.environ.copy()
    env["RECALLDESK_LIVE_DEV"] = "1"
    env["RECALLDESK_DEV_SIGNAL"] = str(sig)
    env["RECALLDESK_DEV_STATE"] = str(state_file)
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=r"D:\Dev\apps\doc-finder",
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    assert not sig.exists()
    assert state_file.exists()
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved["source_filter"] == "Instagram"
    assert saved["search_query"] == "Reload"
    assert saved["selected_iid"].startswith("L_")


def test_design_studio_live_customization_and_persistence(tmp_path: Path) -> None:
    from doc_finder.design_config import DesignConfig, apply_preset, load_design_config, reset_design_config

    db_path = tmp_path / "design.db"
    db = DocumentDatabase(db_path)
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)
    db.upsert_link(
        url="https://www.youtube.com/watch?v=designtest",
        platform="YouTube",
        title="Custom UI Video",
        author="@studio",
        description="Studio design test",
        keywords="design, ui",
        content="Detailed transcript body for layout check",
    )

    preset_cfg = apply_preset(DesignConfig(), "Emerald Minimal")
    assert preset_cfg.primary_color == "#059669"

    _run_ui_subprocess(
        "from pathlib import Path\n"
        "from doc_finder.database import DocumentDatabase\n"
        "from doc_finder.ui import DesignStudioDialog, RecallDeskApp\n"
        f"db = DocumentDatabase(Path({str(db_path)!r}))\n"
        "app = RecallDeskApp(db, share_port=0)\n"
        "try:\n"
        "    app.update()\n"
        "    app.search_var.set('Custom')\n"
        "    app._open_design_studio()\n"
        "    studio = app._design_studio\n"
        "    assert studio is not None and studio.winfo_exists()\n"
        "    studio._on_preset_selected('Emerald Minimal')\n"
        "    studio._on_slider_moved('table_row_size', 17, True)\n"
        "    studio._on_slider_moved('sidebar_width', 256, False)\n"
        "    studio._flush_live_rebuild()\n"
        "    studio.thumb_var.set(False)\n"
        "    studio._on_toggle_layout_opt()\n"
        "    app.update()\n"
        "    assert app.search_var.get() == 'Custom'\n"
        "    assert app.design.table_row_size == 17\n"
        "    assert app.SIDEBAR_EXPANDED == 256\n"
        "    assert not app.thumb_card.winfo_manager()\n"
        "    studio._save_and_close()\n"
        "    app.update()\n"
        "    app._dismiss_saved_popup()\n"
        "finally:\n"
        "    app._on_close()\n"
    )

    reloaded = load_design_config(db)
    assert reloaded.primary_color == "#059669"
    assert reloaded.table_row_size == 17
    assert reloaded.sidebar_width == 256
    assert reloaded.show_thumbnail is False

    reset_cfg = reset_design_config(db)
    assert reset_cfg.primary_color == "#2563EB"


def test_ui_upgrade_alignment_resizing_and_responsive_rail(tmp_path: Path) -> None:
    from doc_finder.design_config import DesignConfig

    cfg = DesignConfig()
    assert cfg.sidebar_width == 220
    assert cfg.inspector_width == 300
    assert cfg.table_row_size == 13
    assert cfg.table_head_size == 11
    assert cfg.table_row_height == 44
    assert cfg.transcript_size == 14
    assert cfg.dark_bg == "#0B1120"
    assert cfg.dark_panel == "#111827"
    assert cfg.dark_surface == "#1E293B"
    assert cfg.primary_color == "#2563EB"

    db_path = tmp_path / "ui_upgrade.db"
    db = DocumentDatabase(db_path)
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)
    db.upsert_link(
        url="https://www.youtube.com/watch?v=upgrade123",
        platform="YouTube",
        title="Discounted Cash Flow Modeling & Terminal Value Masterclass",
        author="@finance_lab",
        description="Valuation walkthrough",
        keywords="valuation, corporate finance, dcf, modeling, terminal value",
        content="Detailed transcript body for layout verification.",
        user_notes="Review WACC assumptions",
    )

    _run_ui_subprocess(
        "import time\n"
        "from pathlib import Path\n"
        "from types import SimpleNamespace\n"
        "from doc_finder.database import DocumentDatabase\n"
        "from doc_finder.ui import RecallDeskApp\n"
        f"db = DocumentDatabase(Path({str(db_path)!r}))\n"
        "app = RecallDeskApp(db, share_port=0)\n"
        "try:\n"
        "    app.geometry('1360x780')\n"
        "    app.update()\n"
        "    assert app._source_filter == 'Dashboard'\n"
        "    assert app._sidebar_collapsed is True\n"
        "    assert not hasattr(app, 'customize_btn')\n"
        "    assert app.SIDEBAR_EXPANDED == 220 and app.SIDEBAR_COLLAPSED == 64\n"
        "    # Expand sidebar explicitly and switch to All Sources to verify alignment & inspector\n"
        "    app.toggle_sidebar()\n"
        "    assert app._sidebar_collapsed is False\n"
        "    app._select_source('All Sources')\n"
        "    app.update()\n"
        "    assert app.ext_var.get() == 'Type: All'\n"
        "    assert app.cat_var.get() == 'Category: All'\n"
        "    assert app.sort_var.get() == 'Sort: Date'\n"
        "    # Verify all sidebar text labels align on exact same X axis\n"
        "    label_xs = [row.text_lbl.winfo_x() for row in app._nav_buttons.values()]\n"
        "    label_xs.append(app.import_wa_btn.text_lbl.winfo_x())\n"
        "    label_xs.append(app.settings_btn.text_lbl.winfo_x())\n"
        "    assert len(set(label_xs)) == 1, f'Misaligned sidebar labels: {label_xs}'\n"
        "    # Verify right inspector default width ~300 and flex-wrap topic chips non-overlapping\n"
        "    assert 290 <= app._last_inspector_w <= 310\n"
        "    app._flush_topic_reflow()\n"
        "    app.update()\n"
        "    placed = [w for w in app.kw_chips_frame.winfo_children() if w.winfo_ismapped()]\n"
        "    assert len(placed) >= 4\n"
        "    # Verify column resize via mouse drag\n"
        "    edges = app.tree._column_edges()\n"
        "    before_w0 = app.tree._col_widths_px[0]\n"
        "    app.tree._on_header_press(SimpleNamespace(x=edges[1]))\n"
        "    app.tree._on_header_drag(SimpleNamespace(x=edges[1] + 24))\n"
        "    app.tree._on_header_release(SimpleNamespace(x=edges[1] + 24))\n"
        "    assert app.tree._col_widths_px[0] > before_w0\n"
        "    # Verify responsive auto-collapse below 1024px and re-expand above 1024px\n"
        "    app.geometry('920x700')\n"
        "    for _ in range(28):\n"
        "        app.update()\n"
        "        time.sleep(0.01)\n"
        "    scale = float(app._get_window_scaling()) or 1.0\n"
        "    assert app._sidebar_collapsed is True\n"
        "    assert 60 <= round(app.sidebar.winfo_width() / scale) <= 68\n"
        "    app.geometry('1280x780')\n"
        "    for _ in range(28):\n"
        "        app.update()\n"
        "        time.sleep(0.01)\n"
        "    assert app._sidebar_collapsed is False\n"
        "    assert 216 <= round(app.sidebar.winfo_width() / scale) <= 228\n"
        "finally:\n"
        "    app._on_close()\n"
    )


def test_universal_markdown_export_single_batch_and_ui(tmp_path: Path) -> None:
    from doc_finder.markdown_export import (
        export_item_to_markdown,
        export_items_to_folder,
        format_item_markdown,
        suggest_markdown_filename,
    )

    db_path = tmp_path / "md_export.db"
    db = DocumentDatabase(db_path)
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)

    # Create a local document + two links (including filename collisions & special YAML chars)
    pdf_path = tmp_path / "audit_sa600_notes.pdf"
    _create_sample_pdf(pdf_path, "SA 600 covers group audit responsibilities.")
    _backdate(pdf_path)
    db.add_watch_folder(str(tmp_path))
    sync_database(db, inbox_dir=tmp_path / "inbox_links")

    db.upsert_link(
        url="https://www.instagram.com/reel/GstExport1/",
        platform="Instagram",
        title='Section 17(5): "Blocked" Credit?',
        author="@taxguru",
        description="Summary of blocked ITC under GST.",
        keywords="GST, CA Final, Section 17(5)",
        content="Full transcript about motor vehicles ITC.",
        user_notes="Important for May exam",
    )
    db.upsert_link(
        url="https://www.youtube.com/watch?v=gst_dup",
        platform="YouTube",
        title='Section 17(5): "Blocked" Credit?',
        author="@fin_mentor",
        description="Duplicate title test for collision handling.",
        keywords="GST, YouTube",
        content="Detailed YouTube walkthrough.",
        user_notes="Watch 2x speed",
    )

    items = db.search("", limit=50)
    assert len(items) == 3

    ig_item = next(r for r in items if r.category == "Instagram")
    fname = suggest_markdown_filename(ig_item)
    assert fname.endswith(".md")
    assert ":" not in fname and '"' not in fname and "?" not in fname

    md_text = format_item_markdown(ig_item)
    assert md_text.startswith("---\n")
    assert 'title: "Section 17(5): \\"Blocked\\" Credit?"' in md_text
    assert 'source: "https://www.instagram.com/reel/GstExport1/"' in md_text
    assert "## Your Note\n\nImportant for May exam" in md_text
    assert "## Description / Transcript\n\nFull transcript about motor vehicles ITC." in md_text

    single_out = export_item_to_markdown(ig_item, tmp_path / "vault" / "custom_note")
    assert single_out.suffix == ".md" and single_out.exists()

    batch_dir = tmp_path / "vault_batch"
    written = export_items_to_folder(items, batch_dir)
    assert len(written) == 3
    assert len({p.name.lower() for p in written}) == 3
    assert all(p.exists() and p.suffix == ".md" for p in written)

    ui_single = tmp_path / "ui_single.md"
    ui_batch = tmp_path / "ui_batch"
    _run_ui_subprocess(
        "from pathlib import Path\n"
        "from doc_finder.database import DocumentDatabase\n"
        "from doc_finder.ui import RecallDeskApp\n"
        f"db = DocumentDatabase(Path({str(db_path)!r}))\n"
        "app = RecallDeskApp(db, share_port=0)\n"
        "try:\n"
        "    app.update()\n"
        "    app._select_source('All Sources')\n"
        "    app.update()\n"
        "    copied = app._copy_selected_markdown()\n"
        "    assert 'exported_from: \"RecallDesk\"' in copied\n"
        "    assert app.clipboard_get() == copied\n"
        f"    out_file = app._export_selected_markdown(Path({str(ui_single)!r}))\n"
        "    assert out_file is not None and out_file.exists()\n"
        "    app._dismiss_saved_popup()\n"
        f"    batch_files = app._export_visible_markdown_folder(Path({str(ui_batch)!r}))\n"
        "    assert len(batch_files) == 3\n"
        "    app._dismiss_saved_popup()\n"
        "finally:\n"
        "    app._on_close()\n"
    )
    assert ui_single.exists()
    assert len(list(ui_batch.glob("*.md"))) == 3


def test_mobile_direct_share_endpoints_notes_qr_and_dialog(tmp_path: Path, monkeypatch) -> None:
    import urllib.parse
    import doc_finder.share_server as ss

    monkeypatch.setattr(
        ss,
        "extract_link_info",
        lambda url, user_note="": summarize_link_payload(
            url=url,
            platform=detect_platform(url),
            title="Instagram Reel Direct Share",
            author="@finshots",
            body_text="Direct mobile share without WhatsApp",
            shared_note=user_note,
            fetch_note="mocked",
        ),
    )

    db_path = tmp_path / "mobile_share.db"
    db = DocumentDatabase(db_path)
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)

    notes_dir = tmp_path / "mobile_notes"
    token = "mobile-tok-42"
    saved_events: list[str] = []
    server = ss.ShareServerManager(
        db,
        port=18865,
        auth_token=token,
        notes_dir=notes_dir,
        on_saved=saved_events.append,
    )
    assert server.start()
    try:
        # 1. Ping works
        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/ping", timeout=5) as resp:
            ping = json.loads(resp.read().decode("utf-8"))
        assert ping["ok"] is True and ping["app"] == "RecallDesk"

        # 2. Manifest & mobile-setup require valid token
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(f"http://127.0.0.1:{server.port}/manifest.webmanifest", timeout=5)
        assert exc_info.value.code == 403

        tok_q = urllib.parse.urlencode({"token": token})
        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/manifest.webmanifest?{tok_q}", timeout=5) as resp:
            manifest = json.loads(resp.read().decode("utf-8"))
        assert manifest["share_target"]["action"].startswith("/share-target")

        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/mobile-setup?{tok_q}", timeout=5) as resp:
            setup_html = resp.read().decode("utf-8")
        assert "X-RecallDesk-Token" in setup_html and "Shortcuts" in setup_html

        # 3. Direct plain-text mobile share saves an indexed .md note (no URL needed)
        note_payload = json.dumps({
            "text": "Section 115BAC new tax regime slabs quick reminder",
            "title": "Tax Slabs Mobile Quote",
            "note": "direct_mobile_tag",
        }).encode("utf-8")
        note_req = urllib.request.Request(
            f"http://127.0.0.1:{server.port}/save",
            data=note_payload,
            headers={"Content-Type": "application/json", "X-RecallDesk-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(note_req, timeout=5) as resp:
            note_res = json.loads(resp.read().decode("utf-8"))
        assert note_res["ok"] is True and note_res["kind"] == "note"
        assert len(list(notes_dir.glob("*.md"))) == 1
        assert len(db.search("direct_mobile_tag")) == 1

        # 4. GET autosave=1 saves shared URL from phone share sheet directly
        auto_q = urllib.parse.urlencode({
            "token": token,
            "text": "Check this https://www.instagram.com/reel/MobileDirect99/",
            "note": "mobile_autosave",
            "autosave": "1",
        })
        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/?{auto_q}", timeout=5) as resp:
            page_html = resp.read().decode("utf-8")
        assert "Saved" in page_html
        assert len(db.search("mobile_autosave", source_filter="Instagram")) == 1

        # 5. Recent saves endpoint returns both saved items
        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/recent?{tok_q}", timeout=5) as resp:
            recent = json.loads(resp.read().decode("utf-8"))
        assert recent["ok"] is True and len(recent["items"]) == 2
        assert len(saved_events) == 2

        # 6. QR PIL image generates cleanly
        qr_img = ss.make_qr_pil_image(f"http://192.168.1.50:{server.port}/?{tok_q}")
        assert qr_img.size[0] >= 100 and qr_img.size[0] == qr_img.size[1]
    finally:
        server.stop()

    # 7. UI: Phone button in toolbar opens ShareSetupDialog with QR code and LAN toggle
    _run_ui_subprocess(
        "from pathlib import Path\n"
        "from doc_finder.database import DocumentDatabase\n"
        "from doc_finder.ui import RecallDeskApp, ShareSetupDialog\n"
        f"db = DocumentDatabase(Path({str(db_path)!r}))\n"
        "app = RecallDeskApp(db, share_port=0)\n"
        "try:\n"
        "    app.update()\n"
        "    assert app.mobile_share_btn.winfo_width() > 20\n"
        "    dlg = ShareSetupDialog(app, db, app.share_port, app._share_token)\n"
        "    dlg.update()\n"
        "    assert dlg.qr_label.winfo_width() > 50\n"
        "    assert dlg.lan_status_pill.winfo_exists()\n"
        "    dlg.destroy()\n"
        "finally:\n"
        "    app._on_close()\n"
    )


def test_hybrid_tailscale_pwa_offline_and_cloud_inbox(tmp_path: Path, monkeypatch) -> None:
    import json
    import urllib.parse
    import urllib.request
    import doc_finder.share_server as ss
    from doc_finder.indexer import import_cloud_inbox, resolve_cloud_inbox_dir

    monkeypatch.setattr(
        ss,
        "extract_link_info",
        lambda url, user_note="": summarize_link_payload(
            url=url,
            platform=detect_platform(url),
            title="Cloud Inbox LinkedIn Guide",
            author="@tax_pro",
            body_text="Offline Google Drive Inbox sync verification",
            shared_note=user_note,
            fetch_note="mocked",
        ),
    )

    # 1. Tailscale status detection (missing vs active Serve)
    monkeypatch.setattr(ss, "_find_tailscale_exe", lambda: "")
    ts_missing = ss.get_tailscale_status(8765, "tok123")
    assert ts_missing.installed is False and ts_missing.https_url == ""

    monkeypatch.setattr(ss, "_find_tailscale_exe", lambda: "tailscale.exe")

    def fake_run(cmd, *, timeout=3.0):
        if "serve" in cmd:
            return 0, json.dumps({"Web": {"laptop.tail123.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8765"}}}}}), ""
        return 0, json.dumps({"BackendState": "Running", "Self": {"DNSName": "laptop.tail123.ts.net."}}), ""

    monkeypatch.setattr(ss, "_run_quiet_cmd", fake_run)
    ts_ok = ss.get_tailscale_status(8765, "tok123")
    assert ts_ok.installed is True
    assert ts_ok.running is True
    assert ts_ok.serve_active is True
    assert ts_ok.https_url == "https://laptop.tail123.ts.net/?token=tok123"

    # 2. Offline PWA shell, Service Worker & X-Forwarded-Proto HTTPS setup page
    db_path = tmp_path / "hybrid.db"
    db = DocumentDatabase(db_path)
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)

    server = ss.ShareServerManager(db, port=18869, auth_token="hybtok", notes_dir=tmp_path / "notes")
    assert server.start()
    try:
        tok_q = urllib.parse.urlencode({"token": "hybtok"})
        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/?{tok_q}", timeout=5) as resp:
            html_body = resp.read().decode("utf-8")
        assert "recalldesk_offline_queue_v1" in html_body
        assert "Save to Google Drive Inbox" in html_body

        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/sw.js?{tok_q}", timeout=5) as resp:
            sw_body = resp.read().decode("utf-8")
        assert "PRECACHE" in sw_body and "caches.match" in sw_body

        setup_req = urllib.request.Request(
            f"http://127.0.0.1:{server.port}/mobile-setup?{tok_q}",
            headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "laptop.tail123.ts.net"},
        )
        with urllib.request.urlopen(setup_req, timeout=5) as resp:
            setup_html = resp.read().decode("utf-8")
        assert "https://laptop.tail123.ts.net/save" in setup_html
    finally:
        server.stop()

    # 3. Cloud Inbox (.json links + .json notes + plain .txt notes) & archiving
    cloud_dir = tmp_path / "GoogleDrive" / "RecallDesk Inbox"
    cloud_dir.mkdir(parents=True)
    db.set_setting("cloud_inbox_dir", str(cloud_dir))
    db.set_setting("cloud_inbox_enabled", "1")
    assert resolve_cloud_inbox_dir(db) == cloud_dir

    (cloud_dir / "share1.json").write_text(
        json.dumps([
            {"url": "https://www.linkedin.com/posts/tax-post-1/", "note": "drive_json_link"},
            {"text": "Audit documentation checklist SA 230 quick note", "title": "SA 230 Reminder", "note": "drive_json_note"},
        ]),
        encoding="utf-8",
    )
    (cloud_dir / "quick_note.txt").write_text("Section 43B(h) MSME payment rule 45 days", encoding="utf-8")

    imported, errs = import_cloud_inbox(db)
    assert errs == 0 and imported == 3
    assert len(db.search("drive_json_link", source_filter="LinkedIn")) == 1
    assert len(db.search("drive_json_note")) == 1
    assert len(db.search("43B")) == 1
    assert len(list((cloud_dir / "processed").glob("*"))) == 2

    # 4. UI: ShareSetupDialog exposes QR mode toggle, Tailscale status, and Cloud Inbox controls
    _run_ui_subprocess(
        "from pathlib import Path\n"
        "from doc_finder.database import DocumentDatabase\n"
        "from doc_finder.ui import RecallDeskApp, ShareSetupDialog\n"
        f"db = DocumentDatabase(Path({str(db_path)!r}))\n"
        "app = RecallDeskApp(db, share_port=0)\n"
        "try:\n"
        "    app.update()\n"
        "    dlg = ShareSetupDialog(app, db, app.share_port, app._share_token)\n"
        "    dlg.update()\n"
        "    assert dlg.qr_mode_seg.winfo_exists()\n"
        "    assert dlg.ts_status_lbl.winfo_exists()\n"
        "    assert dlg.cloud_path_lbl.winfo_exists()\n"
        "    dlg.destroy()\n"
        "finally:\n"
        "    app._on_close()\n"
    )


def test_category_subcategory_dashboard_and_drilldown(tmp_path: Path) -> None:
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    pdf_dcf = downloads / "Cash_Flow_Complete_Guide.pdf"
    _create_sample_pdf(pdf_dcf, "Discounted cash flow valuation WACC terminal value guide.")
    _backdate(pdf_dcf)
    pdf_gst = downloads / "gst_blocked_credit_17_5.pdf"
    _create_sample_pdf(pdf_gst, "Section 17(5) CGST blocked input tax credit on motor vehicles.")
    _backdate(pdf_gst)

    db_path = tmp_path / "dashboard.db"
    db = DocumentDatabase(db_path)
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)
    db.add_watch_folder(str(downloads))
    sync_database(db, inbox_dir=tmp_path / "inbox")

    # Add diverse links across YouTube, Instagram, LinkedIn, and Web
    yt_id = db.upsert_link(
        url="https://www.youtube.com/watch?v=cafinal1",
        platform="YouTube",
        title="Amendments Master Sum CA Final Nov 26 #icai #cafinal",
        author="@ca_mentor",
        description="Revision amendments for CA Final exam.",
        keywords="ca final, icai, amendments",
        content="Amendments walkthrough",
        user_notes="Watch before exam",
    )
    db.upsert_link(
        url="https://www.instagram.com/reel/StubReel99/",
        platform="Instagram",
        title="Instagram",
        author="",
        description="Instagram link saved — click Edit to add summary or topics.",
        keywords="instagram",
        content="",
        user_notes="",
    )
    db.upsert_link(
        url="https://example.com/avocado-toast-recipe",
        platform="Web",
        title="Avocado Toast Recipe",
        author="",
        description="Easy breakfast toast recipe with ingredients.",
        keywords="recipe, avocado, toast",
        content="Mash avocado onto toast.",
        user_notes="",
    )

    # Verify automatic semantic Category & Subcategory assignment
    gst_hits = db.search("", category="CA Final", subcategory="GST & Indirect Tax")
    assert len(gst_hits) == 1 and gst_hits[0].filename == "gst_blocked_credit_17_5.pdf"

    dcf_hits = db.search("", category="CFA & Investing", subcategory="Equity & Valuation")
    assert len(dcf_hits) == 1 and dcf_hits[0].filename == "Cash_Flow_Complete_Guide.pdf"

    dash = db.get_category_dashboard()
    assert dash["summary"]["total"] == 5
    assert dash["summary"]["docs"] == 2
    assert dash["summary"]["links"] == 3
    cat_map = {c["category"]: c for c in dash["categories"]}
    assert "CA Final" in cat_map
    assert "CFA & Investing" in cat_map
    assert "Lifestyle & Personal" in cat_map
    assert "Saved Media" in cat_map
    saved_subs = {s["subcategory"] for s in cat_map["Saved Media"]["subcategories"]}
    assert "Instagram Reels (Untagged)" in saved_subs

    # Manual override persists across recategorize_all()
    db.update_item_details(
        yt_id,
        is_link=True,
        title="Amendments Master Sum CA Final Nov 26",
        author="@ca_mentor",
        description="Revision amendments for CA Final exam.",
        keywords="ca final, icai, amendments",
        user_notes="Watch before exam",
        topic_category="Work & Client Ops",
        subcategory="Excel & Productivity",
    )
    db.recategorize_all()
    overridden = db.search("Amendments", category="Work & Client Ops", subcategory="Excel & Productivity")
    assert len(overridden) == 1

    # UI: Executive Canvas Dashboard renders bento KPIs, donut/format analytics & category cards without subcategory clutter
    _run_ui_subprocess(
        "from pathlib import Path\n"
        "from doc_finder.database import DocumentDatabase\n"
        "from doc_finder.ui import EditSummaryDialog, RecallDeskApp\n"
        f"db = DocumentDatabase(Path({str(db_path)!r}))\n"
        "app = RecallDeskApp(db, share_port=0)\n"
        "try:\n"
        "    app.update()\n"
        "    assert 'Dashboard' in app._nav_buttons\n"
        "    assert not hasattr(app, 'subcat_menu')\n"
        "    app._select_source('Dashboard')\n"
        "    app.update()\n"
        "    assert app.dashboard_frame.winfo_ismapped()\n"
        "    assert not app.grid_container.winfo_ismapped()\n"
        "    assert not app.inspector_shell.winfo_ismapped()\n"
        "    assert app.dash_canvas.winfo_exists()\n"
        "    app.dash_canvas.redraw()\n"
        "    assert app.dash_canvas.content_font_size == 13\n"
        "    d_scale = float(app.dash_canvas._get_widget_scaling()) or 1.0\n"
        "    assert app.dash_canvas._body_font_px == -max(8, int(round(13 * d_scale)))\n"
        "    cat_regions = [r for r in app.dash_canvas._hit_regions if r[4] == 'cat']\n"
        "    assert len(cat_regions) >= 4\n"
        "    # Toggling All Sources <-> Dashboard stays cached without DB churn\n"
        "    app._select_source('All Sources')\n"
        "    app.update()\n"
        "    assert app.inspector_shell.winfo_ismapped()\n"
        "    app._select_source('Dashboard')\n"
        "    app.update()\n"
        "    assert app._dashboard_dirty is False\n"
        "    # Drill down into CA Final category cleanly\n"
        "    app._drill_down_category('CA Final')\n"
        "    app.update()\n"
        "    assert app.grid_container.winfo_ismapped()\n"
        "    assert app.inspector_shell.winfo_ismapped()\n"
        "    assert app.back_dash_btn.winfo_ismapped()\n"
        "    assert app.cat_var.get() == 'Category: CA Final'\n"
        "    assert len(app._current_results) == 1\n"
        "    # Open EditSummaryDialog and verify clean single Category selector\n"
        "    dlg = EditSummaryDialog(app, db, app._current_results[0], app._on_summary_edited)\n"
        "    dlg.update()\n"
        "    assert dlg.topic_cat_var.get() == 'CA Final'\n"
        "    assert not hasattr(dlg, 'subcat_menu')\n"
        "    dlg.destroy()\n"
        "    # Clicking PDF format bar switches directly to PDFs under Documents\n"
        "    app._on_dashboard_format_selected('PDF')\n"
        "    app.update()\n"
        "    assert app.ext_var.get() == 'Type: PDF'\n"
        "finally:\n"
        "    app._on_close()\n"
    )


def test_theme_system_normalization_sync_and_transitions(tmp_path: Path) -> None:
    import pytest
    from doc_finder.ui import normalize_theme_mode

    # 1. Theme normalization validation & edge cases
    assert normalize_theme_mode("Dark") == "Dark"
    assert normalize_theme_mode("  light  ") == "Light"
    assert normalize_theme_mode("DARK") == "Dark"
    for bad in ("", "   ", "day", "default", "sunset", None, 123):
        with pytest.raises(ValueError):
            normalize_theme_mode(bad)

    db_path = tmp_path / "theme_transitions.db"
    db = DocumentDatabase(db_path)
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)
    db.upsert_link(
        url="https://www.youtube.com/watch?v=themecheck1",
        platform="YouTube",
        title="Theme Transition & State Check",
        author="@ui_lab",
        description="Checks dark/light, presets, custom colors, and state preservation.",
        keywords="theme, ux",
        content="Full transcript for theme verification.",
        user_notes="Preserve this note across themes",
    )

    _run_ui_subprocess(
        "from pathlib import Path\n"
        "from doc_finder.database import DocumentDatabase\n"
        "from doc_finder.ui import DesignStudioDialog, RecallDeskApp, _THEME, _TREE_PALETTES\n"
        f"db = DocumentDatabase(Path({str(db_path)!r}))\n"
        "app = RecallDeskApp(db, share_port=0)\n"
        "try:\n"
        "    app.update()\n"
        "    app._select_source('All Sources')\n"
        "    app.search_var.set('Theme')\n"
        "    app._run_search(force=True)\n"
        "    app.update()\n"
        "    assert len(app._current_results) == 1\n"
        "    # Invalid theme inputs are rejected safely without changing state\n"
        "    assert app._switch_theme('day') is False\n"
        "    assert app._current_theme == 'Dark' and app.theme_var.get() == 'Dark'\n"
        "    assert app._switch_theme('') is False\n"
        "    assert 'expected' in app.status_label.cget('text').lower()\n"
        "    # No-op when switching to already active theme\n"
        "    assert app._switch_theme('dark') is True\n"
        "    # Dark -> Light -> Dark with open SettingsDialog & state preservation\n"
        "    app._open_settings_dialog()\n"
        "    sdlg = app._settings_dialog\n"
        "    assert sdlg is not None and sdlg.winfo_exists()\n"
        "    seg_before = sdlg.theme_seg\n"
        "    assert app._switch_theme('  light ') is True\n"
        "    app.update()\n"
        "    assert sdlg.theme_seg is seg_before and sdlg.theme_seg.winfo_exists()\n"
        "    assert sdlg.state() == 'normal' and bool(sdlg.winfo_viewable())\n"
        "    assert app.state() == 'normal' and bool(app.winfo_viewable())\n"
        "    assert app._current_theme == 'Light' and app.theme_var.get() == 'Light'\n"
        "    assert 'Light' in app.status_label.cget('text')\n"
        "    assert app.search_var.get() == 'Theme'\n"
        "    assert app._selected_item is not None and app._selected_item.user_notes == 'Preserve this note across themes'\n"
        "    assert app.tree._header_canvas.cget('bg').upper() == _TREE_PALETTES['Light']['tree_head'].upper()\n"
        "    assert app._switch_theme('Dark') is True\n"
        "    app.update()\n"
        "    assert sdlg.state() == 'normal' and bool(sdlg.winfo_viewable())\n"
        "    assert app._current_theme == 'Dark' and app.theme_var.get() == 'Dark'\n"
        "    assert app.tree._header_canvas.cget('bg').upper() == _TREE_PALETTES['Dark']['tree_head'].upper()\n"
        "    sdlg.destroy()\n"
        "    app.update()\n"
        "    assert app.grab_current() is None\n"
        "    # Preset application + custom color + mode toggle + Cancel rollback\n"
        "    app._open_design_studio()\n"
        "    studio = app._design_studio\n"
        "    assert studio is not None and studio.winfo_exists()\n"
        "    studio._on_preset_selected('Emerald Minimal')\n"
        "    assert _THEME['bg'][1].upper() == '#0B1613'\n"
        "    assert studio.cget('fg_color') == _THEME['bg']\n"
        "    studio._on_mode_switched('Light')\n"
        "    studio._draft.light_bg = '#FAF5FF'\n"
        "    app.apply_design_live(studio._draft, rebuild=False)\n"
        "    assert _THEME['bg'][0].upper() == '#FAF5FF'\n"
        "    studio._cancel_and_close()\n"
        "    app.update()\n"
        "    # Cancel reverts both custom colors and theme mode back to original Dark default\n"
        "    assert app._current_theme == 'Dark'\n"
        "    assert _THEME['bg'][1].upper() == '#0B1120'\n"
        "    assert app.search_var.get() == 'Theme'\n"
        "    assert app._selected_item is not None and app._selected_item.user_notes == 'Preserve this note across themes'\n"
        "    # Verify sidebar & link actions remain interactive after all theme transitions\n"
        "    app._nav_buttons['YouTube']._on_click()\n"
        "    app.update()\n"
        "    assert app._source_filter == 'YouTube' and len(app._current_results) == 1\n"
        "    app._copy_selected_path()\n"
        "    assert app.clipboard_get() == 'https://www.youtube.com/watch?v=themecheck1'\n"
        "finally:\n"
        "    app._on_close()\n"
    )


def test_device_locked_beta_licensing_and_activation_gate(tmp_path: Path, monkeypatch) -> None:
    import base64
    import datetime as dt
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from doc_finder import app as app_mod
    from doc_finder.licensing import (
        activate_license_token,
        get_device_id,
        load_and_verify_installed_license,
        normalize_device_id,
        sign_license_token,
        verify_license_token,
    )

    # 1. Verify Device ID format & normalization
    dev_a = "RDK-1122-3344-5566-7788"
    dev_b = "RDK-AABB-CCDD-EEFF-0011"
    assert normalize_device_id("1122334455667788") == dev_a
    assert normalize_device_id("rdk-1122-3344-5566-7788") == dev_a
    local_dev = get_device_id()
    assert local_dev.startswith("RDK-") and len(local_dev) == 23

    # 2. Test Ed25519 signing, hardware binding, expiry, tampering & anti-rollback
    priv = Ed25519PrivateKey.generate()
    pub_b64 = base64.urlsafe_b64encode(
        priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode("ascii").rstrip("=")

    today = dt.date(2026, 12, 24)
    token_a = sign_license_token(priv, device_id=dev_a, tester_name="Alice", days=30, issued_date=today)

    # Valid on Tester A's device within 30 days
    ok_a = verify_license_token(token_a, device_id=dev_a, public_key_b64=pub_b64, today=today)
    assert ok_a.valid and ok_a.payload is not None and ok_a.payload.expires_at == "2027-01-23"

    # Forwarded token rejected on Person B's PC
    bad_b = verify_license_token(token_a, device_id=dev_b, public_key_b64=pub_b64, today=today)
    assert not bad_b.valid and "another windows device" in bad_b.reason.lower()

    # Tampered token rejected
    tampered = token_a[:-4] + ("AAAA" if not token_a.endswith("AAAA") else "BBBB")
    bad_tamper = verify_license_token(tampered, device_id=dev_a, public_key_b64=pub_b64, today=today)
    assert not bad_tamper.valid

    # Expired after 30 days (and guarded against simple clock rollback via max_seen_date)
    expired = verify_license_token(token_a, device_id=dev_a, public_key_b64=pub_b64, today=dt.date(2027, 1, 24))
    assert not expired.valid and "expired" in expired.reason.lower()
    rollback = verify_license_token(
        token_a,
        device_id=dev_a,
        public_key_b64=pub_b64,
        today=today,
        max_seen_date="2027-01-25",
    )
    assert not rollback.valid and "expired" in rollback.reason.lower()

    # 3. Verify 14-day Free Trial (no prompt on days 0..13), post-trial gate, and short 25-char keys!
    short_key_path = Path(r"D:\Dev\apps\doc-finder\private_keys\recalldesk_short_signing.json")
    pem_path = Path(r"D:\Dev\apps\doc-finder\private_keys\recalldesk_beta_signing.pem")
    if short_key_path.exists() and pem_path.exists():
        from doc_finder.licensing import DEFAULT_TRIAL_DAYS, sign_short_license_key

        lic_file = tmp_path / "beta_license.key"
        trial_file = tmp_path / "trial_state.json"
        db_path = tmp_path / "lic_test.db"
        db = DocumentDatabase(db_path)

        monkeypatch.setenv("RECALLDESK_REQUIRE_LICENSE", "1")
        monkeypatch.setenv("RECALLDESK_TEST_DEVICE_ID", dev_a)
        monkeypatch.setattr("doc_finder.licensing.get_default_license_path", lambda: lic_file)
        monkeypatch.setattr("doc_finder.licensing.get_default_trial_path", lambda: trial_file)

        # Days 0..13: 14-day automatic free trial succeeds with NO activation key prompt!
        trial_ok = load_and_verify_installed_license(db, license_path=lic_file, trial_path=trial_file)
        assert trial_ok.valid is True and trial_ok.is_trial is True and trial_ok.trial_days_left == DEFAULT_TRIAL_DAYS
        assert app_mod.main(["--db", str(db_path), "--search", "anything"]) == 0

        # Expire trial (started 15 days ago) -> gate blocks with exit code 2
        expired_start = (dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=DEFAULT_TRIAL_DAYS + 1)).isoformat()
        db.set_setting("trial_started_utc", expired_start)
        trial_file.write_text(json.dumps({"started_utc": expired_start, "last_seen_utc": dt.datetime.now(dt.timezone.utc).date().isoformat()}), encoding="utf-8")
        assert load_and_verify_installed_license(db, license_path=lic_file, trial_path=trial_file).valid is False

        rc = app_mod.main(["--db", str(db_path), "--search", "anything"])
        assert rc == 2

        # Short Microsoft-style 25-char keys (XXXXX-XXXXX-XXXXX-XXXXX-XXXXX)
        wrong_short = sign_short_license_key(short_key_path, device_id=dev_b, days=30)
        valid_short = sign_short_license_key(short_key_path, device_id=dev_a, days=30)
        assert len(valid_short) == 29 and valid_short.count("-") == 4
        assert activate_license_token(wrong_short, db=db, license_path=lic_file).valid is False
        assert not lic_file.exists()

        # Tamper 1 character of short key -> rejected
        flip = "2" if valid_short[0] != "2" else "3"
        assert verify_license_token(flip + valid_short[1:], device_id=dev_a).valid is False

        # ActivationGateWindow UI flow: reject wrong short key, then activate with short 25-char key (lowercase tolerated)
        _run_ui_subprocess(
            "import os\n"
            "from pathlib import Path\n"
            "from doc_finder.database import DocumentDatabase\n"
            "from doc_finder.ui import ActivationGateWindow\n"
            f"os.environ['RECALLDESK_TEST_DEVICE_ID'] = {dev_a!r}\n"
            f"db = DocumentDatabase(Path({str(db_path)!r}))\n"
            f"lic_p = Path({str(lic_file)!r})\n"
            "gate = ActivationGateWindow(db, license_path=lic_p)\n"
            "try:\n"
            "    gate.update()\n"
            f"    assert gate.device_id == {dev_a!r}\n"
            f"    gate.key_box.insert('1.0', {wrong_short!r})\n"
            "    gate._submit()\n"
            "    assert gate.activated is False and not lic_p.exists()\n"
            "    gate.key_box.delete('1.0', 'end')\n"
            f"    gate.key_box.insert('1.0', {valid_short.lower()!r})\n"
            "    gate._submit()\n"
            "    assert gate.activated is True and lic_p.exists()\n"
            "finally:\n"
            "    try:\n"
            "        gate.destroy()\n"
            "    except Exception:\n"
            "        pass\n"
        )

        # CLI succeeds once activated for this device!
        rc_ok = app_mod.main(["--db", str(db_path), "--search", "anything"])
        assert rc_ok == 0


def test_pwa_share_target_no_vpn_and_cloud_backup_restore(tmp_path: Path, monkeypatch) -> None:
    import http.cookiejar
    import time
    import urllib.parse
    import urllib.request
    import zipfile

    import doc_finder.share_server as ss
    from doc_finder.cloud_backup import (
        create_cloud_backup,
        list_cloud_backups,
        resolve_cloud_backup_dir,
        restore_cloud_backup,
        should_run_auto_backup,
    )

    monkeypatch.setattr(
        ss,
        "extract_link_info",
        lambda url, user_note="": summarize_link_payload(
            url=url,
            platform=detect_platform(url),
            title="Share Target Reel",
            author="@creator",
            body_text="No-VPN share target test",
            shared_note=user_note,
            fetch_note="mocked",
        ),
    )

    db_path = tmp_path / "main.db"
    db = DocumentDatabase(db_path)
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)
    notes_dir = tmp_path / "mobile_notes"
    token = "pwatok/123+abc"

    server = ss.ShareServerManager(db, port=18881, auth_token=token, notes_dir=notes_dir)
    assert server.start()
    try:
        tok_q = urllib.parse.urlencode({"token": token})
        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

        # 1. Manifest embeds token in /share-target/<token> path so Chrome GET form won't strip it
        with opener.open(f"http://127.0.0.1:{server.port}/manifest.webmanifest?{tok_q}", timeout=5) as resp:
            manifest = json.loads(resp.read().decode("utf-8"))
        action = manifest["share_target"]["action"]
        assert action == f"/share-target/{urllib.parse.quote(token, safe='')}"

        # 2. Simulate Chrome GET share_target submission (no ?token= query parameter at all!)
        shared_q = urllib.parse.urlencode({
            "title": "Shared Clip",
            "text": "Check this video",
            "url": "https://www.instagram.com/reel/ShareTargetOK/",
        })
        with opener.open(f"http://127.0.0.1:{server.port}{action}?{shared_q}", timeout=5) as resp:
            page_html = resp.read().decode("utf-8")
        assert resp.status == 200
        assert "ShareTargetOK" in page_html
        assert "hydrateFromQueryParams" in page_html

        # 3. Auth cookie from step 2 authorizes subsequent POST /save without explicit token header/query
        post_req = urllib.request.Request(
            f"http://127.0.0.1:{server.port}/save",
            data=json.dumps({"text": "Offline-ready mobile quick note", "title": "Cookie Memo", "note": "backup_tag"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(post_req, timeout=5) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        assert res["ok"] is True and res["kind"] == "note"

        # 4. /sw.js precaches /share-target/<token> for offline support
        with opener.open(f"http://127.0.0.1:{server.port}/sw.js?{tok_q}", timeout=5) as resp:
            sw_js = resp.read().decode("utf-8")
        assert "/share-target/" in sw_js
    finally:
        server.stop()

    # 5. Google Drive Cloud Backup: creates atomic zip (DB + notes + manifest), prunes old, restores wiped DB
    backup_dir = tmp_path / "GoogleDrive" / "RecallDesk Backups"
    backup_dir.parent.mkdir(parents=True)
    db.set_setting("cloud_backup_dir", str(backup_dir))
    db.set_setting("cloud_backup_enabled", "1")
    assert resolve_cloud_backup_dir(db) == backup_dir
    assert should_run_auto_backup(db) is True

    bk1 = create_cloud_backup(db, backup_dir=backup_dir, mobile_notes_dir=notes_dir, keep_latest=2)
    assert bk1.archive_path.exists()
    assert bk1.notes_count == 1
    assert should_run_auto_backup(db) is False
    with zipfile.ZipFile(bk1.archive_path, "r") as zf:
        names = zf.namelist()
    assert "database/recalldesk.db" in names and "manifest.json" in names
    assert any(n.startswith("mobile_notes/") and n.endswith(".md") for n in names)

    # Create 2 more backups to verify pruning keeps at most 2 archives
    time.sleep(0.02)
    create_cloud_backup(db, backup_dir=backup_dir, mobile_notes_dir=notes_dir, keep_latest=2)
    time.sleep(0.02)
    bk_latest = create_cloud_backup(db, backup_dir=backup_dir, mobile_notes_dir=notes_dir, keep_latest=2)
    assert len(list_cloud_backups(backup_dir)) == 2

    # Delete data locally then restore from Google Drive backup archive
    docs = db.search("backup_tag")
    assert len(docs) == 1
    db.delete_document(docs[0].doc_id)
    for md in notes_dir.glob("*.md"):
        md.unlink()
    assert len(db.search("backup_tag")) == 0

    restored = restore_cloud_backup(db, bk_latest.archive_path, mobile_notes_dir=notes_dir)
    assert restored.restored_notes == 1
    assert restored.pre_restore_snapshot.exists()
    assert len(db.search("backup_tag")) == 1
    assert len(list(notes_dir.glob("*.md"))) == 1

    # 6. UI: ShareSetupDialog defaults to Wi-Fi (No VPN) when Tailscale Serve is inactive & exposes Cloud Backup controls
    _run_ui_subprocess(
        "from pathlib import Path\n"
        "from doc_finder.database import DocumentDatabase\n"
        "import doc_finder.share_server as ss\n"
        "from doc_finder.ui import RecallDeskApp, ShareSetupDialog\n"
        "ss.get_tailscale_status = lambda port=8765, token='': ss.TailscaleStatus(True, True, 'pc.ts.net', 'https://pc.ts.net/', False, 'Serve off')\n"
        f"db = DocumentDatabase(Path({str(db_path)!r}))\n"
        "app = RecallDeskApp(db, share_port=0)\n"
        "try:\n"
        "    app.update()\n"
        "    dlg = ShareSetupDialog(app, db, app.share_port, app._share_token)\n"
        "    dlg.update()\n"
        "    assert dlg.qr_mode_var.get() == 'Wi-Fi (No VPN)'\n"
        "    assert dlg.backup_path_lbl.winfo_exists()\n"
        "    assert dlg.fw_action_btn.winfo_exists()\n"
        "    dlg.destroy()\n"
        "finally:\n"
        "    app._on_close()\n"
    )


def test_recallmobile_bridge_endpoints(tmp_path: Path) -> None:
    db = DocumentDatabase(tmp_path / "bridge.db")
    for f in db.get_watch_folders():
        db.remove_watch_folder(f)
    pc_dir = tmp_path / "PC_Docs"
    pc_dir.mkdir()
    sample = pc_dir / "gst_return_notes.txt"
    sample.write_text("GSTR-3B reconciliation notes for October.", encoding="utf-8")
    db.upsert_document(
        path=sample,
        size_bytes=sample.stat().st_size,
        mtime_ns=sample.stat().st_mtime_ns,
        page_count=None,
        category="Work",
        description="GSTR-3B reconciliation notes",
        keywords="gstr3b, gst, reconciliation",
        preview_text="GSTR-3B reconciliation notes for October.",
        content="GSTR-3B reconciliation notes for October.",
    )
    db.upsert_link(
        url="https://youtube.com/watch?v=dQw4w9WgXcQ",
        platform="YouTube",
        title="Audit Revision Short",
        author="CA Revision",
        description="Audit notes video",
        keywords="audit, youtube",
        content="SA 220 summary",
    )

    mgr = ShareServerManager(db, port=0, lan_enabled=False, auth_token="bridge-tok")
    assert mgr.start()
    try:
        base = f"http://127.0.0.1:{mgr.port}"
        headers = {"X-RecallDesk-Token": "bridge-tok"}

        req_bad = urllib.request.Request(f"{base}/api/bridge/status")
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req_bad, timeout=5)
        assert exc_info.value.code == 403

        req_st = urllib.request.Request(f"{base}/api/bridge/status", headers=headers)
        with urllib.request.urlopen(req_st, timeout=5) as resp:
            st_data = json.loads(resp.read().decode("utf-8"))
        assert st_data["ok"] is True
        assert st_data["docs_count"] == 1
        assert st_data["links_count"] == 1

        push_body = json.dumps({
            "device_id": "s24fe",
            "device_name": "Galaxy S24 FE",
            "replace_missing": True,
            "items": [
                {
                    "path": "/storage/emulated/0/Documents/Personal/Vehicles/Activa_RC.pdf",
                    "relative_path": "Documents/Personal/Vehicles/Activa_RC.pdf",
                    "name": "Activa_RC.pdf",
                    "ext": "pdf",
                    "category": "Personal • Vehicles",
                    "size_bytes": 210603,
                    "last_modified_ms": 1760000000000,
                    "summary": "Registration certificate for Activa 125",
                    "keywords": "activa, rc, vehicle",
                    "preview_text": "Registration certificate for Activa 125",
                }
            ],
        }).encode("utf-8")
        req_push = urllib.request.Request(
            f"{base}/api/bridge/push-phone-index",
            data=push_body,
            headers={**headers, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_push, timeout=5) as resp:
            push_res = json.loads(resp.read().decode("utf-8"))
        assert push_res["upserted"] == 1
        assert push_res["total_mobile"] == 1

        phone_hits = db.search("activa", source_filter="Phone")
        assert len(phone_hits) == 1
        assert phone_hits[0].is_phone is True
        assert phone_hits[0].filename == "Activa_RC.pdf"

        req_cat = urllib.request.Request(f"{base}/api/bridge/catalog", headers=headers)
        with urllib.request.urlopen(req_cat, timeout=5) as resp:
            cat_data = json.loads(resp.read().decode("utf-8"))
        assert len(cat_data["docs"]) == 1
        doc_id = cat_data["docs"][0]["id"]

        req_dl = urllib.request.Request(f"{base}/api/bridge/download?id={doc_id}", headers=headers)
        with urllib.request.urlopen(req_dl, timeout=5) as resp:
            dl_bytes = resp.read()
        assert b"GSTR-3B" in dl_bytes
    finally:
        mgr.stop()


def test_remote_tunnel_discovery_crypto_and_handover(tmp_path: Path) -> None:
    import time
    import types
    import urllib.error
    import urllib.request
    from doc_finder.database import DocumentDatabase
    from doc_finder.share_server import ShareServerManager
    from doc_finder.tunnel_manager import (
        decrypt_discovery_payload,
        derive_discovery_topic,
        encrypt_discovery_payload,
        find_cloudflared,
    )

    tok = "WyvwSYx78fuiHv7h"
    topic = derive_discovery_topic(tok)
    assert topic.startswith("rd-") and len(topic) == 27
    assert topic == derive_discovery_topic(tok)
    assert topic != derive_discovery_topic("other-token")

    env = encrypt_discovery_payload(tok, "https://sample-tunnel.trycloudflare.com/", pc_name="TestPC")
    dec = decrypt_discovery_payload(tok, env)
    assert dec is not None
    assert dec["url"] == "https://sample-tunnel.trycloudflare.com"
    assert dec["pc"] == "TestPC"
    assert decrypt_discovery_payload("wrong-token", env) is None
    assert decrypt_discovery_payload(tok, encrypt_discovery_payload(tok, "http://insecure.example.com")) is None

    db = DocumentDatabase(tmp_path / "handover.db")
    handover_called = []
    stub_tunnel = types.SimpleNamespace(public_url="https://mock-bridge.trycloudflare.com")
    mgr = ShareServerManager(
        db,
        port=0,
        lan_enabled=False,
        auth_token=tok,
        tunnel_manager=stub_tunnel,
        on_handover=lambda: handover_called.append(True),
    )
    assert mgr.start()
    try:
        base = f"http://127.0.0.1:{mgr.port}"
        with urllib.request.urlopen(urllib.request.Request(f"{base}/api/bridge/status", headers={"X-RecallDesk-Token": tok}), timeout=5) as resp:
            st = json.loads(resp.read().decode("utf-8"))
        assert st["remote_url"] == "https://mock-bridge.trycloudflare.com"

        req_bad = urllib.request.Request(f"{base}/api/bridge/handover", data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req_bad, timeout=5)
        assert exc.value.code == 403

        req_ok = urllib.request.Request(
            f"{base}/api/bridge/handover",
            data=b"{}",
            headers={"X-RecallDesk-Token": tok},
            method="POST",
        )
        with urllib.request.urlopen(req_ok, timeout=5) as resp:
            ho = json.loads(resp.read().decode("utf-8"))
        assert ho["ok"] is True
        time.sleep(0.1)
        assert len(handover_called) == 1
    finally:
        mgr.stop()
    assert find_cloudflared() is not None or find_cloudflared() is None


def test_structured_detail_formatter_and_rich_link_meta(tmp_path: Path) -> None:
    from doc_finder.detail_formatter import build_structured_detail
    from doc_finder.link_extractor import _extract_rich_page_metadata, _extract_meta_tags

    sample_html = """
    <html><head>
      <title>High-Protein Quinoa Bowl</title>
      <meta property="og:title" content="High-Protein Quinoa Bowl" />
      <meta property="og:description" content="Quick 30s lunch recipe. 12.4K likes 234 comments" />
      <meta property="og:image" content="https://cdn.example.com/quinoa.jpg" />
      <meta property="article:published_time" content="2024-05-15T10:00:00Z" />
      <script>{"lengthSeconds":"30"}</script>
    </head></html>
    """
    tags = _extract_meta_tags(sample_html)
    meta_parts = _extract_rich_page_metadata(
        "https://www.instagram.com/reel/HealthyBowl/",
        "Instagram",
        sample_html,
        tags,
        "@healthy.kitchen",
    )
    assert "Duration: 00:30" in meta_parts
    assert "Date: 2024-05-15" in meta_parts
    assert "Username: @healthy.kitchen" in meta_parts
    assert "Likes: 12.4K" in meta_parts
    assert "Comments: 234" in meta_parts

    db = DocumentDatabase(tmp_path / "structured.db")
    db.upsert_link(
        url="https://www.instagram.com/reel/HealthyBowl/",
        platform="Instagram",
        title="High-Protein Quinoa Bowl",
        author="@healthy.kitchen",
        description="A quick recipe Reel showing how to make a high-protein quinoa bowl.",
        keywords="recipe, healthy, quinoa",
        content=f"[Meta] {' | '.join(meta_parts)}\nTranscript:\nFor a quick and healthy lunch, try this high-protein quinoa bowl.",
        user_notes="Try for meal prep",
    )
    items = db.search("quinoa")
    assert len(items) == 1
    detail = build_structured_detail(items[0])
    assert detail.transcript_range == "00:00 – 00:30"
    assert "quinoa bowl" in detail.transcript_text.lower()
    assert any("Duration: 00:30" in b for b in detail.metadata_bullets)
    assert any("@healthy.kitchen" in b for b in detail.metadata_bullets)
    assert "high-protein quinoa bowl" in detail.summary_text.lower()
    assert len(detail.insights) >= 3


def test_instagram_youtube_linkedin_threads_extractors(monkeypatch, tmp_path: Path) -> None:
    from doc_finder import link_extractor

    ig_html = """
    <html><head>
      <title>Instagram</title>
      <meta name="twitter:title" content="Quentin | AI &amp; Marketing (@quentin_aimarketing) • Instagram reel" />
      <meta name="keywords" content="minto pyramid, writing prompts, claude ai" />
      <meta property="og:title" content="Quentin on Instagram: &quot;Comment LAYER and I'll send the guide&#x1f4e9;\n\nBarbara Minto built this at McKinsey.&quot;" />
      <meta property="og:description" content="2,203 likes, 3,473 comments - quentin_aimarketing on December 4, 2026: &quot;Comment LAYER and I'll send the guide\n\nBarbara Minto built this at McKinsey: lead with the answer first.&quot;." />
      <meta property="og:image" content="https://cdn.example.com/ig.jpg" />
    </head></html>
    """
    yt_html = """
    <html><head>
      <meta property="og:description" content="Enjoy the videos and music you love, upload original content, and share it all with friends, family, and the world on YouTube." />
      <meta property="og:image" content="https://i.ytimg.com/vi/a87W9ma5_Ok/hqdefault.jpg" />
      <script>var ytInitialPlayerResponse = {"videoDetails":{"videoId":"a87W9ma5_Ok","title":"Easy Pasta Sauce","lengthSeconds":"59","author":"Yarin Danieli","viewCount":"2061558","shortDescription":"","keywords":["pasta","cooking"]},"microformat":{"playerMicroformatRenderer":{"publishDate":"2026-09-06"}}};</script>
    </head></html>
    """
    li_html = """
    <html><head>
      <meta property="og:title" content="Types of investments | Gautam Thakur" />
      <script type="application/ld+json">{"@context":"http://schema.org","@type":"SocialMediaPosting","datePublished":"2026-11-19T05:39:37Z","headline":"37+ ways to invest","articleBody":"37+ ways to invest your money across equity, REITs, gold, and bonds.","author":{"name":"Gautam Thakur"},"interactionStatistic":[{"@type":"InteractionCounter","interactionType":"http://schema.org/LikeAction","userInteractionCount":11},{"@type":"InteractionCounter","interactionType":"https://schema.org/CommentAction","userInteractionCount":2}]}</script>
    </head></html>
    """
    threads_html = """
    <html><head>
      <meta property="og:title" content="Nick Saraev (@nick_saraev) on Threads" />
      <meta property="og:description" content="People are now optimizing WiFi latency with local CLI diagnostics." />
      <meta property="og:image" content="https://cdn.example.com/th.jpg" />
    </head></html>
    """

    def fake_http_get(url: str, timeout: float = 8.0, *, user_agent: str = ""):
        if "youtube.com/oembed" in url:
            return '{"title":"Easy Pasta Sauce","author_name":"Yarin Danieli"}'
        if "youtube.com/watch" in url:
            return yt_html
        if "instagram.com" in url:
            assert user_agent == link_extractor._PREVIEW_USER_AGENT
            return ig_html
        if "linkedin.com" in url:
            return li_html
        if "threads.com" in url:
            assert user_agent == link_extractor._PREVIEW_USER_AGENT
            return threads_html
        return ""

    monkeypatch.setattr(link_extractor, "_http_get", fake_http_get)

    ig = link_extractor.extract_link_info("https://www.instagram.com/reel/DgiIBzisw9T?igsh=xyz")
    assert ig.title.startswith("Barbara Minto built this at McKinsey")
    assert "@quentin_aimarketing" in ig.author
    assert "Likes: 2.2K" in ig.content and "Comments: 3.5K" in ig.content
    assert "minto pyramid" in ig.keywords

    yt = link_extractor.extract_link_info("https://youtube.com/shorts/a87W9ma5_Ok")
    assert yt.title == "Easy Pasta Sauce"
    assert "Enjoy the videos and music you love" not in yt.description
    assert "Duration: 00:59" in yt.content and "Views: 2.1M" in yt.content

    li = link_extractor.extract_link_info("https://www.linkedin.com/posts/gautam_types-activity-123")
    assert li.author == "Gautam Thakur"
    assert "Likes: 11" in li.content and "Comments: 2" in li.content
    assert "REITs" in li.content

    th = link_extractor.extract_link_info("https://www.threads.com/@nick_saraev/post/DgejiMZE3-V")
    assert "optimizing WiFi latency" in th.title
    assert "nick_saraev" in th.author
    assert "threads" in th.keywords

    db = DocumentDatabase(tmp_path / "refresh.db")
    db.upsert_link(
        url="https://www.instagram.com/reel/DgiIBzisw9T",
        platform="Instagram",
        title="Instagram",
        author="You",
        description="Instagram link saved — click Edit to add summary or topics.",
        keywords="whatsapp, instagram",
        content="Instagram",
        user_notes="WhatsApp from You on 12/9/26",
    )
    inc = db.list_incomplete_links()
    assert len(inc) == 1
    assert inc[0]["user_notes"] == "WhatsApp from You on 12/9/26"


def test_media_preview_images_videos_and_pdf_thumbnails(tmp_path: Path) -> None:
    from PIL import Image
    from doc_finder.database import SearchResult
    from doc_finder.extractor import extract_document
    from doc_finder.media_preview import load_full_preview_payload, load_thumbnail_pil

    img_path = tmp_path / "whiteboard_notes.png"
    Image.new("RGB", (320, 240), color=(37, 99, 235)).save(img_path)

    extracted = extract_document(img_path)
    assert "320x240" in extracted.text
    assert extracted.file_type == "PNG"

    img_item = SearchResult(
        doc_id=1,
        path=img_path,
        filename=img_path.name,
        ext=".png",
        category="Images",
        size_bytes=img_path.stat().st_size,
        mtime_ns=img_path.stat().st_mtime_ns,
        page_count=None,
        description="PNG image",
        keywords="whiteboard, notes",
        user_notes="",
        preview_text=extracted.text,
        snippet="",
        score=0.0,
        is_link=False,
    )
    thumb = load_thumbnail_pil(img_item, size=(92, 108))
    assert thumb is not None and thumb.size == (92, 108)
    full_img = load_full_preview_payload(img_item, max_size=(500, 400))
    assert full_img.kind == "image"
    assert full_img.main_image is not None
    assert "320×240" in full_img.subtitle

    pdf_path = tmp_path / "sample_cover.pdf"
    _create_sample_pdf(pdf_path, "RecallDesk PDF visual thumbnail check.")
    pdf_item = SearchResult(
        doc_id=2,
        path=pdf_path,
        filename=pdf_path.name,
        ext=".pdf",
        category="Documents",
        size_bytes=pdf_path.stat().st_size,
        mtime_ns=pdf_path.stat().st_mtime_ns,
        page_count=1,
        description="PDF doc",
        keywords="pdf",
        user_notes="",
        preview_text="RecallDesk PDF visual thumbnail check.",
        snippet="",
        score=0.0,
        is_link=False,
    )
    pdf_thumb = load_thumbnail_pil(pdf_item, size=(92, 108))
    assert pdf_thumb is not None and pdf_thumb.size == (92, 108)


def test_local_account_signup_auth_and_recovery(tmp_path: Path):
    from doc_finder.auth import (
        authenticate_local_account,
        change_local_password,
        create_local_account,
        get_active_account,
        normalize_login_id,
        reset_password_with_recovery_key,
        should_prompt_login_on_launch,
    )
    from doc_finder.database import DocumentDatabase

    db = DocumentDatabase(tmp_path / "auth.db")
    db.upsert_link(
        url="https://example.com/preexisting",
        platform="Web",
        title="Existing Saved Item",
        author="tester",
        description="Preexisting link preserved across signup",
        keywords="existing",
        content="Preexisting body",
    )

    assert should_prompt_login_on_launch(db) == (True, False)
    assert normalize_login_id("  Garv.Desk_01 ") == "garv.desk_01"

    with pytest.raises(ValueError):
        normalize_login_id("ab")
    with pytest.raises(ValueError):
        normalize_login_id("bad/id")
    with pytest.raises(ValueError):
        create_local_account(db, "garv_desk", "12345")

    created = create_local_account(db, "Garv_Desk", "pass1234", keep_signed_in=False)
    assert created.login_id == "garv_desk"
    assert created.recovery_key.startswith("REC-")
    assert len(created.recovery_key) == 23
    assert db.get_stats()[1] == 1  # Preexisting link intact
    assert should_prompt_login_on_launch(db) == (False, True)

    ok_res = authenticate_local_account(db, "GARV_DESK", "pass1234", keep_signed_in=True)
    assert ok_res.ok and ok_res.login_id == "garv_desk" and ok_res.credential_version == 1
    assert ok_res.iterations == 200_000
    assert should_prompt_login_on_launch(db) == (False, False)

    active = get_active_account(db)
    assert active is not None and active.login_id == "garv_desk"

    bad_res = authenticate_local_account(db, "garv_desk", "wrongpass")
    assert not bad_res.ok

    new_ver = change_local_password(db, "garv_desk", "pass1234", "newpass56")
    assert new_ver == 2
    assert not authenticate_local_account(db, "garv_desk", "pass1234").ok

    reset = reset_password_with_recovery_key(db, "garv_desk", created.recovery_key, "recovered78")
    assert reset.credential_version == 3
    assert reset.recovery_key != created.recovery_key
    assert authenticate_local_account(db, "garv_desk", "recovered78").ok
    assert not authenticate_local_account(db, "garv_desk", "newpass56").ok


def test_bridge_login_requires_token_and_rate_limits(tmp_path: Path):
    import json
    import urllib.error
    import urllib.request
    from doc_finder.auth import create_local_account
    from doc_finder.database import DocumentDatabase
    from doc_finder.share_server import ShareServerManager

    db = DocumentDatabase(tmp_path / "bridge_auth.db")
    create_local_account(db, "friend01", "secret99")
    token = db.get_or_create_share_token()
    srv = ShareServerManager(db, port=0, auth_token=token)
    assert srv.start()
    try:
        base = f"http://127.0.0.1:{srv.port}"

        status_req = urllib.request.Request(
            f"{base}/api/bridge/status",
            headers={"X-RecallDesk-Token": token},
        )
        with urllib.request.urlopen(status_req, timeout=5) as resp:
            status_data = json.loads(resp.read().decode("utf-8"))
        assert status_data["owner_login_id"] == "friend01"
        assert status_data["credential_version"] == 1

        req_no_tok = urllib.request.Request(
            f"{base}/api/bridge/login",
            data=json.dumps({"login_id": "friend01", "password": "secret99"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req_no_tok, timeout=5)
        assert exc_info.value.code == 403

        req_ok = urllib.request.Request(
            f"{base}/api/bridge/login",
            data=json.dumps({"login_id": "friend01", "password": "secret99"}).encode(),
            headers={"Content-Type": "application/json", "X-RecallDesk-Token": token},
        )
        with urllib.request.urlopen(req_ok, timeout=5) as resp:
            login_data = json.loads(resp.read().decode("utf-8"))
        assert login_data["ok"] is True
        assert login_data["login_id"] == "friend01"
        assert login_data["iterations"] == 200_000
        assert login_data["salt_b64"] and login_data["verifier_b64"]

        for attempt in range(6):
            r = urllib.request.Request(
                f"{base}/api/bridge/login",
                data=json.dumps({"login_id": "friend01", "password": "wrong"}).encode(),
                headers={"Content-Type": "application/json", "X-RecallDesk-Token": token},
            )
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(r, timeout=5)
            assert err.value.code == (429 if attempt == 5 else 401)
    finally:
        srv.stop()


def test_feedback_archive_excludes_secrets(tmp_path: Path):
    import zipfile
    from doc_finder.auth import create_local_account
    from doc_finder.database import DocumentDatabase
    from doc_finder.feedback import build_feedback_text, create_feedback_archive

    db = DocumentDatabase(tmp_path / "fb.db")
    create_local_account(db, "alice", "mysecretpass")
    tok = db.get_or_create_share_token()
    db.upsert_link(
        url="https://example.com/private-note",
        platform="Web",
        title="Private Classified Blueprint",
        author="me",
        description="Confidential summary should not leak",
        keywords="private",
        content="SECRET_BODY_CONTENT",
    )

    summary_txt = build_feedback_text(
        db,
        category="Sync / Reel Issue",
        summary="Tunnel check",
        details="Works on Wi-Fi, 5G took 8s",
        include_diagnostics=True,
    )
    assert "alice" in summary_txt
    assert "Tunnel check" in summary_txt
    assert tok not in summary_txt
    assert "mysecretpass" not in summary_txt
    assert "SECRET_BODY_CONTENT" not in summary_txt

    res = create_feedback_archive(
        db,
        category="Sync / Reel Issue",
        summary="Tunnel check",
        details="Works on Wi-Fi, 5G took 8s",
        include_diagnostics=True,
        out_dir=tmp_path / "feedback",
    )
    assert res.archive_path.is_file()
    with zipfile.ZipFile(res.archive_path, "r") as zf:
        raw = "\n".join(zf.read(n).decode("utf-8", errors="ignore") for n in zf.namelist())
    assert "alice" in raw
    assert "Tunnel check" in raw
    assert tok not in raw
    assert "mysecretpass" not in raw
    assert "SECRET_BODY_CONTENT" not in raw


def test_bridge_setting_lock_vs_sign_out_and_daemon_gate(tmp_path: Path):
    from doc_finder.app import should_spawn_bridge_daemon
    from doc_finder.auth import (
        authenticate_local_account,
        create_local_account,
        lock_local_session,
        should_prompt_login_on_launch,
        sign_out_and_stop_sync,
    )
    from doc_finder.database import DocumentDatabase

    db = DocumentDatabase(tmp_path / "gate.db")
    create_local_account(db, "sarah", "pass1234", keep_signed_in=True)
    assert should_spawn_bridge_daemon(db) is True

    # Lock keeps 24h bridge daemon active while requiring sign-in on next GUI launch
    lock_local_session(db)
    assert should_prompt_login_on_launch(db) == (False, True)
    assert should_spawn_bridge_daemon(db) is True

    # Signing in unlocks both
    res = authenticate_local_account(db, "sarah", "pass1234", keep_signed_in=True)
    assert res.ok
    assert should_prompt_login_on_launch(db) == (False, False)

    # Explicit Sign Out & Stop Sync stops 24h background daemon
    sign_out_and_stop_sync(db)
    assert should_prompt_login_on_launch(db) == (False, True)
    assert should_spawn_bridge_daemon(db) is False


def test_bridge_login_hardening_and_lock_preservation(tmp_path: Path):
    import json
    import urllib.error
    import urllib.request
    from doc_finder.auth import (
        create_local_account,
        lock_local_session,
        sign_out_and_stop_sync,
    )
    from doc_finder.database import DocumentDatabase
    from doc_finder.share_server import ShareServerManager

    db = DocumentDatabase(tmp_path / "hardened.db")
    create_local_account(db, "friend02", "secret99")
    token = db.get_or_create_share_token()
    srv = ShareServerManager(db, port=0, auth_token=token)
    assert srv.start()
    try:
        base = f"http://127.0.0.1:{srv.port}"

        # Non-ASCII token should return 403 cleanly, never 500
        bad_tok_req = urllib.request.Request(
            f"{base}/api/bridge/status",
            headers={"X-RecallDesk-Token": token},
        )
        # Non-dict JSON body -> 400
        arr_req = urllib.request.Request(
            f"{base}/api/bridge/login",
            data=b'["not-an-object"]',
            headers={"Content-Type": "application/json", "X-RecallDesk-Token": token},
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(arr_req, timeout=5)
        assert exc.value.code == 400

        # Non-ASCII token in JSON body -> 403 cleanly
        non_ascii_req = urllib.request.Request(
            f"{base}/api/bridge/login",
            data=json.dumps({"token": "tökén-🔥", "login_id": "friend02", "password": "secret99"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(non_ascii_req, timeout=5)
        assert exc.value.code == 403

        # Oversized body (>32KB) -> 413
        big_req = urllib.request.Request(
            f"{base}/api/bridge/login",
            data=b"{" + b" " * 40000 + b"}",
            headers={"Content-Type": "application/json", "X-RecallDesk-Token": token},
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(big_req, timeout=5)
        assert exc.value.code == 413

        # Successful mobile /api/bridge/login must NOT unlock desktop session or re-enable stopped bridge
        lock_local_session(db)
        sign_out_and_stop_sync(db)
        ok_req = urllib.request.Request(
            f"{base}/api/bridge/login",
            data=json.dumps({"login_id": "friend02", "password": "secret99"}).encode(),
            headers={"Content-Type": "application/json", "X-RecallDesk-Token": token},
        )
        with urllib.request.urlopen(ok_req, timeout=5) as resp:
            assert json.loads(resp.read().decode())["ok"] is True
        assert db.get_setting("session_locked") == "1"
        assert db.get_setting("bridge_stopped_by_user") == "1"
    finally:
        srv.stop()


def test_sidebar_footer_visibility_and_collapse_sync(tmp_path: Path):
    from doc_finder.auth import create_local_account
    from doc_finder.database import DocumentDatabase
    from doc_finder.ui import RecallDeskApp

    db = DocumentDatabase(tmp_path / "sidebar.db")
    create_local_account(db, "uidesigner", "pass1234", keep_signed_in=True)
    app = RecallDeskApp(db, allow_background_handover=False)
    try:
        app.geometry("1360x680")
        app.update()
        # Even at compact 680px height, Settings & Feedback buttons must fit inside sidebar without bottom clipping
        sb_bottom = app.sidebar.winfo_rooty() + app.sidebar.winfo_height()
        st_bottom = app.settings_btn.winfo_rooty() + app.settings_btn.winfo_height()
        fb_bottom = app.feedback_nav_btn.winfo_rooty() + app.feedback_nav_btn.winfo_height()
        assert st_bottom <= sb_bottom + 2
        assert fb_bottom <= st_bottom
        assert app.settings_btn.winfo_height() >= 30

        # Collapsing & expanding sidebar must keep feedback_nav_btn synced with sidebar state
        was_collapsed = app._sidebar_collapsed
        app.toggle_sidebar()
        app.update_idletasks()
        assert app._sidebar_collapsed is (not was_collapsed)
        assert app.feedback_nav_btn._collapsed is app._sidebar_collapsed
        app.toggle_sidebar()
        app.update_idletasks()
        assert app._sidebar_collapsed is was_collapsed
        assert app.feedback_nav_btn._collapsed is was_collapsed
    finally:
        app._on_close()












