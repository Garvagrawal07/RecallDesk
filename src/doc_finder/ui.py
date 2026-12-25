"""RecallDesk — Three-column Knowledge & Reference Hub UI."""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from tkinter import Menu, Toplevel, colorchooser, filedialog, font as tkfont, messagebox

import customtkinter as ctk
from PIL import Image

from doc_finder.auth import (
    authenticate_local_account,
    change_local_password,
    create_local_account,
    get_active_account,
    lock_local_session,
    regenerate_recovery_key,
    reset_password_with_recovery_key,
    should_prompt_login_on_launch,
    sign_out_and_stop_sync,
)
from doc_finder.categorizer import (
    CATEGORY_ACCENTS,
    get_all_categories,
)
from doc_finder.cloud_backup import (
    BACKUP_GLOB,
    create_cloud_backup,
    resolve_cloud_backup_dir,
    restore_cloud_backup,
    should_run_auto_backup,
)
from doc_finder.dashboard_view import ExecutiveDashboardCanvas
from doc_finder.database import DEFAULT_DB_PATH, DocumentDatabase, SearchResult
from doc_finder.detail_formatter import build_structured_detail
from doc_finder.design_config import (
    DESIGN_SETTING_KEY,
    THEME_PRESETS,
    DesignConfig,
    apply_preset,
    load_design_config,
    reset_design_config,
    save_design_config,
)
from doc_finder.feedback import (
    FEEDBACK_CATEGORIES,
    build_feedback_text,
    create_feedback_archive,
)
from doc_finder.icon_gen import ICON_ICO_PATH, ICON_PNG_PATH, generate_app_icons
from doc_finder.link_extractor import extract_link_info
from doc_finder.media_preview import load_full_preview_payload, load_thumbnail_pil
from doc_finder.licensing import (
    activate_license_token,
    get_device_id,
    load_and_verify_installed_license,
)
from doc_finder.indexer import (
    DEFAULT_LINK_INBOX_DIR,
    import_cloud_inbox,
    resolve_cloud_inbox_dir,
    sync_database,
)
from doc_finder.link_extractor import parse_shared_input
from doc_finder.markdown_export import (
    export_item_to_markdown,
    export_items_to_folder,
    format_item_markdown,
    suggest_markdown_filename,
)
from doc_finder.paths import (
    get_available_drives,
    get_default_cloud_backup_dir,
    get_default_cloud_inbox_dir,
    get_default_watch_folders,
)
from doc_finder.share_server import (
    DEFAULT_SHARE_PORT,
    ShareServerManager,
    enable_tailscale_serve,
    ensure_windows_firewall_rule,
    get_bookmarklet_code,
    get_lan_hostname,
    get_lan_ip,
    get_tailscale_status,
    is_windows_firewall_port_allowed,
    make_qr_pil_image,
    save_link_from_payload,
)
from doc_finder.table_widget import RecallTable
from doc_finder.tunnel_manager import TunnelManager
from doc_finder.whatsapp_importer import import_whatsapp_chat


ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

FONT_FAMILY = "Segoe UI"
FS_TITLE = 20     # Headings / brand / modal titles
FS_SUBHEAD = 18   # Detail panel heading / confirmation heading
FS_BODY = 16      # Primary body copy & search text
FS_UI = 14        # Controls, buttons, nav items, note box, form labels
FS_CAPTION = 12   # Metadata, microcopy, badges, section captions
FS_TABLE_ROW = 13  # Core table rows (13px readable default)
FS_TABLE_HEAD = 11 # Core table headers (11px uppercase)
FS_TRANSCRIPT = 14 # Inspector transcript/description content

# Unified Light / Dark Theme Tokens (Light first, Dark second)
_DEFAULT_CFG = DesignConfig()
_THEME = _DEFAULT_CFG.to_theme_dict()
_TREE_PALETTES = _DEFAULT_CFG.to_tree_palettes()

_VALID_THEME_MODES: dict[str, str] = {
    "dark": "Dark",
    "light": "Light",
}


def normalize_theme_mode(mode: object) -> str:
    """Validate and normalize a theme mode name to 'Dark' or 'Light'."""
    if not isinstance(mode, str):
        raise ValueError(f"Theme mode must be a string ('Dark' or 'Light'), got {type(mode).__name__}")
    cleaned = mode.strip().lower()
    if cleaned in _VALID_THEME_MODES:
        return _VALID_THEME_MODES[cleaned]
    raise ValueError(f"Unsupported theme mode: {mode!r} (expected 'Dark' or 'Light')")


_CTK_THEME_ATTRS: tuple[str, ...] = (
    "fg_color",
    "text_color",
    "border_color",
    "hover_color",
    "button_color",
    "button_hover_color",
    "selected_color",
    "selected_hover_color",
    "unselected_color",
    "unselected_hover_color",
    "progress_color",
    "placeholder_text_color",
    "dropdown_fg_color",
    "dropdown_hover_color",
    "dropdown_text_color",
    "segmented_button_fg_color",
    "segmented_button_selected_color",
    "segmented_button_selected_hover_color",
    "segmented_button_unselected_color",
    "segmented_button_unselected_hover_color",
)


def _set_win32_titlebar_mode(window: Any, color_mode: str) -> None:
    """Update Windows DWM dark/light titlebar in-place without calling withdraw() or super().update()."""
    if os.name != "nt":
        return
    try:
        if not window.winfo_exists():
            return
        value = 1 if str(color_mode).strip().lower() == "dark" else 0
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id()) or window.winfo_id()
        for attr in (20, 19):
            res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd,
                attr,
                ctypes.byref(ctypes.c_int(value)),
                ctypes.sizeof(ctypes.c_int(value)),
            )
            if res == 0:
                break
        ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020)
    except Exception:
        pass


class _SafeCTkToplevel(ctk.CTkToplevel):
    """CTkToplevel subclass that updates Win32 DWM titlebar without hiding/withdrawing modal windows."""

    def _windows_set_titlebar_color(self, color_mode: str) -> None:
        self._deactivate_windows_window_header_manipulation = True
        try:
            self.after(20, lambda m=color_mode: _set_win32_titlebar_mode(self, m))
        except Exception:
            pass

    def destroy(self) -> None:
        try:
            self.grab_release()
        except Exception:
            pass
        super().destroy()


def _recolor_ctk_widget_tree(root_widget: Any, old_theme: dict[str, Any]) -> None:
    """Recursively update CTk widgets matching old_theme tokens in-place without destroying any widget."""
    if root_widget is None:
        return
    try:
        if not root_widget.winfo_exists():
            return
    except Exception:
        return

    reverse_map: dict[Any, str] = {}
    for tok, val in old_theme.items():
        if val not in reverse_map:
            reverse_map[val] = tok

    def _visit(w: Any) -> None:
        if isinstance(w, (ctk.CTk, ctk.CTkToplevel, ctk.CTkBaseClass, ctk.CTkScrollableFrame)):
            updates: dict[str, Any] = {}
            for attr in _CTK_THEME_ATTRS:
                try:
                    cur = w.cget(attr)
                except Exception:
                    continue
                if isinstance(cur, list):
                    cur = tuple(cur)
                tok = reverse_map.get(cur)
                if tok is not None and _THEME.get(tok) != cur:
                    updates[attr] = _THEME[tok]
            if updates:
                try:
                    w.configure(**updates)
                except Exception:
                    pass
        try:
            children = w.winfo_children()
        except Exception:
            children = []
        for child in children:
            if w is root_widget or not isinstance(child, (ctk.CTkToplevel, Toplevel)):
                _visit(child)

    _visit(root_widget)

_THUMB_COLORS = {
    "Instagram": "#A2226A",
    "YouTube": "#C2272D",
    "LinkedIn": "#0A66C2",
    "Web": "#0F766E",
    "Finance / Tax": "#1D4CC0",
    "CA / Audit / Law": "#2459D6",
    "Study / Notes": "#4F46E5",
    "Spreadsheet / Data": "#15803D",
    "Presentation": "#B45309",
}

_SHORTCODE_RE = re.compile(r"/(?:reel|reels|p|tv|shorts)/([A-Za-z0-9_-]{4,})")


def _resolve_font_family(preferred: str = "Auto (Figtree / Segoe UI)") -> str:
    try:
        available = {f.lower(): f for f in tkfont.families()}
        if preferred and not preferred.startswith("Auto"):
            if preferred.lower() in available:
                return available[preferred.lower()]
        if "figtree" in available:
            return available["figtree"]
    except Exception:
        pass
    return "Segoe UI"


def _available_ui_fonts() -> list[str]:
    candidates = ["Auto (Figtree / Segoe UI)", "Segoe UI", "Figtree", "Calibri", "Arial", "Verdana", "Georgia", "Consolas"]
    try:
        installed = {f.lower() for f in tkfont.families()}
        filtered = [candidates[0]] + [f for f in candidates[1:] if f.lower() in installed]
        return filtered if len(filtered) > 1 else ["Auto (Figtree / Segoe UI)", "Segoe UI"]
    except Exception:
        return ["Auto (Figtree / Segoe UI)", "Segoe UI"]


def _apply_body_spacing(textbox: ctk.CTkTextbox) -> None:
    """Apply ~1.45x line height spacing to multiline body textboxes."""
    try:
        textbox._textbox.configure(spacing1=2, spacing2=5, spacing3=2)
    except Exception:
        pass


def _apply_transcript_spacing(textbox: ctk.CTkTextbox) -> None:
    """Apply ~1.55x line height spacing to smaller transcript/description textboxes."""
    try:
        textbox._textbox.configure(spacing1=2, spacing2=6, spacing3=2)
    except Exception:
        pass


def _cubic_bezier_y(t: float, x1: float = 0.4, y1: float = 0.0, x2: float = 0.2, y2: float = 1.0) -> float:
    """Approximate CSS cubic-bezier(0.4, 0, 0.2, 1) easing value for normalized time t in [0, 1]."""
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    # Solve x(u) = t via 6 Newton/bisection steps, then evaluate y(u)
    lo, hi = 0.0, 1.0
    u = t
    for _ in range(8):
        inv = 1.0 - u
        x_u = 3.0 * inv * inv * u * x1 + 3.0 * inv * u * u * x2 + u * u * u
        if x_u < t:
            lo = u
        else:
            hi = u
        u = 0.5 * (lo + hi)
    inv = 1.0 - u
    return 3.0 * inv * inv * u * y1 + 3.0 * inv * u * u * y2 + u * u * u


class _NavRow(ctk.CTkFrame):
    """Pixel-aligned sidebar item with fixed 20x20 icon box, 12px gap, and safe word-wrap."""

    def __init__(
        self,
        master,
        *,
        glyph: str,
        label: str,
        font_family: str,
        font_size: int,
        caption_size: int,
        corner_radius: int,
        command,
        has_count: bool = False,
        app: RecallDeskApp,
    ) -> None:
        super().__init__(
            master,
            height=34,
            corner_radius=corner_radius,
            fg_color="transparent",
            cursor="hand2",
        )
        self._app = app
        self._command = command
        self._has_count = has_count
        self._active = False
        self._collapsed = False
        self._base_fg: str | tuple[str, str] = "transparent"
        self._base_text: str | tuple[str, str] = _THEME["text"]

        self.icon_box = ctk.CTkFrame(
            self,
            width=20,
            height=20,
            corner_radius=0,
            fg_color="transparent",
        )
        self.icon_box.pack_propagate(False)

        self.icon_lbl = ctk.CTkLabel(
            self.icon_box,
            text=glyph,
            width=20,
            height=20,
            anchor="center",
            fg_color="transparent",
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=font_family, size=font_size),
        )
        self.icon_lbl.place(relx=0.5, rely=0.5, anchor="center")

        self.text_lbl = ctk.CTkLabel(
            self,
            text=label,
            anchor="w",
            justify="left",
            wraplength=self._compute_wrap_px(),
            fg_color="transparent",
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=font_family, size=font_size),
        )

        self.count_lbl: ctk.CTkLabel | None = None
        if has_count:
            self.count_lbl = ctk.CTkLabel(
                self,
                text="",
                width=32,
                anchor="e",
                fg_color="transparent",
                text_color=_THEME["muted"],
                font=ctk.CTkFont(family=font_family, size=caption_size),
            )

        self._apply_expanded_packing()

        widgets = [self, self.icon_box, self.icon_lbl, self.text_lbl]
        if self.count_lbl is not None:
            widgets.append(self.count_lbl)
        for w in widgets:
            w.bind("<Enter>", self._on_enter, add="+")
            w.bind("<Leave>", self._on_leave, add="+")
            w.bind("<Button-1>", self._on_click, add="+")
            w.configure(cursor="hand2")
            app._tooltips.append(_Tooltip(w, label, app))

    def _compute_wrap_px(self) -> int:
        sb_w = int(getattr(self._app, "SIDEBAR_EXPANDED", 220))
        reserve = 104 if self._has_count else 74
        return max(96, sb_w - reserve)

    def _apply_expanded_packing(self) -> None:
        self.pack_propagate(True)
        self.icon_box.place_forget()
        self.text_lbl.configure(wraplength=self._compute_wrap_px())
        self.icon_box.pack(side="left", padx=(10, 0), pady=6)
        self.text_lbl.pack(side="left", fill="x", expand=True, padx=(10, 4), pady=6)
        if self.count_lbl is not None:
            self.count_lbl.pack(side="right", padx=(0, 8), pady=6)

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = collapsed
        self.icon_box.pack_forget()
        self.text_lbl.pack_forget()
        if self.count_lbl is not None:
            self.count_lbl.pack_forget()
        if collapsed:
            self.pack_propagate(False)
            super().configure(width=40, height=34)
            self.icon_box.place(relx=0.5, rely=0.5, anchor="center")
        else:
            super().configure(width=max(136, int(getattr(self._app, "SIDEBAR_EXPANDED", 220)) - 24))
            self._apply_expanded_packing()

    def set_active(self, active: bool) -> None:
        self._active = active
        if active:
            self._base_fg = _THEME["selected"]
            self._base_text = _THEME["accent_text"]
        else:
            self._base_fg = "transparent"
            self._base_text = _THEME["text"]
        super().configure(fg_color=self._base_fg)
        self.icon_lbl.configure(text_color=self._base_text)
        self.text_lbl.configure(text_color=self._base_text)

    def refresh_theme(self) -> None:
        self.set_active(self._active)
        if self.count_lbl is not None:
            self.count_lbl.configure(text_color=_THEME["muted"])

    def configure(self, **kwargs) -> None:
        if "fg_color" in kwargs:
            self._base_fg = kwargs["fg_color"]
        if "text_color" in kwargs:
            tc = kwargs.pop("text_color")
            self._base_text = tc
            self.icon_lbl.configure(text_color=tc)
            self.text_lbl.configure(text_color=tc)
        if kwargs:
            super().configure(**kwargs)

    def _on_enter(self, _e=None) -> None:
        if not self._active:
            super().configure(fg_color=_THEME["surface"])

    def _on_leave(self, _e=None) -> None:
        super().configure(fg_color=self._base_fg)

    def _on_click(self, _e=None) -> None:
        if callable(self._command):
            self._command()


def _set_windows_app_id() -> None:
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("garv.recalldesk.enterprise.2")
    except Exception:
        pass


def _format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def _format_mtime(mtime_ns: int) -> str:
    dt = datetime.fromtimestamp(mtime_ns / 1_000_000_000)
    return dt.strftime("%d %b %Y")


def _display_title(item: SearchResult) -> str:
    """Return a clean non-generic title (never bare 'Instagram')."""
    raw = (item.filename or "").strip()
    if not item.is_link:
        return raw or item.path.name

    if raw.lower() not in {"", "instagram", "youtube", "linkedin", "web", "link", "saved link"}:
        return raw

    note = " ".join((item.user_notes or "").split()).strip()
    if note:
        return note[:72] + ("…" if len(note) > 72 else "")

    m = _SHORTCODE_RE.search(item.url or "")
    if m:
        kind = "reel" if "/reel" in (item.url or "").lower() else "post"
        return f"{item.category} {kind} · {m.group(1)}"

    return f"{item.category} link"


def _is_redundant_transcript(item: SearchResult) -> bool:
    """Hide transcript section when it merely repeats the source/platform name."""
    txt = (item.preview_text or "").strip().lower()
    if not txt:
        return True
    if txt in {
        item.category.lower(),
        f"{item.category.lower()} link",
        f"{item.category.lower()} post",
        f"{item.category.lower()} reel",
        _display_title(item).lower(),
    }:
        return True
    return False


def _single_line_summary(item: SearchResult) -> str:
    raw = (
        item.snippet.replace("«", "[").replace("»", "]")
        if item.snippet
        else (item.user_notes.strip() or item.description)
    )
    clean = " ".join(raw.split())
    return clean[:160] + ("…" if len(clean) > 160 else "")


class _Tooltip:
    """Small hover tooltip for collapsed sidebar icon buttons."""

    def __init__(self, widget, text: str, app: RecallDeskApp) -> None:
        self.widget = widget
        self.text = text
        self.app = app
        self._after_id: str | None = None
        self._win: ctk.CTkToplevel | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress-1>", self._hide, add="+")

    def _schedule(self, _e=None) -> None:
        if not getattr(self.app, "_sidebar_collapsed", False):
            return
        self._cancel()
        self._after_id = self.widget.after(320, self._show)

    def _cancel(self) -> None:
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _show(self) -> None:
        self._after_id = None
        if not getattr(self.app, "_sidebar_collapsed", False) or not self.widget.winfo_exists():
            return
        try:
            x = self.widget.winfo_rootx() + self.widget.winfo_width() + 8
            y = self.widget.winfo_rooty() + 4
        except Exception:
            return
        win = _SafeCTkToplevel(self.widget)
        win._deactivate_windows_window_header_manipulation = True
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.geometry(f"+{x}+{y}")
        lbl = ctk.CTkLabel(
            win,
            text=self.text,
            corner_radius=8,
            padx=10,
            pady=4,
            fg_color=("#131A2A", "#22335C"),
            text_color="#EEF2FA",
            font=ctk.CTkFont(family=self.app._font_family, size=FS_CAPTION, weight="bold"),
        )
        lbl.pack()
        self._win = win

    def _hide(self, _e=None) -> None:
        self._cancel()
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None


class WatchFoldersDialog(_SafeCTkToplevel):
    """Modal dialog for choosing specific folders, drives, or a whole-computer scan."""

    def __init__(self, master: RecallDeskApp, db: DocumentDatabase, on_changed) -> None:
        super().__init__(master)
        self.master_app = master
        self.db = db
        self.on_changed = on_changed
        ff = master._font_family
        self.configure(fg_color=_THEME["bg"])
        self.title("RecallDesk — Scan Scope (Folders & Drives)")
        self.geometry("760x620")
        self.minsize(660, 540)
        self.transient(master)
        self.grab_set()
        if ICON_ICO_PATH.exists():
            self.after(150, lambda: self.iconbitmap(str(ICON_ICO_PATH)))

        self._selected_paths: list[str] = list(self.db.get_watch_folders())
        self._available_drives: list[tuple[str, str]] = get_available_drives()
        self._drive_vars: dict[str, ctk.BooleanVar] = {}

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.pack(side="bottom", fill="x", padx=20, pady=(8, 16))
        ctk.CTkButton(
            btn_row,
            text="Save & Scan Now",
            height=36,
            corner_radius=10,
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            command=self._apply_and_scan,
        ).pack(side="left")
        ctk.CTkButton(
            btn_row,
            text="+ Add Specific Folder…",
            height=36,
            corner_radius=10,
            fg_color=_THEME["panel"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_UI),
            command=self._add_folder,
        ).pack(side="left", padx=(10, 0))
        ctk.CTkButton(
            btn_row,
            text="Cancel",
            width=96,
            height=36,
            corner_radius=10,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_UI),
            command=self.destroy,
        ).pack(side="right")

        ctk.CTkLabel(
            self,
            text="Scan Scope: Folders, Drives & Computer",
            font=ctk.CTkFont(family=ff, size=FS_TITLE, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=20, pady=(16, 4))
        ctk.CTkLabel(
            self,
            text="Choose preset folders, toggle specific drives, or run a whole-computer scan (OS/system folders are skipped automatically).",
            wraplength=700,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_UI),
            text_color=_THEME["muted"],
        ).pack(anchor="w", padx=20, pady=(0, 12))

        preset_card = ctk.CTkFrame(
            self,
            corner_radius=10,
            fg_color=_THEME["panel"],
            border_width=1,
            border_color=_THEME["border"],
        )
        preset_card.pack(fill="x", padx=20, pady=(0, 12))
        ctk.CTkLabel(
            preset_card,
            text="QUICK SCOPE PRESETS",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            text_color=_THEME["muted"],
        ).pack(anchor="w", padx=12, pady=(8, 6))

        preset_row = ctk.CTkFrame(preset_card, fg_color="transparent")
        preset_row.pack(fill="x", padx=12, pady=(0, 10))
        ctk.CTkButton(
            preset_row,
            text="Recommended (Downloads & Documents)",
            height=34,
            corner_radius=10,
            font=ctk.CTkFont(family=ff, size=FS_UI),
            fg_color=_THEME["selected"],
            hover_color=_THEME["selected"],
            text_color=_THEME["accent_text"],
            command=self.select_recommended_folders,
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            preset_row,
            text="Whole Computer Scan (All Drives)",
            height=34,
            corner_radius=10,
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            fg_color=("#DCFCE7", "#14532D"),
            hover_color=("#BBF7D0", "#166534"),
            text_color=("#15803D", "#4ADE80"),
            command=self.select_whole_computer,
        ).pack(side="left")

        drives_card = ctk.CTkFrame(
            self,
            corner_radius=10,
            fg_color=_THEME["panel"],
            border_width=1,
            border_color=_THEME["border"],
        )
        drives_card.pack(fill="x", padx=20, pady=(0, 12))
        ctk.CTkLabel(
            drives_card,
            text="DRIVES ON THIS COMPUTER",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            text_color=_THEME["muted"],
        ).pack(anchor="w", padx=12, pady=(8, 6))

        drives_grid = ctk.CTkFrame(drives_card, fg_color="transparent")
        drives_grid.pack(fill="x", padx=12, pady=(0, 10))
        for idx, (drive_root, label) in enumerate(self._available_drives):
            var = ctk.BooleanVar(value=self._has_path(drive_root))
            self._drive_vars[drive_root] = var
            ctk.CTkCheckBox(
                drives_grid,
                text=f"{drive_root}  ({label})",
                variable=var,
                font=ctk.CTkFont(family=ff, size=FS_UI),
                text_color=_THEME["text"],
                fg_color=_THEME["primary"],
                command=lambda d=drive_root: self._on_drive_toggled(d),
            ).grid(row=idx // 2, column=idx % 2, sticky="w", padx=(0, 24), pady=4)

        ctk.CTkLabel(
            self,
            text="ACTIVE FOLDERS & DRIVES TO INDEX",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            text_color=_THEME["muted"],
        ).pack(anchor="w", padx=20, pady=(2, 4))

        self.list_frame = ctk.CTkScrollableFrame(
            self,
            height=150,
            corner_radius=10,
            fg_color=_THEME["panel"],
            border_width=1,
            border_color=_THEME["border"],
        )
        self.list_frame.pack(fill="both", expand=True, padx=20, pady=(0, 6))

        self.scope_summary_lbl = ctk.CTkLabel(
            self,
            text="",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            text_color=_THEME["muted"],
            anchor="w",
        )
        self.scope_summary_lbl.pack(fill="x", padx=20, pady=(0, 2))

        self._render()

    @staticmethod
    def _norm_key(path_str: str) -> str:
        clean = str(Path(path_str).resolve())
        return clean.lower() if os.name == "nt" else clean

    def _has_path(self, target: str) -> bool:
        key = self._norm_key(target)
        return any(self._norm_key(p) == key for p in self._selected_paths)

    def _sync_drive_checkboxes(self) -> None:
        for drive_root, var in self._drive_vars.items():
            var.set(self._has_path(drive_root))

    def _on_drive_toggled(self, drive_root: str) -> None:
        if self._drive_vars[drive_root].get():
            if not self._has_path(drive_root):
                self._selected_paths.append(drive_root)
        else:
            key = self._norm_key(drive_root)
            self._selected_paths = [p for p in self._selected_paths if self._norm_key(p) != key]
        self._render()

    def select_recommended_folders(self) -> None:
        self._selected_paths = get_default_watch_folders()
        self._sync_drive_checkboxes()
        self._render()

    def select_whole_computer(self) -> None:
        self._selected_paths = [root for root, _label in self._available_drives]
        self._sync_drive_checkboxes()
        self._render()

    def _render(self) -> None:
        ff = self.master_app._font_family
        for child in self.list_frame.winfo_children():
            child.destroy()

        all_drives = {self._norm_key(d) for d, _ in self._available_drives}
        selected_keys = {self._norm_key(p) for p in self._selected_paths}
        if not self._selected_paths:
            self.scope_summary_lbl.configure(text="Mode: No folders selected (documents will not be scanned).")
        elif all_drives and all_drives.issubset(selected_keys):
            self.scope_summary_lbl.configure(
                text=f"Mode: Whole Computer Scan ({len(all_drives)} drives selected; OS/system folders auto-skipped)."
            )
        else:
            self.scope_summary_lbl.configure(
                text=f"Mode: Custom Scope ({len(self._selected_paths)} folder/drive location(s) selected)."
            )

        if not self._selected_paths:
            ctk.CTkLabel(
                self.list_frame,
                text="No folders or drives selected. Pick a drive above or click '+ Add Specific Folder…'.",
                font=ctk.CTkFont(family=ff, size=FS_UI),
                text_color=_THEME["muted"],
            ).pack(anchor="w", padx=12, pady=12)
            return

        for folder in self._selected_paths:
            row = ctk.CTkFrame(
                self.list_frame,
                corner_radius=8,
                fg_color=_THEME["surface"],
                border_width=1,
                border_color=_THEME["border"],
            )
            row.pack(fill="x", pady=4, padx=4)
            ctk.CTkLabel(
                row,
                text=folder,
                anchor="w",
                font=ctk.CTkFont(family=ff, size=FS_UI),
                text_color=_THEME["text"],
            ).pack(side="left", fill="x", expand=True, padx=12, pady=6)
            ctk.CTkButton(
                row,
                text="Remove",
                width=82,
                height=28,
                corner_radius=8,
                font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
                fg_color="transparent",
                border_width=1,
                border_color="#DC2626",
                text_color=("#DC2626", "#F87171"),
                hover_color=("#FEE2E2", "#450A0A"),
                command=lambda f=folder: self._remove_folder(f),
            ).pack(side="right", padx=8, pady=5)

    def _add_folder(self) -> None:
        chosen = filedialog.askdirectory(parent=self, title="Select Folder or Drive to Watch")
        if chosen and not self._has_path(chosen):
            self._selected_paths.append(str(Path(chosen).resolve()))
            self._sync_drive_checkboxes()
            self._render()

    def _remove_folder(self, folder: str) -> None:
        key = self._norm_key(folder)
        self._selected_paths = [p for p in self._selected_paths if self._norm_key(p) != key]
        self._sync_drive_checkboxes()
        self._render()

    def _apply_and_scan(self) -> None:
        normalized = self.db.set_watch_folders(self._selected_paths)
        all_drives = {self._norm_key(d) for d, _ in self._available_drives}
        selected_keys = {self._norm_key(p) for p in normalized}
        mode = "whole_computer" if (all_drives and all_drives.issubset(selected_keys)) else "custom"
        self.db.set_setting("scan_scope_mode", mode)
        self.master_app._refresh_categories()
        self.on_changed()
        self.master_app._show_saved_popup("Scan Scope", f"{len(normalized)} folder/drive location(s)")
        self.destroy()


class SaveLinkDialog(_SafeCTkToplevel):
    """Modal dialog to capture a Reel, Short, Post URL, or add a local folder."""

    def __init__(self, master: RecallDeskApp, db: DocumentDatabase, on_saved) -> None:
        super().__init__(master)
        self.master_app = master
        self.db = db
        self.on_saved = on_saved
        ff = master._font_family
        self.configure(fg_color=_THEME["bg"])
        self.title("RecallDesk — Add Link or File")
        self.geometry("680x530")
        self.minsize(600, 470)
        self.transient(master)
        self.grab_set()
        if ICON_ICO_PATH.exists():
            self.after(150, lambda: self.iconbitmap(str(ICON_ICO_PATH)))

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.pack(side="bottom", fill="x", padx=20, pady=(8, 16))
        self.save_btn = ctk.CTkButton(
            btn_row,
            text="Save & Summarize",
            height=36,
            corner_radius=10,
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            command=self._submit,
        )
        self.save_btn.pack(side="left")
        ctk.CTkButton(
            btn_row,
            text="+ Watch Local Folder…",
            height=36,
            corner_radius=10,
            fg_color=_THEME["panel"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_UI),
            command=self._add_local_folder,
        ).pack(side="left", padx=(10, 0))
        ctk.CTkButton(
            btn_row,
            text="Cancel",
            height=36,
            corner_radius=10,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_UI),
            command=self.destroy,
        ).pack(side="right")

        ctk.CTkLabel(
            self,
            text="Add Instagram Reel, YouTube Short, LinkedIn Post, or Local Folder",
            font=ctk.CTkFont(family=ff, size=FS_TITLE, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=20, pady=(16, 4))
        ctk.CTkLabel(
            self,
            text="Paste a URL or share message below, or add a local folder using the button at the bottom.",
            wraplength=630,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_UI),
            text_color=_THEME["muted"],
        ).pack(anchor="w", padx=20, pady=(0, 8))

        self.url_box = ctk.CTkTextbox(
            self,
            height=78,
            wrap="word",
            corner_radius=10,
            fg_color=_THEME["panel"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_BODY),
        )
        _apply_body_spacing(self.url_box)
        self.url_box.pack(fill="x", padx=20, pady=(0, 12))

        try:
            clip = master.clipboard_get().strip()
            url, _ = parse_shared_input(clip)
            if url:
                self.url_box.insert("1.0", clip)
        except Exception:
            pass

        ctk.CTkLabel(
            self,
            text="Summary / Caption / Key Takeaway:",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=20, pady=(0, 4))

        self.caption_box = ctk.CTkTextbox(
            self,
            height=104,
            wrap="word",
            corner_radius=10,
            fg_color=_THEME["panel"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_BODY),
        )
        _apply_body_spacing(self.caption_box)
        self.caption_box.pack(fill="x", padx=20, pady=(0, 12))

        ctk.CTkLabel(
            self,
            text="Your note / topics (optional):",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=20, pady=(0, 4))

        self.note_var = ctk.StringVar()
        ctk.CTkEntry(
            self,
            textvariable=self.note_var,
            height=36,
            corner_radius=10,
            fg_color=_THEME["panel"],
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_UI),
            placeholder_text="e.g. CA Final GST, valuation, excel trick...",
        ).pack(fill="x", padx=20, pady=(0, 8))

        self.status_lbl = ctk.CTkLabel(
            self,
            text="",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            text_color=_THEME["muted"],
            anchor="w",
        )
        self.status_lbl.pack(fill="x", padx=20, pady=(0, 4))

    def _add_local_folder(self) -> None:
        chosen = filedialog.askdirectory(parent=self, title="Select Folder to Watch & Index")
        if not chosen:
            return
        self.db.add_watch_folder(chosen)
        self.master_app._trigger_sync_async()
        self.master_app._refresh_categories()
        self.master_app._show_saved_popup("Watch Folder Added", Path(chosen).name or chosen)
        self.destroy()

    def _submit(self) -> None:
        raw = self.url_box.get("1.0", "end").strip()
        caption = self.caption_box.get("1.0", "end").strip()
        tags = self.note_var.get().strip()
        if not raw:
            self.status_lbl.configure(text="Please paste a link or share message.")
            return

        combined_note = " ".join(p for p in (caption, tags) if p).strip()
        self.save_btn.configure(state="disabled", text="Processing…")
        self.status_lbl.configure(text="Fetching metadata & transcript…")

        def worker() -> None:
            try:
                _lid, title, fetch_note = save_link_from_payload(
                    self.db,
                    raw_url_or_text=raw,
                    note=combined_note,
                    selected_text=caption,
                )
                self.after(0, lambda: self._done(title, fetch_note))
            except Exception as exc:
                self.after(0, lambda e=str(exc): self._fail(e))

        threading.Thread(target=worker, daemon=True).start()

    def _done(self, title: str, fetch_note: str) -> None:
        self.on_saved(f"Saved '{title}' ({fetch_note})")
        self.destroy()

    def _fail(self, err: str) -> None:
        self.save_btn.configure(state="normal", text="Save & Summarize")
        self.status_lbl.configure(text=f"Error: {err}")


class EditSummaryDialog(_SafeCTkToplevel):
    """Modal dialog to edit title, creator, summary, topics, and notes for any item."""

    def __init__(self, master: RecallDeskApp, db: DocumentDatabase, item: SearchResult, on_saved) -> None:
        super().__init__(master)
        self.db = db
        self.item = item
        self.on_saved = on_saved
        ff = master._font_family
        self.configure(fg_color=_THEME["bg"])
        self.title("RecallDesk — Edit Details")
        self.geometry("680x620")
        self.minsize(560, 520)
        self.transient(master)
        self.grab_set()
        if ICON_ICO_PATH.exists():
            self.after(150, lambda: self.iconbitmap(str(ICON_ICO_PATH)))

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.pack(side="bottom", fill="x", padx=20, pady=(8, 16))
        ctk.CTkButton(
            btn_row,
            text="Save Changes",
            height=36,
            corner_radius=10,
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            command=self._save,
        ).pack(side="left")
        ctk.CTkButton(
            btn_row,
            text="Cancel",
            height=36,
            corner_radius=10,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_UI),
            command=self.destroy,
        ).pack(side="right")

        form = ctk.CTkScrollableFrame(self, fg_color="transparent")
        form.pack(fill="both", expand=True, padx=12, pady=(8, 0))

        ctk.CTkLabel(
            form,
            text=f"Edit {item.category} Details",
            font=ctk.CTkFont(family=ff, size=FS_TITLE, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=8, pady=(6, 8))

        ctk.CTkLabel(form, text="Title:", font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"), text_color=_THEME["text"]).pack(
            anchor="w", padx=8, pady=(4, 2)
        )
        self.title_var = ctk.StringVar(value=item.filename)
        title_entry = ctk.CTkEntry(
            form,
            textvariable=self.title_var,
            height=36,
            corner_radius=10,
            fg_color=_THEME["panel"],
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_UI),
        )
        if not item.is_link:
            title_entry.configure(state="disabled")
        title_entry.pack(fill="x", padx=8, pady=(0, 8))

        if item.is_link:
            ctk.CTkLabel(form, text="Creator / Handle:", font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"), text_color=_THEME["text"]).pack(
                anchor="w", padx=8, pady=(0, 2)
            )
            self.author_var = ctk.StringVar(value=item.author)
            ctk.CTkEntry(
                form,
                textvariable=self.author_var,
                height=36,
                corner_radius=10,
                fg_color=_THEME["panel"],
                border_color=_THEME["border"],
                text_color=_THEME["text"],
                font=ctk.CTkFont(family=ff, size=FS_UI),
                placeholder_text="e.g. @finshots",
            ).pack(fill="x", padx=8, pady=(0, 8))
        else:
            self.author_var = ctk.StringVar(value="")

        ctk.CTkLabel(
            form,
            text="Summary (What this Reel / Post / Document is about):",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=8, pady=(0, 2))
        self.desc_box = ctk.CTkTextbox(
            form,
            height=120,
            wrap="word",
            corner_radius=10,
            fg_color=_THEME["panel"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_BODY),
        )
        _apply_body_spacing(self.desc_box)
        self.desc_box.pack(fill="x", padx=8, pady=(0, 8))
        self.desc_box.insert("1.0", item.description)

        ctk.CTkLabel(
            form,
            text="Topics (comma-separated):",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=8, pady=(0, 2))
        self.kw_var = ctk.StringVar(value=item.keywords)
        ctk.CTkEntry(
            form,
            textvariable=self.kw_var,
            height=36,
            corner_radius=10,
            fg_color=_THEME["panel"],
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_UI),
        ).pack(fill="x", padx=8, pady=(0, 8))

        ctk.CTkLabel(
            form,
            text="Category:",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=8, pady=(0, 2))
        all_cats = get_all_categories()
        init_cat = item.topic_category if item.topic_category in all_cats else (item.topic_category or all_cats[0])
        if init_cat not in all_cats:
            all_cats = [init_cat, *all_cats]
        self.topic_cat_var = ctk.StringVar(value=init_cat)
        self.topic_cat_menu = ctk.CTkOptionMenu(
            form,
            variable=self.topic_cat_var,
            values=all_cats,
            height=34,
            corner_radius=10,
            fg_color=_THEME["panel"],
            button_color=_THEME["border"],
            button_hover_color=_THEME["selected"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_UI),
        )
        self.topic_cat_menu.pack(fill="x", padx=8, pady=(0, 8))

        ctk.CTkLabel(
            form,
            text="Your note:",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=8, pady=(0, 2))
        self.notes_var = ctk.StringVar(value=item.user_notes)
        ctk.CTkEntry(
            form,
            textvariable=self.notes_var,
            height=36,
            corner_radius=10,
            fg_color=_THEME["panel"],
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_UI),
        ).pack(fill="x", padx=8, pady=(0, 8))

    def _save(self) -> None:
        self.db.update_item_details(
            self.item.doc_id,
            is_link=self.item.is_link,
            title=self.title_var.get(),
            author=self.author_var.get(),
            description=self.desc_box.get("1.0", "end").strip(),
            keywords=self.kw_var.get(),
            user_notes=self.notes_var.get(),
            topic_category=self.topic_cat_var.get(),
        )
        self.on_saved((self.item.is_link, self.item.doc_id), popup_section="Details", item_title=self.title_var.get())
        self.destroy()


class ShareSetupDialog(_SafeCTkToplevel):
    """Mobile Direct Share (QR, Share Sheet setup), browser bookmarklet & integrations."""

    def __init__(self, master: RecallDeskApp, db: DocumentDatabase, port: int, token: str) -> None:
        super().__init__(master)
        self.master_app = master
        self.db = db
        self.port = port
        self.token = token
        ff = master._font_family
        self.configure(fg_color=_THEME["bg"])
        self.title("RecallDesk — Mobile Direct Share & Integrations")
        self.geometry("780x650")
        self.minsize(680, 560)
        self.transient(master)
        self.grab_set()
        if ICON_ICO_PATH.exists():
            self.after(150, lambda: self.iconbitmap(str(ICON_ICO_PATH)))

        tok_q = urllib.parse.urlencode({"token": token})
        effective_port = port or DEFAULT_SHARE_PORT
        self._tok_q = tok_q
        self._local_url = f"http://127.0.0.1:{effective_port}/?{tok_q}"
        self._tailscale = get_tailscale_status(effective_port, token)
        self._active_url = ""
        self._active_save_ep = ""
        self._active_setup_url = ""
        bookmarklet = get_bookmarklet_code(effective_port, token)

        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=20, pady=(6, 14))
        self.feedback = ctk.CTkLabel(
            bottom,
            text="",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            text_color=("#15803D", "#4ADE80"),
        )
        self.feedback.pack(side="left")
        ctk.CTkButton(
            bottom,
            text="Close",
            width=96,
            height=34,
            corner_radius=10,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_UI),
            command=self.destroy,
        ).pack(side="right")

        body = ctk.CTkScrollableFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=12, pady=(8, 0))

        ctk.CTkLabel(
            body,
            text="Mobile Direct Share & Integrations",
            font=ctk.CTkFont(family=ff, size=FS_TITLE, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=8, pady=(6, 8))

        # ── 1. Mobile Direct Share Card (QR + Share Sheet) ─────────────────────
        mob_card = ctk.CTkFrame(body, corner_radius=10, fg_color=_THEME["panel"], border_width=1, border_color=_THEME["border"])
        mob_card.pack(fill="x", padx=8, pady=4)

        mob_hdr = ctk.CTkFrame(mob_card, fg_color="transparent")
        mob_hdr.pack(fill="x", padx=12, pady=(10, 4))
        ctk.CTkLabel(
            mob_hdr,
            text="1. Instant Mobile Share (Home Wi-Fi Direct — No VPN Required)",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            text_color=_THEME["text"],
        ).pack(side="left")
        self.lan_status_pill = ctk.CTkLabel(
            mob_hdr,
            text="",
            corner_radius=8,
            padx=10,
            pady=3,
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
        )
        self.lan_status_pill.pack(side="right")

        self.lan_var = ctk.BooleanVar(value=(db.get_setting("lan_sharing_enabled", "1") != "0"))
        ctk.CTkSwitch(
            mob_card,
            text="Allow Phone on Home Wi-Fi (No VPN needed — token protected)",
            font=ctk.CTkFont(family=ff, size=FS_UI),
            text_color=_THEME["text"],
            progress_color=_THEME["primary"],
            variable=self.lan_var,
            command=self._toggle_lan,
        ).pack(anchor="w", padx=12, pady=(4, 4))

        self.remote_var = ctk.BooleanVar(value=(db.get_setting("remote_tunnel_enabled", "1") != "0"))
        ctk.CTkSwitch(
            mob_card,
            text="24h Anywhere Sync (Cloudflare HTTPS — works on 5G/other Wi-Fi without VPN)",
            font=ctk.CTkFont(family=ff, size=FS_UI),
            text_color=_THEME["text"],
            progress_color=_THEME["primary"],
            variable=self.remote_var,
            command=self._toggle_remote_tunnel,
        ).pack(anchor="w", padx=12, pady=(0, 6))

        mode_row = ctk.CTkFrame(mob_card, fg_color="transparent")
        mode_row.pack(fill="x", padx=12, pady=(0, 8))
        ctk.CTkLabel(
            mode_row,
            text="QR Target:",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            text_color=_THEME["muted"],
        ).pack(side="left", padx=(0, 8))
        tm = getattr(self.master_app, "tunnel_manager", None)
        remote_url_now = (getattr(tm, "public_url", "") or db.get_setting("remote_tunnel_url", "")).strip()
        if remote_url_now and self.remote_var.get():
            default_mode = "Anywhere HTTPS"
        elif self._tailscale.https_url and self._tailscale.serve_active:
            default_mode = "Tailscale HTTPS"
        else:
            default_mode = "Wi-Fi (No VPN)"
        self.qr_mode_var = ctk.StringVar(value=default_mode)
        self.qr_mode_seg = ctk.CTkSegmentedButton(
            mode_row,
            values=["Anywhere HTTPS", "Wi-Fi (No VPN)", "Tailscale HTTPS"],
            variable=self.qr_mode_var,
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            selected_color=_THEME["primary"],
            selected_hover_color=_THEME["primary_hover"],
            command=lambda _v: self._refresh_share_endpoints(),
        )
        self.qr_mode_seg.pack(side="left")
        self.ts_action_btn = ctk.CTkButton(
            mode_row,
            text="",
            height=28,
            corner_radius=8,
            fg_color=_THEME["surface"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["accent_text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=self._handle_tailscale_action,
        )
        self.ts_action_btn.pack(side="right", padx=(6, 0))
        self.fw_action_btn = ctk.CTkButton(
            mode_row,
            text="Firewall",
            height=28,
            corner_radius=8,
            fg_color=_THEME["surface"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=self._handle_firewall_action,
        )
        self.fw_action_btn.pack(side="right", padx=(6, 0))
        ctk.CTkButton(
            mode_row,
            text="Refresh",
            width=68,
            height=28,
            corner_radius=8,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            command=lambda: self._refresh_share_endpoints(rescan_tailscale=True),
        ).pack(side="right")

        mob_split = ctk.CTkFrame(mob_card, fg_color="transparent")
        mob_split.pack(fill="x", padx=12, pady=(0, 10))

        qr_box = ctk.CTkFrame(mob_split, corner_radius=10, fg_color="#FFFFFF", width=164, height=164)
        qr_box.pack(side="left", padx=(0, 14), pady=2)
        qr_box.pack_propagate(False)
        self._qr_ctk_img = None
        self.qr_label = ctk.CTkLabel(qr_box, text="")
        self.qr_label.place(relx=0.5, rely=0.5, anchor="center")

        mob_info = ctk.CTkFrame(mob_split, fg_color="transparent")
        mob_info.pack(side="left", fill="both", expand=True)

        self.ts_status_lbl = ctk.CTkLabel(
            mob_info,
            text="",
            wraplength=510,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            text_color=_THEME["accent_text"],
        )
        self.ts_status_lbl.pack(anchor="w", pady=(0, 4))

        ctk.CTkLabel(
            mob_info,
            text="Scan on Home Wi-Fi (zero VPN) — or use Google Drive below anywhere on 5G/offline:",
            wraplength=510,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            text_color=_THEME["muted"],
        ).pack(anchor="w", pady=(0, 6))

        self.mobile_url_lbl = ctk.CTkLabel(
            mob_info,
            text="",
            wraplength=510,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            text_color=_THEME["text"],
        )
        self.mobile_url_lbl.pack(anchor="w", pady=(0, 8))

        lan_row1 = ctk.CTkFrame(mob_info, fg_color="transparent")
        lan_row1.pack(fill="x", pady=(0, 6))
        ctk.CTkButton(
            lan_row1,
            text="Copy Phone URL",
            width=128,
            height=30,
            corner_radius=8,
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=lambda: self._copy(self._active_url, "Copied mobile URL."),
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            lan_row1,
            text="Copy Save Endpoint",
            width=142,
            height=30,
            corner_radius=8,
            fg_color=_THEME["surface"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=lambda: self._copy(self._active_save_ep, "Copied POST /save endpoint for Android/iOS Shortcuts."),
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            lan_row1,
            text="Copy Token",
            width=102,
            height=30,
            corner_radius=8,
            fg_color=_THEME["surface"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=lambda: self._copy(self.token, "Copied X-RecallDesk-Token."),
        ).pack(side="left")

        lan_row2 = ctk.CTkFrame(mob_info, fg_color="transparent")
        lan_row2.pack(fill="x")
        ctk.CTkButton(
            lan_row2,
            text="Open Mobile Page",
            width=136,
            height=30,
            corner_radius=8,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            command=lambda: webbrowser.open(self._local_url),
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            lan_row2,
            text="Open Android PWA & Drive Guide",
            width=236,
            height=30,
            corner_radius=8,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["accent_text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=lambda: webbrowser.open(f"http://127.0.0.1:{effective_port}/mobile-setup?{self._tok_q}"),
        ).pack(side="left")

        self._refresh_share_endpoints()

        # ── 2. Desktop Browser Bookmarklet ─────────────────────────────────────
        bm_card = ctk.CTkFrame(body, corner_radius=10, fg_color=_THEME["panel"], border_width=1, border_color=_THEME["border"])
        bm_card.pack(fill="x", padx=8, pady=4)
        ctk.CTkLabel(
            bm_card,
            text="2. Desktop Browser Bookmarklet (Captures logged-in Instagram, LinkedIn & YouTube tabs)",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=12, pady=(8, 2))
        ctk.CTkLabel(
            bm_card,
            text="Save as a bookmark URL in Brave or Chrome. Clicking it captures the page URL, title, and selected caption:",
            wraplength=700,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            text_color=_THEME["muted"],
        ).pack(anchor="w", padx=12, pady=(0, 6))
        bm_row = ctk.CTkFrame(bm_card, fg_color="transparent")
        bm_row.pack(fill="x", padx=12, pady=(0, 8))
        bm_entry = ctk.CTkEntry(
            bm_row,
            height=32,
            corner_radius=10,
            fg_color=_THEME["surface"],
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
        )
        bm_entry.insert(0, bookmarklet)
        bm_entry.configure(state="readonly")
        bm_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ctk.CTkButton(
            bm_row,
            text="Copy Code",
            width=112,
            height=32,
            corner_radius=10,
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=FS_UI),
            command=lambda: self._copy(bookmarklet, "Copied bookmarklet."),
        ).pack(side="right")

        # ── 3. Google Drive Inbox & Automatic Backup (No VPN) ─────────────────
        wa_card = ctk.CTkFrame(body, corner_radius=10, fg_color=_THEME["panel"], border_width=1, border_color=_THEME["border"])
        wa_card.pack(fill="x", padx=8, pady=4)
        wa_hdr = ctk.CTkFrame(wa_card, fg_color="transparent")
        wa_hdr.pack(fill="x", padx=12, pady=(8, 2))
        ctk.CTkLabel(
            wa_hdr,
            text="3. Google Drive Sync & Cloud Backup (No VPN — Works Anywhere)",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            text_color=_THEME["text"],
        ).pack(side="left")

        self.cloud_var = ctk.BooleanVar(value=(db.get_setting("cloud_inbox_enabled", "1") != "0"))
        ctk.CTkSwitch(
            wa_card,
            text="Phone → PC Inbox: Auto-import every 20s (.json / .txt / .url / .md)",
            font=ctk.CTkFont(family=ff, size=FS_UI),
            text_color=_THEME["text"],
            progress_color=_THEME["primary"],
            variable=self.cloud_var,
            command=self._toggle_cloud_inbox,
        ).pack(anchor="w", padx=12, pady=(2, 4))

        self.cloud_path_lbl = ctk.CTkLabel(
            wa_card,
            text="",
            wraplength=700,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            text_color=_THEME["muted"],
        )
        self.cloud_path_lbl.pack(anchor="w", padx=12, pady=(0, 6))

        cloud_btns = ctk.CTkFrame(wa_card, fg_color="transparent")
        cloud_btns.pack(fill="x", padx=12, pady=(0, 10))
        ctk.CTkButton(
            cloud_btns,
            text="Open Inbox Folder",
            width=136,
            height=28,
            corner_radius=8,
            fg_color=_THEME["surface"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=self._open_cloud_inbox_folder,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            cloud_btns,
            text="Change Folder…",
            width=120,
            height=28,
            corner_radius=8,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            command=self._choose_cloud_inbox_folder,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            cloud_btns,
            text="Import Now",
            width=102,
            height=28,
            corner_radius=8,
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=self._import_cloud_now,
        ).pack(side="left")

        ctk.CTkFrame(wa_card, height=1, fg_color=_THEME["border"]).pack(fill="x", padx=12, pady=(2, 8))

        self.backup_var = ctk.BooleanVar(value=(db.get_setting("cloud_backup_enabled", "1") != "0"))
        ctk.CTkSwitch(
            wa_card,
            text="PC → Google Drive Backup: Auto-backup library DB & mobile notes daily",
            font=ctk.CTkFont(family=ff, size=FS_UI),
            text_color=_THEME["text"],
            progress_color=_THEME["primary"],
            variable=self.backup_var,
            command=self._toggle_cloud_backup,
        ).pack(anchor="w", padx=12, pady=(0, 4))

        self.backup_path_lbl = ctk.CTkLabel(
            wa_card,
            text="",
            wraplength=700,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            text_color=_THEME["muted"],
        )
        self.backup_path_lbl.pack(anchor="w", padx=12, pady=(0, 6))

        bk_btns = ctk.CTkFrame(wa_card, fg_color="transparent")
        bk_btns.pack(fill="x", padx=12, pady=(0, 12))
        ctk.CTkButton(
            bk_btns,
            text="Back Up Now",
            width=116,
            height=28,
            corner_radius=8,
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=self._backup_now,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            bk_btns,
            text="Restore Backup…",
            width=128,
            height=28,
            corner_radius=8,
            fg_color=_THEME["surface"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=self._restore_backup_dialog,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            bk_btns,
            text="Open Backups",
            width=116,
            height=28,
            corner_radius=8,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            command=self._open_cloud_backup_folder,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            bk_btns,
            text="Change Folder…",
            width=118,
            height=28,
            corner_radius=8,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            command=self._choose_cloud_backup_folder,
        ).pack(side="left")

        self._refresh_cloud_inbox_label()
        self._refresh_cloud_backup_label()

    def _refresh_share_endpoints(self, *, rescan_tailscale: bool = False) -> None:
        effective_port = self.port or DEFAULT_SHARE_PORT
        if rescan_tailscale:
            self._tailscale = get_tailscale_status(effective_port, self.token)
        ts = self._tailscale
        lan_ip = get_lan_ip()
        lan_host = get_lan_hostname()
        lan_base = f"http://{lan_ip}:{effective_port}"
        lan_url = f"{lan_base}/?{self._tok_q}"
        lan_mdns_url = f"http://{lan_host}:{effective_port}/?{self._tok_q}"
        lan_ep = f"{lan_base}/save"

        tm = getattr(self.master_app, "tunnel_manager", None)
        remote_base = (
            (getattr(tm, "public_url", "") or self.db.get_setting("remote_tunnel_url", "")).strip().rstrip("/")
        )
        if remote_base:
            pair_q = urllib.parse.urlencode({"token": self.token, "lan": lan_base, "remote": remote_base})
            remote_pair_url = f"{remote_base}/?{pair_q}"
            remote_ep = f"{remote_base}/save"
        else:
            remote_pair_url = lan_url
            remote_ep = lan_ep

        selected_mode = self.qr_mode_var.get()
        use_anywhere = selected_mode == "Anywhere HTTPS" and bool(remote_base) and self.remote_var.get()
        use_ts = selected_mode == "Tailscale HTTPS" and bool(ts.https_url)
        if use_anywhere:
            self._active_url = remote_pair_url
            self._active_save_ep = remote_ep
        elif use_ts:
            self._active_url = ts.https_url
            self._active_save_ep = f"https://{ts.dns_name}/save"
        else:
            self._active_url = lan_url
            self._active_save_ep = lan_ep

        fw_ok = is_windows_firewall_port_allowed(effective_port)
        if fw_ok:
            self.fw_action_btn.configure(text="Firewall Open ✓", text_color=("#15803D", "#4ADE80"))
        else:
            self.fw_action_btn.configure(text="Allow Wi-Fi Port", text_color=("#B45309", "#FCD34D"))

        if use_anywhere:
            self.ts_status_lbl.configure(
                text=f"24h Anywhere HTTPS Active (No VPN): {remote_base}",
                text_color=("#15803D", "#4ADE80"),
            )
            self.ts_action_btn.configure(text="Anywhere ON ✓")
        elif use_ts:
            if not ts.installed:
                self.ts_status_lbl.configure(
                    text="Optional Tailscale HTTPS: Not installed (Anywhere HTTPS & Home Wi-Fi work with no VPN).",
                    text_color=_THEME["muted"],
                )
                self.ts_action_btn.configure(text="Get Tailscale")
            elif not ts.running:
                self.ts_status_lbl.configure(
                    text=f"Optional Tailscale HTTPS: {ts.detail}.",
                    text_color=("#B45309", "#FCD34D"),
                )
                self.ts_action_btn.configure(text="Open Tailscale")
            elif not ts.serve_active:
                self.ts_status_lbl.configure(
                    text=f"Optional Tailscale Connected ({ts.dns_name}) — click Enable HTTPS if needed.",
                    text_color=("#B45309", "#FCD34D"),
                )
                self.ts_action_btn.configure(text="Enable HTTPS")
            else:
                self.ts_status_lbl.configure(
                    text=f"Tailscale HTTPS Ready: https://{ts.dns_name}",
                    text_color=("#15803D", "#4ADE80"),
                )
                self.ts_action_btn.configure(text="HTTPS Active ✓")
        else:
            fw_note = "Firewall open" if fw_ok else "Click 'Allow Wi-Fi Port' once for direct home Wi-Fi"
            remote_note = f" · Remote HTTPS: {remote_base}" if remote_base else ""
            self.ts_status_lbl.configure(
                text=f"Home Wi-Fi ({fw_note}){remote_note} · mDNS: {lan_mdns_url}",
                text_color=("#15803D", "#4ADE80") if (fw_ok or remote_base) else ("#B45309", "#FCD34D"),
            )
            self.ts_action_btn.configure(
                text="Anywhere ON ✓" if remote_base else "Optional VPN"
            )

        mode_hint = (
            "Anywhere HTTPS (No VPN)"
            if use_anywhere
            else ("Tailscale HTTPS" if use_ts else "Home Wi-Fi (No VPN)")
        )
        self.mobile_url_lbl.configure(
            text=f"Phone URL ({mode_hint}): {self._active_url}\nSave API (Shortcuts): {self._active_save_ep}"
        )
        qr_pil = make_qr_pil_image(self._active_url, box_size=5, border=2)
        self._qr_ctk_img = ctk.CTkImage(light_image=qr_pil, dark_image=qr_pil, size=(152, 152))
        self.qr_label.configure(image=self._qr_ctk_img)
        self._refresh_lan_badge()

    def _toggle_remote_tunnel(self) -> None:
        enabled = bool(self.remote_var.get())
        self.db.set_setting("remote_tunnel_enabled", "1" if enabled else "0")
        self.master_app.set_remote_tunnel_enabled(enabled)
        if enabled:
            self.qr_mode_var.set("Anywhere HTTPS")
        self._refresh_share_endpoints()
        self.feedback.configure(
            text="24h Anywhere HTTPS tunnel starting (no VPN required)..."
            if enabled
            else "Remote HTTPS tunnel paused (Home Wi-Fi still works)."
        )

    def _handle_firewall_action(self) -> None:
        effective_port = self.port or DEFAULT_SHARE_PORT
        ok, msg = ensure_windows_firewall_rule(effective_port)
        self._refresh_share_endpoints()
        self.feedback.configure(text=msg if ok else f"Firewall: {msg}")

    def _handle_tailscale_action(self) -> None:
        self.qr_mode_var.set("Tailscale HTTPS")
        ts = self._tailscale
        if not ts.installed:
            webbrowser.open("https://tailscale.com/download")
            self._refresh_share_endpoints()
            self.feedback.configure(text="Opened Tailscale download page. (Wi-Fi & Google Drive work without VPN.)")
            return
        if not ts.running:
            self._refresh_share_endpoints()
            self.feedback.configure(text="Open the Tailscale tray app in Windows and sign in, then click Refresh.")
            return
        effective_port = self.port or DEFAULT_SHARE_PORT
        ok, msg = enable_tailscale_serve(effective_port)
        self._refresh_share_endpoints(rescan_tailscale=True)
        if ok:
            self.qr_mode_var.set("Tailscale HTTPS")
            self._refresh_share_endpoints()
        self.feedback.configure(text=msg)

    def _refresh_lan_badge(self) -> None:
        ts = self._tailscale
        enabled = bool(self.lan_var.get())
        tm = getattr(self.master_app, "tunnel_manager", None)
        remote_live = bool(getattr(tm, "public_url", "")) and bool(self.remote_var.get())
        if remote_live:
            self.lan_status_pill.configure(
                text="● 24h Anywhere HTTPS ON",
                fg_color=("#DCFCE7", "#14532D"),
                text_color=("#15803D", "#4ADE80"),
            )
        elif ts.running and ts.serve_active:
            self.lan_status_pill.configure(
                text="● Tailscale HTTPS ON",
                fg_color=("#DCFCE7", "#14532D"),
                text_color=("#15803D", "#4ADE80"),
            )
        elif enabled:
            self.lan_status_pill.configure(
                text="● Wi-Fi Share ON",
                fg_color=("#DCFCE7", "#14532D"),
                text_color=("#15803D", "#4ADE80"),
            )
        else:
            self.lan_status_pill.configure(
                text="Localhost Only",
                fg_color=_THEME["surface"],
                text_color=_THEME["muted"],
            )

    def _toggle_lan(self) -> None:
        enabled = bool(self.lan_var.get())
        self.db.set_setting("lan_sharing_enabled", "1" if enabled else "0")
        self.master_app.restart_share_server(lan_enabled=enabled)
        self.port = self.master_app.share_port or self.port
        self._refresh_share_endpoints()
        self.feedback.configure(
            text="Wi-Fi phone sharing enabled!"
            if enabled
            else "Wi-Fi LAN listener off (Tailscale HTTPS still works via localhost)."
        )

    def _refresh_cloud_inbox_label(self) -> None:
        resolved = resolve_cloud_inbox_dir(self.db)
        if not self.cloud_var.get():
            self.cloud_path_lbl.configure(
                text=f"Cloud Inbox paused. Local fallback drop folder: {DEFAULT_LINK_INBOX_DIR}"
            )
        elif resolved is not None:
            self.cloud_path_lbl.configure(
                text=f"Watching: {resolved}  (and local: {DEFAULT_LINK_INBOX_DIR})"
            )
        else:
            auto_dir = get_default_cloud_inbox_dir()
            hint = str(auto_dir) if auto_dir else "No Google Drive / OneDrive detected — click Change Folder…"
            self.cloud_path_lbl.configure(text=f"Cloud Inbox path: {hint}")

    def _toggle_cloud_inbox(self) -> None:
        enabled = bool(self.cloud_var.get())
        self.db.set_setting("cloud_inbox_enabled", "1" if enabled else "0")
        self._refresh_cloud_inbox_label()
        self.feedback.configure(
            text="Google Drive / Cloud Inbox auto-watch enabled." if enabled else "Cloud Inbox auto-watch paused."
        )

    def _open_cloud_inbox_folder(self) -> None:
        target = resolve_cloud_inbox_dir(self.db) or get_default_cloud_inbox_dir() or DEFAULT_LINK_INBOX_DIR
        try:
            target.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(str(target))  # type: ignore[attr-defined]
            self.feedback.configure(text=f"Opened {target}")
        except OSError as exc:
            self.feedback.configure(text=f"Could not open folder: {exc}")

    def _choose_cloud_inbox_folder(self) -> None:
        initial = str(resolve_cloud_inbox_dir(self.db) or get_default_cloud_inbox_dir() or Path.home())
        chosen = filedialog.askdirectory(parent=self, initialdir=initial, title="Choose Synced Cloud Inbox Folder")
        if not chosen:
            return
        self.db.set_setting("cloud_inbox_dir", chosen)
        self.db.set_setting("cloud_inbox_enabled", "1")
        self.cloud_var.set(True)
        self._refresh_cloud_inbox_label()
        self.feedback.configure(text=f"Cloud Inbox set to {chosen}")

    def _import_cloud_now(self) -> None:
        target = resolve_cloud_inbox_dir(self.db)
        if target is None:
            self.feedback.configure(text="Enable Cloud Inbox or choose a folder first.")
            return
        imported, errs = import_cloud_inbox(self.db, cloud_dir=target)
        if imported > 0:
            self.master_app._on_link_saved(f"Imported {imported} item(s) from Cloud Inbox.")
            self.feedback.configure(text=f"Imported {imported} item(s) from Cloud Inbox.")
        elif errs > 0:
            self.feedback.configure(text=f"Checked {target.name} ({errs} file error(s)).")
        else:
            self.feedback.configure(text=f"No new shares waiting in {target.name}.")

    def _refresh_cloud_backup_label(self) -> None:
        resolved = resolve_cloud_backup_dir(self.db)
        last_iso = self.db.get_setting("last_cloud_backup_utc", "").strip()
        last_txt = f" · Last backup: {last_iso[:16].replace('T', ' ')} UTC" if last_iso else " · Not backed up yet"
        if not self.backup_var.get():
            self.backup_path_lbl.configure(text=f"Auto-backup paused{last_txt}")
        elif resolved is not None:
            self.backup_path_lbl.configure(text=f"Backup folder: {resolved}{last_txt}")
        else:
            auto_dir = get_default_cloud_backup_dir()
            hint = str(auto_dir) if auto_dir else "No Google Drive / OneDrive detected — click Change Folder…"
            self.backup_path_lbl.configure(text=f"Backup path: {hint}")

    def _toggle_cloud_backup(self) -> None:
        enabled = bool(self.backup_var.get())
        self.db.set_setting("cloud_backup_enabled", "1" if enabled else "0")
        self._refresh_cloud_backup_label()
        self.feedback.configure(
            text="Daily Google Drive backup enabled." if enabled else "Google Drive auto-backup paused."
        )

    def _open_cloud_backup_folder(self) -> None:
        target = resolve_cloud_backup_dir(self.db) or get_default_cloud_backup_dir()
        if target is None:
            self.feedback.configure(text="No Google Drive / Cloud Backup folder configured.")
            return
        try:
            target.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(str(target))  # type: ignore[attr-defined]
            self.feedback.configure(text=f"Opened {target}")
        except OSError as exc:
            self.feedback.configure(text=f"Could not open folder: {exc}")

    def _choose_cloud_backup_folder(self) -> None:
        initial = str(resolve_cloud_backup_dir(self.db) or get_default_cloud_backup_dir() or Path.home())
        chosen = filedialog.askdirectory(parent=self, initialdir=initial, title="Choose Google Drive / Cloud Backup Folder")
        if not chosen:
            return
        self.db.set_setting("cloud_backup_dir", chosen)
        self.db.set_setting("cloud_backup_enabled", "1")
        self.backup_var.set(True)
        self._refresh_cloud_backup_label()
        self.feedback.configure(text=f"Backup folder set to {chosen}")

    def _backup_now(self) -> None:
        target = resolve_cloud_backup_dir(self.db) or get_default_cloud_backup_dir()
        if target is None:
            self.feedback.configure(text="Choose a Google Drive / Cloud Backup folder first.")
            return
        try:
            res = create_cloud_backup(self.db, backup_dir=target)
            self._refresh_cloud_backup_label()
            kb = max(1, res.size_bytes // 1024)
            msg = f"Backed up ({res.doc_count} docs, {res.link_count} links, {res.notes_count} notes, {kb} KB)."
            self.feedback.configure(text=msg)
            self.master_app.status_label.configure(text=f"Google Drive backup saved: {res.archive_path.name}")
        except Exception as exc:
            self.feedback.configure(text=f"Backup failed: {exc}")

    def _restore_backup_dialog(self) -> None:
        initial = str(resolve_cloud_backup_dir(self.db) or get_default_cloud_backup_dir() or Path.home())
        chosen = filedialog.askopenfilename(
            parent=self,
            initialdir=initial,
            title="Select RecallDesk Backup Archive",
            filetypes=[("RecallDesk Backup", f"{BACKUP_GLOB} *.zip *.db"), ("All files", "*.*")],
        )
        if not chosen:
            return
        if not messagebox.askyesno(
            "Restore RecallDesk Backup?",
            f"Restore library database and mobile notes from:\n{Path(chosen).name}\n\n"
            "A safety snapshot of your current database will be saved locally first.",
            parent=self,
        ):
            return
        try:
            res = restore_cloud_backup(self.db, Path(chosen))
            self.master_app._refresh_categories()
            self.master_app._run_search(force=True)
            self._refresh_cloud_backup_label()
            self.feedback.configure(
                text=f"Restored {res.doc_count} docs, {res.link_count} links, {res.restored_notes} notes."
            )
        except Exception as exc:
            self.feedback.configure(text=f"Restore failed: {exc}")

    def _copy(self, value: str, msg: str) -> None:
        self.master_app.clipboard_clear()
        self.master_app.clipboard_append(value)
        self.feedback.configure(text=msg)


class SettingsDialog(_SafeCTkToplevel):
    """Unified Settings & Theme modal: Appearance, Scan Scope, Sharing, and Sync."""

    def __init__(self, master: RecallDeskApp) -> None:
        super().__init__(master)
        self.master_app = master
        ff = master._font_family
        self.configure(fg_color=_THEME["bg"])
        self.title("RecallDesk — Settings and Theme")
        self.geometry("640x580")
        self.minsize(580, 540)
        self.transient(master)
        self.grab_set()
        if ICON_ICO_PATH.exists():
            self.after(150, lambda: self.iconbitmap(str(ICON_ICO_PATH)))

        self._body = ctk.CTkFrame(self, fg_color="transparent")
        self._body.pack(fill="both", expand=True)

        bottom = ctk.CTkFrame(self._body, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=22, pady=(10, 18))
        ctk.CTkButton(
            bottom,
            text="Done",
            width=104,
            height=36,
            corner_radius=10,
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            command=self.destroy,
        ).pack(side="right")

        ctk.CTkLabel(
            self._body,
            text="Settings and Theme",
            font=ctk.CTkFont(family=ff, size=FS_TITLE, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=22, pady=(18, 8))

        settings_scroll = ctk.CTkScrollableFrame(self._body, fg_color="transparent")
        settings_scroll.pack(fill="both", expand=True, padx=8, pady=(0, 4))

        # Account & Security card
        acct = get_active_account(master.db)
        acct_card = ctk.CTkFrame(settings_scroll, corner_radius=10, fg_color=_THEME["panel"], border_width=1, border_color=_THEME["border"])
        acct_card.pack(fill="x", padx=14, pady=(0, 12))
        ctk.CTkLabel(
            acct_card,
            text="ACCOUNT & SECURITY",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            text_color=_THEME["muted"],
        ).pack(anchor="w", padx=16, pady=(12, 4))
        acct_lbl = (
            f"Signed in as: {acct.login_id}  (Credential v{acct.credential_version})"
            if acct
            else "No local Login ID configured yet"
        )
        ctk.CTkLabel(
            acct_card,
            text=acct_lbl,
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=16, pady=(0, 10))
        acct_btns = ctk.CTkFrame(acct_card, fg_color="transparent")
        acct_btns.pack(fill="x", padx=16, pady=(0, 14))
        ctk.CTkButton(
            acct_btns,
            text="Change Password…",
            height=32,
            corner_radius=8,
            fg_color=_THEME["surface"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=self._open_change_password,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            acct_btns,
            text="New Recovery Key",
            height=32,
            corner_radius=8,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            command=self._open_regen_recovery_key,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            acct_btns,
            text="Lock App",
            height=32,
            corner_radius=8,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["accent_text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=self._lock_app_now,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            acct_btns,
            text="Sign Out & Stop Sync",
            height=32,
            corner_radius=8,
            fg_color="transparent",
            border_width=1,
            border_color=("#DC2626", "#F87171"),
            text_color=("#B91C1C", "#F87171"),
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=self._sign_out_stop_sync,
        ).pack(side="left")

        # Appearance card
        theme_card = ctk.CTkFrame(settings_scroll, corner_radius=10, fg_color=_THEME["panel"], border_width=1, border_color=_THEME["border"])
        theme_card.pack(fill="x", padx=14, pady=(0, 12))
        ctk.CTkLabel(
            theme_card,
            text="APPEARANCE",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            text_color=_THEME["muted"],
        ).pack(anchor="w", padx=16, pady=(12, 6))
        theme_row = ctk.CTkFrame(theme_card, fg_color="transparent")
        theme_row.pack(fill="x", padx=16, pady=(0, 14))
        ctk.CTkLabel(
            theme_row,
            text="Color theme",
            font=ctk.CTkFont(family=ff, size=FS_UI),
            text_color=_THEME["text"],
        ).pack(side="left")
        self.theme_seg = ctk.CTkSegmentedButton(
            theme_row,
            values=["Dark", "Light"],
            variable=master.theme_var,
            height=34,
            corner_radius=10,
            font=ctk.CTkFont(family=ff, size=FS_UI),
            fg_color=_THEME["surface"],
            selected_color=_THEME["selected"],
            selected_hover_color=_THEME["selected"],
            unselected_color=_THEME["surface"],
            unselected_hover_color=_THEME["selected"],
            text_color=_THEME["text"],
            command=master._switch_theme,
        )
        self.theme_seg.pack(side="right")

        ctk.CTkButton(
            theme_card,
            text="🎨  Open Live UI / UX Customizer (Colors, Fonts & Layout)…",
            height=36,
            corner_radius=10,
            fg_color=_THEME["selected"],
            hover_color=_THEME["selected"],
            text_color=_THEME["accent_text"],
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            command=lambda: [self.destroy(), master._open_design_studio()],
        ).pack(fill="x", padx=16, pady=(0, 14))

        # Scan Scope card
        scope_card = ctk.CTkFrame(settings_scroll, corner_radius=10, fg_color=_THEME["panel"], border_width=1, border_color=_THEME["border"])
        scope_card.pack(fill="x", padx=14, pady=(0, 12))
        ctk.CTkLabel(
            scope_card,
            text="SCAN SCOPE (FOLDERS, DRIVES & COMPUTER)",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            text_color=_THEME["muted"],
        ).pack(anchor="w", padx=16, pady=(12, 6))
        folders = master.db.get_watch_folders()
        ctk.CTkLabel(
            scope_card,
            text=f"Currently watching {len(folders)} folder/drive location(s).",
            font=ctk.CTkFont(family=ff, size=FS_UI),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=16, pady=(0, 10))
        scope_btns = ctk.CTkFrame(scope_card, fg_color="transparent")
        scope_btns.pack(fill="x", padx=16, pady=(0, 14))
        ctk.CTkButton(
            scope_btns,
            text="Choose Folders, Drives, or Full Scan…",
            height=36,
            corner_radius=10,
            fg_color=_THEME["selected"],
            hover_color=_THEME["selected"],
            text_color=_THEME["accent_text"],
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            command=lambda: [self.destroy(), master._open_folders_dialog()],
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            scope_btns,
            text="Sync Now",
            width=104,
            height=36,
            corner_radius=10,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_UI),
            command=lambda: [master._trigger_sync_async(), self.destroy()],
        ).pack(side="left")

        # Own Cloud Folder & Sharing card
        share_card = ctk.CTkFrame(settings_scroll, corner_radius=10, fg_color=_THEME["panel"], border_width=1, border_color=_THEME["border"])
        share_card.pack(fill="x", padx=14, pady=(0, 12))
        ctk.CTkLabel(
            share_card,
            text="OWN CLOUD FOLDER & MOBILE SYNC",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            text_color=_THEME["muted"],
        ).pack(anchor="w", padx=16, pady=(12, 6))
        port_txt = (
            f"Wi-Fi & Mobile sharing on (port {master.share_port})"
            if getattr(master, "_share_running", False)
            else "Local share server offline"
        )
        bk_dir = resolve_cloud_backup_dir(master.db)
        last_iso = master.db.get_setting("last_cloud_backup_utc", "").strip()
        last_txt = f" · Last backup: {last_iso[:16].replace('T', ' ')} UTC" if last_iso else ""
        bk_txt = (
            f"Own Cloud Backup: {bk_dir}{last_txt}"
            if bk_dir
            else f"Own Cloud Folder not selected (local-only mode){last_txt}"
        )
        self._settings_cloud_lbl = ctk.CTkLabel(
            share_card,
            text=f"{port_txt} · {bk_txt}",
            wraplength=540,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_UI),
            text_color=_THEME["text"],
        )
        self._settings_cloud_lbl.pack(anchor="w", padx=16, pady=(0, 8))
        self._settings_backup_var = ctk.BooleanVar(value=(master.db.get_setting("cloud_backup_enabled", "1") != "0"))
        ctk.CTkSwitch(
            share_card,
            text="Enable Automatic Own-Cloud Backups",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            text_color=_THEME["text"],
            progress_color=_THEME["primary"],
            variable=self._settings_backup_var,
            command=self._toggle_own_cloud_backup,
        ).pack(anchor="w", padx=16, pady=(0, 10))
        share_btns = ctk.CTkFrame(share_card, fg_color="transparent")
        share_btns.pack(anchor="w", padx=16, pady=(0, 14))
        ctk.CTkButton(
            share_btns,
            text="Phone & Sync…",
            height=34,
            corner_radius=10,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            command=lambda: [self.destroy(), master._open_share_dialog()],
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            share_btns,
            text="Choose Cloud Folder…",
            height=34,
            corner_radius=10,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            command=self._choose_own_cloud_folder,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            share_btns,
            text="Restore…",
            height=34,
            corner_radius=10,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            command=self._restore_own_cloud_backup,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            share_btns,
            text="Back Up Now",
            height=34,
            corner_radius=10,
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=lambda: [master._trigger_cloud_backup_async(), self.destroy()],
        ).pack(side="left")

        lic = load_and_verify_installed_license(master.db)
        lic_txt = lic.reason
        lic_row = ctk.CTkFrame(settings_scroll, fg_color="transparent")
        lic_row.pack(fill="x", padx=14, pady=(2, 8))
        ctk.CTkLabel(
            lic_row,
            text=lic_txt,
            wraplength=420,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            text_color=_THEME["muted"],
            anchor="w",
        ).pack(side="left", fill="x", expand=True)
        ctk.CTkButton(
            lic_row,
            text="Activate Key…",
            width=112,
            height=28,
            corner_radius=8,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["accent_text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=self._open_activation_prompt,
        ).pack(side="right", padx=(8, 0))

    def _choose_own_cloud_folder(self) -> None:
        initial = str(resolve_cloud_backup_dir(self.master_app.db) or get_default_cloud_backup_dir() or Path.home())
        chosen = filedialog.askdirectory(
            parent=self,
            initialdir=initial,
            title="Choose Your Google Drive / OneDrive / Cloud Sync Folder",
        )
        if not chosen:
            return
        self.master_app.db.set_setting("cloud_backup_dir", chosen)
        self.master_app.db.set_setting("cloud_backup_enabled", "1")
        if hasattr(self, "_settings_backup_var"):
            self._settings_backup_var.set(True)
        if hasattr(self, "_settings_cloud_lbl"):
            self._settings_cloud_lbl.configure(text=f"Own Cloud Backup Folder set to: {chosen}")
        self.master_app._show_saved_popup("Own Cloud Folder", Path(chosen).name or chosen)

    def _toggle_own_cloud_backup(self) -> None:
        enabled = bool(self._settings_backup_var.get())
        self.master_app.db.set_setting("cloud_backup_enabled", "1" if enabled else "0")
        bk_dir = resolve_cloud_backup_dir(self.master_app.db)
        if hasattr(self, "_settings_cloud_lbl"):
            self._settings_cloud_lbl.configure(
                text=(f"Own Cloud Backup enabled ({bk_dir or 'auto'})" if enabled else "Own Cloud Backups paused")
            )

    def _restore_own_cloud_backup(self) -> None:
        initial = str(resolve_cloud_backup_dir(self.master_app.db) or get_default_cloud_backup_dir() or Path.home())
        chosen = filedialog.askopenfilename(
            parent=self,
            initialdir=initial,
            title="Select RecallDesk Backup Archive",
            filetypes=[("RecallDesk Backup", f"{BACKUP_GLOB} *.zip *.db"), ("All files", "*.*")],
        )
        if not chosen:
            return
        if not messagebox.askyesno(
            "Restore RecallDesk Backup?",
            f"Restore database & mobile notes from:\n{Path(chosen).name}\n\nA local safety snapshot will be saved first.",
            parent=self,
        ):
            return
        res = restore_cloud_backup(self.master_app.db, Path(chosen))
        self.master_app._refresh_categories()
        self.master_app._run_search(force=True)
        self.master_app._show_saved_popup("Restored Backup", f"{res.doc_count} docs, {res.link_count} links")

    def _open_change_password(self) -> None:
        acct = get_active_account(self.master_app.db)
        if acct is None:
            messagebox.showinfo("No Account", "Create a Login ID first.", parent=self)
            return
        dlg = ChangePasswordDialog(self.master_app, self.master_app.db, acct.login_id)
        dlg.grab_set()

    def _open_regen_recovery_key(self) -> None:
        acct = get_active_account(self.master_app.db)
        if acct is None:
            return
        dlg = ChangePasswordDialog(self.master_app, self.master_app.db, acct.login_id, recovery_only=True)
        dlg.grab_set()

    def _lock_app_now(self) -> None:
        lock_local_session(self.master_app.db)
        self.destroy()
        self.master_app._re_authenticate_or_exit()

    def _sign_out_stop_sync(self) -> None:
        if not messagebox.askyesno(
            "Sign Out & Stop Sync",
            "Sign out and stop the 24-hour background sync daemon on this PC until you sign back in?",
            parent=self,
        ):
            return
        sign_out_and_stop_sync(self.master_app.db)
        self.destroy()
        self.master_app._allow_background_handover = False
        self.master_app._on_close()

    def _open_activation_prompt(self) -> None:
        db = self.master_app.db
        self.destroy()
        gate = ActivationGateWindow(db, initial_message="Enter your 25-character Product Key (XXXXX-XXXXX-XXXXX-XXXXX-XXXXX):")
        gate.grab_set()
        self.master_app.wait_window(gate)
        if gate.activated:
            self.master_app._show_saved_popup("License", "RecallDesk Activated")

    def refresh_theme(self, old_theme: dict[str, Any] | None = None) -> None:
        if not self.winfo_exists():
            return
        if old_theme:
            _recolor_ctk_widget_tree(self, old_theme)
        self.configure(fg_color=_THEME["bg"])
        if self.theme_seg.winfo_exists():
            self.theme_seg.set(self.master_app._current_theme)


class DesignStudioDialog(_SafeCTkToplevel):
    """No-code Live UI/UX Customizer: change colors, font sizes & layout with instant preview."""

    def __init__(self, master: RecallDeskApp) -> None:
        super().__init__(master)
        self.master_app = master
        ff = master._font_family
        self._original_theme = master._current_theme
        self._original_cfg = DesignConfig(**asdict(master.design))
        self._draft = DesignConfig(**asdict(master.design))
        self._rebuild_job: str | None = None
        self._swatch_widgets: dict[str, tuple[ctk.CTkFrame, ctk.CTkLabel, ctk.CTkFrame, ctk.CTkLabel, ctk.CTkButton]] = {}
        self._slider_readouts: dict[str, ctk.CTkLabel] = {}
        self._sliders: dict[str, ctk.CTkSlider] = {}
        self._slider_cards: list[tuple[ctk.CTkFrame, ctk.CTkLabel, ctk.CTkLabel, ctk.CTkSlider]] = []

        self.configure(fg_color=_THEME["bg"])
        self.title("RecallDesk — Live UI & UX Studio")
        w, h = 440, 680
        self.minsize(400, 580)
        self.transient(master)
        if ICON_ICO_PATH.exists():
            self.after(150, lambda: self.iconbitmap(str(ICON_ICO_PATH)))
        self._position_side_by_side(w, h)
        self.protocol("WM_DELETE_WINDOW", self._cancel_and_close)

        # Bottom action bar packed first so Save is always visible
        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=16, pady=(8, 14))
        ctk.CTkButton(
            bottom,
            text="Save Design",
            height=36,
            corner_radius=10,
            fg_color="#16A34A",
            hover_color="#15803D",
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            command=self._save_and_close,
        ).pack(side="left")
        ctk.CTkButton(
            bottom,
            text="Reset Default",
            height=36,
            corner_radius=10,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=self._reset_default,
        ).pack(side="left", padx=(8, 0))
        ctk.CTkButton(
            bottom,
            text="Cancel",
            width=82,
            height=36,
            corner_radius=10,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["muted"],
            font=ctk.CTkFont(family=ff, size=FS_UI),
            command=self._cancel_and_close,
        ).pack(side="right")

        # Top Header + Quick Dark/Light toggle
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=16, pady=(14, 6))
        ctk.CTkLabel(
            hdr,
            text="Live UI Customizer",
            font=ctk.CTkFont(family=ff, size=FS_TITLE, weight="bold"),
            text_color=_THEME["text"],
        ).pack(side="left")
        self.mode_seg = ctk.CTkSegmentedButton(
            hdr,
            values=["Dark", "Light"],
            variable=master.theme_var,
            height=30,
            corner_radius=8,
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            fg_color=_THEME["panel"],
            selected_color=_THEME["selected"],
            selected_hover_color=_THEME["selected"],
            unselected_color=_THEME["panel"],
            unselected_hover_color=_THEME["surface"],
            text_color=_THEME["text"],
            command=self._on_mode_switched,
        )
        self.mode_seg.pack(side="right")

        ctk.CTkLabel(
            self,
            text="Adjust colors, font sizes & panel widths below — RecallDesk updates live beside this window.",
            wraplength=400,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            text_color=_THEME["muted"],
        ).pack(anchor="w", padx=16, pady=(0, 8))

        self.tabs = ctk.CTkTabview(
            self,
            corner_radius=10,
            fg_color=_THEME["panel"],
            segmented_button_fg_color=_THEME["surface"],
            segmented_button_selected_color=_THEME["primary"],
            segmented_button_selected_hover_color=_THEME["primary_hover"],
            segmented_button_unselected_color=_THEME["surface"],
            segmented_button_unselected_hover_color=_THEME["selected"],
            text_color=_THEME["text"],
        )
        self.tabs.pack(fill="both", expand=True, padx=16, pady=(0, 4))

        tab_colors = self.tabs.add("Colors")
        tab_typo = self.tabs.add("Fonts & Sizes")
        tab_layout = self.tabs.add("Layout")

        self._build_colors_tab(tab_colors, ff)
        self._build_typo_tab(tab_typo, ff)
        self._build_layout_tab(tab_layout, ff)

    def _position_side_by_side(self, w: int, h: int) -> None:
        try:
            self.master_app.update_idletasks()
            scale = float(self.master_app._get_window_scaling()) or 1.0
            sw = int(self.winfo_screenwidth() / scale)
            sh = int(self.winfo_screenheight() / scale)
            mx = int(self.master_app.winfo_rootx() / scale)
            mw = int(self.master_app.winfo_width() / scale)
            my = max(12, int(self.master_app.winfo_rooty() / scale))
            if mx + mw + w + 16 <= sw:
                px = mx + mw + 10
            elif mx - w - 12 >= 0:
                px = mx - w - 10
            else:
                px = max(8, sw - w - 16)
            py = min(my, max(12, sh - h - 48))
            self.geometry(f"{w}x{min(h, sh - 60)}+{px}+{py}")
        except Exception:
            self.geometry(f"{w}x{h}")

    def _build_colors_tab(self, parent: ctk.CTkFrame, ff: str) -> None:
        scroll = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=2, pady=2)

        ctk.CTkLabel(
            scroll,
            text="1-Click Color Presets",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=6, pady=(4, 6))

        self.preset_var = ctk.StringVar(value="Choose preset…")
        self.preset_menu = ctk.CTkOptionMenu(
            scroll,
            variable=self.preset_var,
            values=list(THEME_PRESETS.keys()),
            height=34,
            corner_radius=8,
            font=ctk.CTkFont(family=ff, size=FS_UI),
            fg_color=_THEME["surface"],
            button_color=_THEME["border"],
            button_hover_color=_THEME["selected"],
            dropdown_fg_color=_THEME["surface"],
            dropdown_hover_color=_THEME["selected"],
            dropdown_text_color=_THEME["text"],
            text_color=_THEME["text"],
            command=self._on_preset_selected,
        )
        self.preset_menu.pack(fill="x", padx=6, pady=(0, 12))

        ctk.CTkLabel(
            scroll,
            text="Custom Colors (edits current Light or Dark mode)",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=6, pady=(0, 6))

        color_rows = [
            ("bg", "Main Background"),
            ("panel", "Sidebar & Panels"),
            ("surface", "Input & Card Fill"),
            ("text", "Primary Text"),
            ("muted", "Secondary / Muted Text"),
            ("primary_color", "Primary Accent & Buttons"),
            ("selected", "Selected Row / Highlight"),
            ("accent_text", "Highlight Text"),
            ("border", "Borders & Dividers"),
        ]
        for token_key, label in color_rows:
            row = ctk.CTkFrame(scroll, corner_radius=8, fg_color=_THEME["surface"], border_width=1, border_color=_THEME["border"])
            row.pack(fill="x", padx=6, pady=3)
            swatch = ctk.CTkFrame(row, width=26, height=26, corner_radius=6, fg_color=self._get_color_attr(token_key), border_width=1, border_color=_THEME["border"])
            swatch.pack(side="left", padx=(8, 8), pady=6)
            name_lbl = ctk.CTkLabel(row, text=label, font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"), text_color=_THEME["text"], anchor="w")
            name_lbl.pack(side="left", fill="x", expand=True)
            hex_lbl = ctk.CTkLabel(row, text=self._get_color_attr(token_key), font=ctk.CTkFont(family=ff, size=FS_CAPTION), text_color=_THEME["muted"], width=68)
            hex_lbl.pack(side="left", padx=4)
            pick_btn = ctk.CTkButton(
                row,
                text="Pick",
                width=54,
                height=26,
                corner_radius=6,
                font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
                fg_color=_THEME["selected"],
                hover_color=_THEME["selected"],
                text_color=_THEME["accent_text"],
                command=lambda k=token_key: self._pick_color(k),
            )
            pick_btn.pack(side="right", padx=6, pady=5)
            self._swatch_widgets[token_key] = (swatch, hex_lbl, row, name_lbl, pick_btn)

    def _build_typo_tab(self, parent: ctk.CTkFrame, ff: str) -> None:
        scroll = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=2, pady=2)

        ctk.CTkLabel(
            scroll,
            text="Font Family",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=6, pady=(4, 4))

        self.font_var = ctk.StringVar(value=self._draft.font_family)
        self.font_menu = ctk.CTkOptionMenu(
            scroll,
            variable=self.font_var,
            values=_available_ui_fonts(),
            height=34,
            corner_radius=8,
            font=ctk.CTkFont(family=ff, size=FS_UI),
            fg_color=_THEME["surface"],
            button_color=_THEME["border"],
            button_hover_color=_THEME["selected"],
            dropdown_fg_color=_THEME["surface"],
            dropdown_hover_color=_THEME["selected"],
            dropdown_text_color=_THEME["text"],
            text_color=_THEME["text"],
            command=self._on_font_selected,
        )
        self.font_menu.pack(fill="x", padx=6, pady=(0, 12))

        slider_specs = [
            ("table_row_size", "Table Row Text", 6, 20, True),
            ("table_row_height", "Table Row Height", 28, 56, True),
            ("table_head_size", "Table Column Headers", 6, 16, True),
            ("transcript_size", "Transcript / Description", 6, 16, False),
            ("title_size", "App & Item Titles", 16, 32, False),
            ("body_size", "Search & Modal Body", 13, 22, False),
            ("ui_size", "Sidebar & Action Buttons", 12, 18, False),
            ("caption_size", "Captions & Metadata", 11, 16, False),
        ]
        for attr, label, lo, hi, instant_tree in slider_specs:
            self._add_slider(scroll, ff, attr, label, lo, hi, instant_tree=instant_tree)

    def _build_layout_tab(self, parent: ctk.CTkFrame, ff: str) -> None:
        scroll = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=2, pady=2)

        self._add_slider(scroll, ff, "sidebar_width", "Left Sidebar Width", 180, 280, instant_tree=False)
        self._add_slider(scroll, ff, "inspector_width", "Right Detail Panel Width", 260, 480, instant_tree=False)
        self._add_slider(scroll, ff, "corner_radius", "Corner Roundness", 2, 16, instant_tree=False)

        self.thumb_var = ctk.BooleanVar(value=self._draft.show_thumbnail)
        ctk.CTkSwitch(
            scroll,
            text="Show Thumbnail Banner in Right Panel",
            variable=self.thumb_var,
            font=ctk.CTkFont(family=ff, size=FS_UI),
            text_color=_THEME["text"],
            progress_color=_THEME["primary"],
            command=self._on_toggle_layout_opt,
        ).pack(anchor="w", padx=8, pady=(12, 10))

        ctk.CTkLabel(
            scroll,
            text="Transcript Section Visibility",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=8, pady=(4, 4))

        mode_map = {"auto": "Auto (Hide Empty)", "always": "Always Show", "hide": "Always Hide"}
        self.transcript_var = ctk.StringVar(value=mode_map.get(self._draft.transcript_mode, "Auto (Hide Empty)"))
        self.transcript_menu = ctk.CTkOptionMenu(
            scroll,
            variable=self.transcript_var,
            values=list(mode_map.values()),
            height=34,
            corner_radius=8,
            font=ctk.CTkFont(family=ff, size=FS_UI),
            fg_color=_THEME["surface"],
            button_color=_THEME["border"],
            button_hover_color=_THEME["selected"],
            dropdown_fg_color=_THEME["surface"],
            dropdown_hover_color=_THEME["selected"],
            dropdown_text_color=_THEME["text"],
            text_color=_THEME["text"],
            command=self._on_transcript_mode_changed,
        )
        self.transcript_menu.pack(fill="x", padx=8, pady=(0, 8))

    def _add_slider(self, parent: ctk.CTkScrollableFrame, ff: str, attr: str, label: str, lo: int, hi: int, *, instant_tree: bool) -> None:
        card = ctk.CTkFrame(parent, corner_radius=8, fg_color=_THEME["surface"], border_width=1, border_color=_THEME["border"])
        card.pack(fill="x", padx=6, pady=4)
        top = ctk.CTkFrame(card, fg_color="transparent")
        top.pack(fill="x", padx=10, pady=(6, 0))
        title_lbl = ctk.CTkLabel(top, text=label, font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"), text_color=_THEME["text"])
        title_lbl.pack(side="left")
        val = int(getattr(self._draft, attr))
        val_lbl = ctk.CTkLabel(top, text=f"{val} px", font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"), text_color=_THEME["accent_text"])
        val_lbl.pack(side="right")
        slider = ctk.CTkSlider(
            card,
            from_=lo,
            to=hi,
            number_of_steps=hi - lo,
            progress_color=_THEME["primary"],
            button_color=_THEME["primary"],
            button_hover_color=_THEME["primary_hover"],
            command=lambda raw, a=attr, it=instant_tree: self._on_slider_moved(a, int(round(raw)), it),
        )
        slider.set(val)
        slider.pack(fill="x", padx=10, pady=(4, 8))
        self._slider_readouts[attr] = val_lbl
        self._sliders[attr] = slider
        self._slider_cards.append((card, title_lbl, val_lbl, slider))

    def _color_attr_for_mode(self, token_key: str) -> str:
        if token_key == "primary_color":
            return "primary_color"
        prefix = "dark_" if self.master_app._current_theme == "Dark" else "light_"
        return prefix + token_key

    def _get_color_attr(self, token_key: str) -> str:
        return str(getattr(self._draft, self._color_attr_for_mode(token_key)))

    def _refresh_swatches(self) -> None:
        for token_key, (swatch, hex_lbl, row, name_lbl, pick_btn) in self._swatch_widgets.items():
            val = self._get_color_attr(token_key)
            swatch.configure(fg_color=val, border_color=_THEME["border"])
            hex_lbl.configure(text=val, text_color=_THEME["muted"])
            row.configure(fg_color=_THEME["surface"], border_color=_THEME["border"])
            name_lbl.configure(text_color=_THEME["text"])
            pick_btn.configure(fg_color=_THEME["selected"], hover_color=_THEME["selected"], text_color=_THEME["accent_text"])

    def refresh_theme(self, old_theme: dict[str, Any] | None = None) -> None:
        if not self.winfo_exists():
            return
        if old_theme:
            _recolor_ctk_widget_tree(self, old_theme)
        self.configure(fg_color=_THEME["bg"])
        if hasattr(self, "mode_seg") and self.mode_seg.winfo_exists():
            self.mode_seg.configure(
                fg_color=_THEME["panel"],
                selected_color=_THEME["selected"],
                selected_hover_color=_THEME["selected"],
                unselected_color=_THEME["panel"],
                unselected_hover_color=_THEME["surface"],
                text_color=_THEME["text"],
            )
            self.mode_seg.set(self.master_app._current_theme)
        self.tabs.configure(
            fg_color=_THEME["panel"],
            segmented_button_fg_color=_THEME["surface"],
            segmented_button_selected_color=_THEME["primary"],
            segmented_button_selected_hover_color=_THEME["primary_hover"],
            segmented_button_unselected_color=_THEME["surface"],
            segmented_button_unselected_hover_color=_THEME["selected"],
            text_color=_THEME["text"],
        )
        for menu_name in ("preset_menu", "font_menu", "transcript_menu"):
            menu = getattr(self, menu_name, None)
            if menu is not None and menu.winfo_exists():
                menu.configure(
                    fg_color=_THEME["surface"],
                    button_color=_THEME["border"],
                    button_hover_color=_THEME["selected"],
                    dropdown_fg_color=_THEME["surface"],
                    dropdown_hover_color=_THEME["selected"],
                    dropdown_text_color=_THEME["text"],
                    text_color=_THEME["text"],
                )
        for card, title_lbl, val_lbl, slider in self._slider_cards:
            if card.winfo_exists():
                card.configure(fg_color=_THEME["surface"], border_color=_THEME["border"])
                title_lbl.configure(text_color=_THEME["text"])
                val_lbl.configure(text_color=_THEME["accent_text"])
                slider.configure(
                    progress_color=_THEME["primary"],
                    button_color=_THEME["primary"],
                    button_hover_color=_THEME["primary_hover"],
                )
        self._refresh_swatches()

    def _on_mode_switched(self, mode: str) -> None:
        self.master_app._switch_theme(mode)

    def _on_preset_selected(self, preset_name: str) -> None:
        self._draft = apply_preset(self._draft, preset_name)
        self.master_app.apply_design_live(self._draft, rebuild=False)

    def _pick_color(self, token_key: str) -> None:
        current = self._get_color_attr(token_key)
        _rgb, chosen_hex = colorchooser.askcolor(color=current, parent=self, title=f"Pick {token_key} color")
        if not chosen_hex:
            return
        hex_upper = chosen_hex.upper()
        attr = self._color_attr_for_mode(token_key)
        setattr(self._draft, attr, hex_upper)
        if attr == "primary_color":
            self._draft.primary_hover = hex_upper
        self.master_app.apply_design_live(self._draft, rebuild=False)

    def _on_font_selected(self, font_name: str) -> None:
        self._draft.font_family = font_name
        self.master_app.apply_design_live(self._draft, rebuild=True)

    def _on_slider_moved(self, attr: str, value: int, instant_tree: bool) -> None:
        setattr(self._draft, attr, value)
        if attr in self._slider_readouts:
            self._slider_readouts[attr].configure(text=f"{value} px")
        if instant_tree:
            self.master_app.apply_design_live(self._draft, rebuild=False)
            return
        if self._rebuild_job is not None:
            self.after_cancel(self._rebuild_job)
        self._rebuild_job = self.after(120, lambda: self._flush_live_rebuild())

    def _flush_live_rebuild(self) -> None:
        self._rebuild_job = None
        self.master_app.apply_design_live(self._draft, rebuild=True)

    def _on_toggle_layout_opt(self) -> None:
        self._draft.show_thumbnail = bool(self.thumb_var.get())
        self.master_app.apply_design_live(self._draft, rebuild=True)

    def _on_transcript_mode_changed(self, label: str) -> None:
        reverse_map = {"Auto (Hide Empty)": "auto", "Always Show": "always", "Always Hide": "hide"}
        self._draft.transcript_mode = reverse_map.get(label, "auto")
        self.master_app.apply_design_live(self._draft, rebuild=True)

    def _save_and_close(self) -> None:
        save_design_config(self.master_app.db, self._draft)
        self.master_app.apply_design_live(self._draft, rebuild=True)
        self.master_app._show_saved_popup("UI Design", "Custom Theme & Layout")
        self.destroy()

    def _reset_default(self) -> None:
        self._draft = DesignConfig()
        self.preset_var.set("Choose preset…")
        for attr, slider in self._sliders.items():
            val = int(getattr(self._draft, attr))
            slider.set(val)
            self._slider_readouts[attr].configure(text=f"{val} px")
        self.font_var.set(self._draft.font_family)
        self.thumb_var.set(self._draft.show_thumbnail)
        self.transcript_var.set("Auto (Hide Empty)")
        self.master_app.apply_design_live(self._draft, rebuild=True)
        self.refresh_theme()

    def _cancel_and_close(self) -> None:
        if self._rebuild_job is not None:
            try:
                self.after_cancel(self._rebuild_job)
            except Exception:
                pass
        if self.master_app._current_theme != self._original_theme:
            self.master_app._switch_theme(self._original_theme)
        self.master_app.apply_design_live(self._original_cfg, rebuild=True)
        self.destroy()


class ActivationGateWindow(ctk.CTk):
    """Device-locked & time-limited beta activation gate shown prior to launching RecallDesk."""

    def __init__(
        self,
        db: DocumentDatabase,
        *,
        initial_message: str = "",
        license_path: Path | None = None,
    ) -> None:
        _set_windows_app_id()
        super().__init__()
        self.db = db
        self.license_path = license_path
        self.activated = False
        self.device_id = get_device_id()

        ff = _resolve_font_family()
        saved_theme = db.get_setting("ui_theme", "Dark")
        try:
            mode = normalize_theme_mode(saved_theme)
        except ValueError:
            mode = "Dark"
        ctk.set_appearance_mode(mode)

        self.configure(fg_color=_THEME["bg"])
        self.title("RecallDesk — Device Activation")
        self.geometry("580x490")
        self.resizable(False, False)
        if not ICON_ICO_PATH.exists():
            generate_app_icons()
        if ICON_ICO_PATH.exists():
            self.iconbitmap(str(ICON_ICO_PATH))
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        # Bottom action buttons
        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=24, pady=(8, 20))
        ctk.CTkButton(
            bottom,
            text="Exit",
            width=96,
            height=36,
            corner_radius=10,
            fg_color="transparent",
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["muted"],
            font=ctk.CTkFont(family=ff, size=FS_UI),
            command=self._cancel,
        ).pack(side="left")
        self.activate_btn = ctk.CTkButton(
            bottom,
            text="Activate RecallDesk",
            width=180,
            height=38,
            corner_radius=10,
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            command=self._submit,
        )
        self.activate_btn.pack(side="right")

        ctk.CTkLabel(
            self,
            text="RecallDesk — Product Activation",
            font=ctk.CTkFont(family=ff, size=FS_TITLE, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=24, pady=(20, 4))
        ctk.CTkLabel(
            self,
            text="Your 14-day free trial has ended. Share your Device ID below to receive a personal "
            "25-character Product Key (XXXXX-XXXXX-XXXXX-XXXXX-XXXXX) locked to this Windows PC.",
            wraplength=528,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            text_color=_THEME["muted"],
        ).pack(anchor="w", padx=24, pady=(0, 14))

        # Step 1: Device ID
        dev_card = ctk.CTkFrame(self, corner_radius=10, fg_color=_THEME["panel"], border_width=1, border_color=_THEME["border"])
        dev_card.pack(fill="x", padx=24, pady=(0, 12))
        ctk.CTkLabel(
            dev_card,
            text="1. YOUR WINDOWS DEVICE ID",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            text_color=_THEME["accent_text"],
        ).pack(anchor="w", padx=14, pady=(12, 6))
        dev_row = ctk.CTkFrame(dev_card, fg_color="transparent")
        dev_row.pack(fill="x", padx=14, pady=(0, 14))
        self.dev_entry = ctk.CTkEntry(
            dev_row,
            height=36,
            corner_radius=8,
            fg_color=_THEME["surface"],
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family="Consolas", size=FS_UI, weight="bold"),
        )
        self.dev_entry.insert(0, self.device_id)
        self.dev_entry.configure(state="readonly")
        self.dev_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.copy_dev_btn = ctk.CTkButton(
            dev_row,
            text="Copy Device ID",
            width=132,
            height=36,
            corner_radius=8,
            fg_color=_THEME["selected"],
            hover_color=_THEME["selected"],
            text_color=_THEME["accent_text"],
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            command=self._copy_device_id,
        )
        self.copy_dev_btn.pack(side="right")

        # Step 2: Paste Activation Key
        key_card = ctk.CTkFrame(self, corner_radius=10, fg_color=_THEME["panel"], border_width=1, border_color=_THEME["border"])
        key_card.pack(fill="x", padx=24, pady=(0, 10))
        ctk.CTkLabel(
            key_card,
            text="2. ENTER YOUR 25-CHAR PRODUCT KEY (XXXXX-XXXXX-XXXXX-XXXXX-XXXXX)",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            text_color=_THEME["accent_text"],
        ).pack(anchor="w", padx=14, pady=(12, 6))
        self.key_box = ctk.CTkTextbox(
            key_card,
            height=64,
            wrap="word",
            corner_radius=8,
            fg_color=_THEME["surface"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family="Consolas", size=FS_UI, weight="bold"),
        )
        self.key_box.pack(fill="x", padx=14, pady=(0, 12))

        self.feedback_lbl = ctk.CTkLabel(
            self,
            text=initial_message,
            wraplength=528,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            text_color=("#B91C1C", "#F87171") if initial_message else _THEME["muted"],
        )
        self.feedback_lbl.pack(anchor="w", padx=24, pady=(4, 0))

    def _windows_set_titlebar_color(self, color_mode: str) -> None:
        self._deactivate_windows_window_header_manipulation = True
        try:
            self.after(20, lambda m=color_mode: _set_win32_titlebar_mode(self, m))
        except Exception:
            pass

    def _copy_device_id(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.device_id)
        self.feedback_lbl.configure(
            text=f"Copied {self.device_id}. Send this code to receive your Activation Key.",
            text_color=_THEME["accent_text"],
        )

    def _submit(self) -> None:
        token = self.key_box.get("1.0", "end").strip()
        status = activate_license_token(token, db=self.db, license_path=self.license_path)
        if not status.valid:
            self.feedback_lbl.configure(text=status.reason, text_color=("#B91C1C", "#F87171"))
            return
        self.activated = True
        self.destroy()

    def _cancel(self) -> None:
        self.activated = False
        self.destroy()


def prompt_for_activation(
    db: DocumentDatabase,
    *,
    initial_message: str = "",
    license_path: Path | None = None,
) -> bool:
    """Show the Activation Gate dialog and return True iff valid device-bound license is installed."""
    gate = ActivationGateWindow(db, initial_message=initial_message, license_path=license_path)
    gate.mainloop()
    return bool(gate.activated)


class AccountGateWindow(ctk.CTk):
    """Minimal self-signup / sign-in / offline recovery login gate for RecallDesk startup."""

    def __init__(self, db: DocumentDatabase) -> None:
        super().__init__()
        self.db = db
        self.authenticated = False
        needs_signup, _needs_signin = should_prompt_login_on_launch(db)
        self._mode = "signup" if needs_signup else "signin"
        self._pending_recovery_key = ""

        ff = load_design_config(db).font_family
        self._ff = ff
        mode = _THEME.get("mode", "Dark")
        ctk.set_appearance_mode(mode.lower())
        self.configure(fg_color=_THEME["bg"])
        self.title("RecallDesk — Workspace Sign In")
        self.geometry("460x500")
        self.minsize(430, 460)
        if ICON_ICO_PATH.exists():
            self.after(150, lambda: self.iconbitmap(str(ICON_ICO_PATH)))
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        self._container = ctk.CTkFrame(self, fg_color="transparent")
        self._container.pack(fill="both", expand=True, padx=26, pady=24)
        self._render_view()

    def _clear_container(self) -> None:
        for child in self._container.winfo_children():
            child.destroy()

    def _render_view(self) -> None:
        self._clear_container()
        ff = self._ff
        acct = get_active_account(self.db)

        if self._pending_recovery_key:
            ctk.CTkLabel(
                self._container,
                text="Save Your Recovery Key",
                font=ctk.CTkFont(family=ff, size=FS_TITLE, weight="bold"),
                text_color=_THEME["text"],
            ).pack(anchor="w")
            ctk.CTkLabel(
                self._container,
                text="Write this down or keep it safe. Because all files stay 100% local (no cloud server), this key is the only way to reset a forgotten password without losing access:",
                wraplength=400,
                justify="left",
                font=ctk.CTkFont(family=ff, size=FS_CAPTION),
                text_color=_THEME["muted"],
            ).pack(anchor="w", pady=(6, 12))
            box = ctk.CTkFrame(self._container, corner_radius=10, fg_color=_THEME["panel"], border_width=1, border_color=_THEME["border"])
            box.pack(fill="x", pady=(0, 12))
            ctk.CTkLabel(
                box,
                text=self._pending_recovery_key,
                font=ctk.CTkFont(family="Consolas", size=18, weight="bold"),
                text_color=_THEME["accent_text"],
            ).pack(pady=16)
            ctk.CTkButton(
                self._container,
                text="Copy Recovery Key",
                height=36,
                corner_radius=8,
                fg_color=_THEME["surface"],
                hover_color=_THEME["selected"],
                border_width=1,
                border_color=_THEME["border"],
                text_color=_THEME["text"],
                font=ctk.CTkFont(family=ff, size=FS_UI),
                command=lambda: [self.clipboard_clear(), self.clipboard_append(self._pending_recovery_key)],
            ).pack(fill="x", pady=(0, 10))
            ctk.CTkButton(
                self._container,
                text="I Saved It — Continue to RecallDesk",
                height=40,
                corner_radius=10,
                fg_color=_THEME["primary"],
                hover_color=_THEME["primary_hover"],
                text_color="#FFFFFF",
                font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
                command=self._finish_success,
            ).pack(fill="x", pady=(4, 0))
            return

        heading = {
            "signup": "Create Local Account",
            "signin": "Sign In to RecallDesk",
            "recover": "Reset Forgotten Password",
        }[self._mode]
        subtitle = {
            "signup": "Pick a Login ID & password. Your files stay private on your PC.",
            "signin": f"Unlock local workspace{f' ({acct.login_id})' if acct else ''}.",
            "recover": "Enter your Login ID, 16-char Recovery Key, and a new password.",
        }[self._mode]

        ctk.CTkLabel(
            self._container,
            text=heading,
            font=ctk.CTkFont(family=ff, size=FS_TITLE, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w")
        ctk.CTkLabel(
            self._container,
            text=subtitle,
            wraplength=400,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            text_color=_THEME["muted"],
        ).pack(anchor="w", pady=(4, 14))

        card = ctk.CTkFrame(self._container, corner_radius=12, fg_color=_THEME["panel"], border_width=1, border_color=_THEME["border"])
        card.pack(fill="x")

        ctk.CTkLabel(card, text="Login ID (3–32 chars)", font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"), text_color=_THEME["muted"]).pack(anchor="w", padx=16, pady=(14, 2))
        self.login_entry = ctk.CTkEntry(card, height=36, corner_radius=8, fg_color=_THEME["surface"], border_color=_THEME["border"], text_color=_THEME["text"])
        self.login_entry.pack(fill="x", padx=16, pady=(0, 8))
        if acct:
            self.login_entry.insert(0, acct.login_id)

        if self._mode == "recover":
            ctk.CTkLabel(card, text="Recovery Key (REC-XXXX-XXXX-XXXX-XXXX)", font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"), text_color=_THEME["muted"]).pack(anchor="w", padx=16, pady=(4, 2))
            self.rec_entry = ctk.CTkEntry(card, height=36, corner_radius=8, fg_color=_THEME["surface"], border_color=_THEME["border"], text_color=_THEME["text"])
            self.rec_entry.pack(fill="x", padx=16, pady=(0, 8))

        pw_label = "New Password (min 6 chars)" if self._mode in ("signup", "recover") else "Password"
        ctk.CTkLabel(card, text=pw_label, font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"), text_color=_THEME["muted"]).pack(anchor="w", padx=16, pady=(4, 2))
        self.pw_entry = ctk.CTkEntry(card, height=36, show="•", corner_radius=8, fg_color=_THEME["surface"], border_color=_THEME["border"], text_color=_THEME["text"])
        self.pw_entry.pack(fill="x", padx=16, pady=(0, 8))

        if self._mode in ("signup", "recover"):
            ctk.CTkLabel(card, text="Confirm Password", font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"), text_color=_THEME["muted"]).pack(anchor="w", padx=16, pady=(4, 2))
            self.confirm_entry = ctk.CTkEntry(card, height=36, show="•", corner_radius=8, fg_color=_THEME["surface"], border_color=_THEME["border"], text_color=_THEME["text"])
            self.confirm_entry.pack(fill="x", padx=16, pady=(0, 8))

        if self._mode in ("signup", "signin"):
            self.keep_var = ctk.BooleanVar(value=True)
            ctk.CTkCheckBox(
                card,
                text="Keep me signed in on this PC",
                variable=self.keep_var,
                font=ctk.CTkFont(family=ff, size=FS_CAPTION),
                text_color=_THEME["text"],
            ).pack(anchor="w", padx=16, pady=(4, 14))
        else:
            ctk.CTkFrame(card, height=10, fg_color="transparent").pack()

        self.auth_err_lbl = ctk.CTkLabel(
            self._container,
            text="",
            wraplength=400,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"),
            text_color=("#B91C1C", "#F87171"),
        )
        self.auth_err_lbl.pack(anchor="w", pady=(8, 4))

        btns = ctk.CTkFrame(self._container, fg_color="transparent")
        btns.pack(fill="x", pady=(6, 0))
        if self._mode == "signin":
            ctk.CTkButton(
                btns,
                text="Forgot / Recover",
                width=136,
                height=36,
                corner_radius=8,
                fg_color="transparent",
                border_width=1,
                border_color=_THEME["border"],
                text_color=_THEME["text"],
                font=ctk.CTkFont(family=ff, size=FS_CAPTION),
                command=lambda: [setattr(self, "_mode", "recover"), self._render_view()],
            ).pack(side="left")
        elif self._mode == "recover":
            ctk.CTkButton(
                btns,
                text="Back to Sign In",
                width=124,
                height=36,
                corner_radius=8,
                fg_color="transparent",
                border_width=1,
                border_color=_THEME["border"],
                text_color=_THEME["text"],
                font=ctk.CTkFont(family=ff, size=FS_CAPTION),
                command=lambda: [setattr(self, "_mode", "signin"), self._render_view()],
            ).pack(side="left")

        cta = {"signup": "Create Account", "signin": "Sign In", "recover": "Reset & Sign In"}[self._mode]
        ctk.CTkButton(
            btns,
            text=cta,
            height=38,
            corner_radius=10,
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            command=self._submit,
        ).pack(side="right")

        self.pw_entry.bind("<Return>", lambda _e: self._submit())
        self.after(60, lambda: (self.pw_entry if (acct and self._mode == "signin") else self.login_entry).focus_set())

    def _submit(self) -> None:
        uid = self.login_entry.get().strip()
        pw = self.pw_entry.get()
        try:
            if self._mode == "signup":
                if pw != self.confirm_entry.get():
                    raise ValueError("Passwords do not match.")
                created = create_local_account(self.db, uid, pw, keep_signed_in=bool(self.keep_var.get()))
                self._pending_recovery_key = created.recovery_key
                self._render_view()
                return
            if self._mode == "recover":
                if pw != self.confirm_entry.get():
                    raise ValueError("Passwords do not match.")
                reset = reset_password_with_recovery_key(self.db, uid, self.rec_entry.get().strip(), pw)
                self._pending_recovery_key = reset.recovery_key
                self._render_view()
                return
            res = authenticate_local_account(self.db, uid, pw, keep_signed_in=bool(self.keep_var.get()))
            if not res.ok:
                raise ValueError(res.reason)
            self._finish_success()
        except ValueError as exc:
            self.auth_err_lbl.configure(text=str(exc))

    def _finish_success(self) -> None:
        self.authenticated = True
        self.destroy()

    def _cancel(self) -> None:
        self.authenticated = False
        self.destroy()


def prompt_for_account_login(db: DocumentDatabase) -> bool:
    """Display the Login / Create Account gate and return True if user authenticated cleanly."""
    gate = AccountGateWindow(db)
    gate.mainloop()
    return bool(gate.authenticated)


class ChangePasswordDialog(ctk.CTkToplevel):
    """Change current password or regenerate offline Recovery Key inside Settings."""

    def __init__(self, master: RecallDeskApp, db: DocumentDatabase, login_id: str, *, recovery_only: bool = False) -> None:
        super().__init__(master)
        self.master_app = master
        self.db = db
        self.login_id = login_id
        self.recovery_only = recovery_only
        ff = master._font_family
        self.configure(fg_color=_THEME["bg"])
        self.title("Recovery Key" if recovery_only else "Change Password")
        self.geometry("420x310")
        self.transient(master)

        ctk.CTkLabel(
            self,
            text=f"Regenerate Recovery Key ({login_id})" if recovery_only else f"Change Password ({login_id})",
            font=ctk.CTkFont(family=ff, size=FS_BODY, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=20, pady=(18, 8))

        ctk.CTkLabel(self, text="Current Password", font=ctk.CTkFont(family=ff, size=FS_CAPTION), text_color=_THEME["muted"]).pack(anchor="w", padx=20)
        self.cur_entry = ctk.CTkEntry(self, show="•", height=34, fg_color=_THEME["surface"], border_color=_THEME["border"], text_color=_THEME["text"])
        self.cur_entry.pack(fill="x", padx=20, pady=(2, 8))

        if not recovery_only:
            ctk.CTkLabel(self, text="New Password (min 6 chars)", font=ctk.CTkFont(family=ff, size=FS_CAPTION), text_color=_THEME["muted"]).pack(anchor="w", padx=20)
            self.new_entry = ctk.CTkEntry(self, show="•", height=34, fg_color=_THEME["surface"], border_color=_THEME["border"], text_color=_THEME["text"])
            self.new_entry.pack(fill="x", padx=20, pady=(2, 8))

        self.status_lbl = ctk.CTkLabel(self, text="", wraplength=380, justify="left", font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"), text_color=_THEME["accent_text"])
        self.status_lbl.pack(anchor="w", padx=20, pady=(6, 4))

        ctk.CTkButton(
            self,
            text="Generate New Key" if recovery_only else "Update Password",
            height=36,
            corner_radius=8,
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            command=self._submit,
        ).pack(fill="x", padx=20, pady=(8, 12))

    def _submit(self) -> None:
        cur = self.cur_entry.get()
        try:
            if self.recovery_only:
                key = regenerate_recovery_key(self.db, self.login_id, cur)
                self.clipboard_clear()
                self.clipboard_append(key)
                self.status_lbl.configure(text=f"New Recovery Key (copied):\n{key}")
            else:
                new_ver = change_local_password(self.db, self.login_id, cur, self.new_entry.get())
                self.master_app._show_saved_popup("Password", f"Updated (v{new_ver})")
                self.destroy()
        except ValueError as exc:
            self.status_lbl.configure(text=str(exc), text_color=("#B91C1C", "#F87171"))


class FeedbackDialog(ctk.CTkToplevel):
    """Minimal direct-feedback exporter (Copy Summary, Save Sanitized ZIP, Email Draft)."""

    def __init__(self, master: RecallDeskApp) -> None:
        super().__init__(master)
        self.master_app = master
        ff = master._font_family
        self.configure(fg_color=_THEME["bg"])
        self.title("RecallDesk — Send Feedback")
        self.geometry("540x480")
        self.minsize(480, 440)
        self.transient(master)
        self.grab_set()
        if ICON_ICO_PATH.exists():
            self.after(150, lambda: self.iconbitmap(str(ICON_ICO_PATH)))

        ctk.CTkLabel(self, text="Send Direct Feedback", font=ctk.CTkFont(family=ff, size=FS_TITLE, weight="bold"), text_color=_THEME["text"]).pack(anchor="w", padx=22, pady=(18, 4))
        ctk.CTkLabel(
            self,
            text="Saves a sanitized feedback package (no files, links, or passwords) you can share directly via WhatsApp or Email.",
            wraplength=490,
            justify="left",
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            text_color=_THEME["muted"],
        ).pack(anchor="w", padx=22, pady=(0, 10))

        self.cat_var = ctk.StringVar(value=FEEDBACK_CATEGORIES[0])
        ctk.CTkOptionMenu(
            self,
            values=list(FEEDBACK_CATEGORIES),
            variable=self.cat_var,
            height=34,
            fg_color=_THEME["surface"],
            button_color=_THEME["border"],
            text_color=_THEME["text"],
        ).pack(fill="x", padx=22, pady=(0, 8))

        self.summary_entry = ctk.CTkEntry(
            self,
            height=36,
            placeholder_text="Short summary (e.g., Instagram reel preview suggestion or sync delay)",
            fg_color=_THEME["surface"],
            border_color=_THEME["border"],
            text_color=_THEME["text"],
        )
        self.summary_entry.pack(fill="x", padx=22, pady=(0, 8))

        self.details_box = ctk.CTkTextbox(
            self,
            height=130,
            corner_radius=8,
            fg_color=_THEME["surface"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=FS_UI),
        )
        self.details_box.pack(fill="both", expand=True, padx=22, pady=(0, 8))

        self.diag_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            self,
            text="Attach sanitized diagnostics (app version, OS, library counts — no secrets)",
            variable=self.diag_var,
            font=ctk.CTkFont(family=ff, size=FS_CAPTION),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=22, pady=(0, 8))

        self.status_lbl = ctk.CTkLabel(self, text="", wraplength=490, justify="left", font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"), text_color=_THEME["accent_text"])
        self.status_lbl.pack(anchor="w", padx=22, pady=(0, 8))

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=22, pady=(0, 18))
        ctk.CTkButton(row, text="Save Feedback ZIP", height=36, corner_radius=8, fg_color=_THEME["primary"], hover_color=_THEME["primary_hover"], text_color="#FFFFFF", font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"), command=self._save_zip).pack(side="left", padx=(0, 8))
        ctk.CTkButton(row, text="Copy Summary", height=36, corner_radius=8, fg_color=_THEME["surface"], hover_color=_THEME["selected"], border_width=1, border_color=_THEME["border"], text_color=_THEME["text"], command=self._copy_summary).pack(side="left", padx=(0, 8))
        ctk.CTkButton(row, text="Email Draft", height=36, corner_radius=8, fg_color="transparent", border_width=1, border_color=_THEME["border"], text_color=_THEME["text"], command=self._open_email).pack(side="left")

    def _collect(self) -> tuple[str, str, str, bool]:
        return (
            self.cat_var.get(),
            self.summary_entry.get().strip(),
            self.details_box.get("1.0", "end").strip(),
            bool(self.diag_var.get()),
        )

    def _save_zip(self) -> None:
        cat, summ, det, diag = self._collect()
        try:
            res = create_feedback_archive(self.master_app.db, category=cat, summary=summ, details=det, include_diagnostics=diag)
            self.clipboard_clear()
            self.clipboard_append(res.summary_text)
            if os.name == "nt":
                os.startfile(str(res.archive_path.parent))  # type: ignore[attr-defined]
            self.status_lbl.configure(text=f"Saved & summary copied: {res.archive_path.name}")
        except ValueError as exc:
            self.status_lbl.configure(text=str(exc), text_color=("#B91C1C", "#F87171"))

    def _copy_summary(self) -> None:
        cat, summ, det, diag = self._collect()
        try:
            txt = build_feedback_text(self.master_app.db, category=cat, summary=summ, details=det, include_diagnostics=diag)
            self.clipboard_clear()
            self.clipboard_append(txt)
            self.status_lbl.configure(text="Feedback summary copied — paste directly into WhatsApp or Email.")
        except ValueError as exc:
            self.status_lbl.configure(text=str(exc), text_color=("#B91C1C", "#F87171"))

    def _open_email(self) -> None:
        cat, summ, det, diag = self._collect()
        try:
            txt = build_feedback_text(self.master_app.db, category=cat, summary=summ, details=det, include_diagnostics=diag)
            mailto = f"mailto:?subject={urllib.parse.quote(f'RecallDesk Feedback: {summ}')}&body={urllib.parse.quote(txt[:1500])}"
            webbrowser.open(mailto)
            self.status_lbl.configure(text="Opened default mail composer with sanitized feedback.")
        except ValueError as exc:
            self.status_lbl.configure(text=str(exc), text_color=("#B91C1C", "#F87171"))


class RecallDeskApp(ctk.CTk):
    """Three-column Knowledge Hub: collapsible left menu, Core table, visual right detail panel."""

    POLL_INTERVAL_SECONDS = 120
    CLOUD_POLL_INTERVAL_SECONDS = 20
    SIDEBAR_EXPANDED = 220
    SIDEBAR_COLLAPSED = 64
    SIDEBAR_AUTO_BREAKPOINT = 1024
    INSPECTOR_DEFAULT_WIDTH = 300
    INSPECTOR_MIN_WIDTH = 260
    INSPECTOR_MAX_WIDTH = 520

    # Primary & source views aligned to the redesigned sidebar
    _PRIMARY_NAV: list[tuple[str, str, str]] = [
        ("◫", "Dashboard", "Dashboard"),
        ("⊞", "All sources", "All Sources"),
        ("✎", "Needs a note", "Needs a note"),
        ("📄", "Documents", "Documents"),
        ("🔗", "Saved links", "Reels & Links"),
        ("📱", "Phone files", "Phone"),
    ]
    _SOURCE_NAV: list[tuple[str, str, str]] = [
        ("▶", "YouTube", "YouTube"),
        ("◎", "Instagram", "Instagram"),
        ("in", "LinkedIn", "LinkedIn"),
        ("💬", "WhatsApp", "WhatsApp"),
    ]

    def __init__(
        self,
        db: DocumentDatabase,
        *,
        share_port: int = DEFAULT_SHARE_PORT,
        allow_background_handover: bool = False,
    ) -> None:
        _set_windows_app_id()
        super().__init__()
        self.db = db
        self._allow_background_handover = allow_background_handover
        self._live_dev = os.environ.get("RECALLDESK_LIVE_DEV") == "1"
        self._dev_signal_path = Path(os.environ["RECALLDESK_DEV_SIGNAL"]) if os.environ.get("RECALLDESK_DEV_SIGNAL") else None
        self._dev_state_path = Path(os.environ["RECALLDESK_DEV_STATE"]) if os.environ.get("RECALLDESK_DEV_STATE") else None
        self.share_port = 0 if self._live_dev else share_port
        self.design: DesignConfig = load_design_config(self.db)
        self._design_studio: DesignStudioDialog | None = None
        self._inspector_user_width = max(
            self.INSPECTOR_MIN_WIDTH,
            min(self.INSPECTOR_MAX_WIDTH, int(self.design.inspector_width)),
        )
        self._sync_design_tokens()
        self.title("RecallDesk — LIVE PREVIEW (Auto-reloads on Ctrl+S)" if self._live_dev else "RecallDesk — Knowledge & Reference Hub")
        self.geometry("1360x780")
        self.minsize(820, 560)

        if not ICON_ICO_PATH.exists() or not ICON_PNG_PATH.exists():
            generate_app_icons()
        if ICON_ICO_PATH.exists():
            self.iconbitmap(str(ICON_ICO_PATH))

        raw_theme = self.db.get_setting("ui_theme", "Dark")
        try:
            saved_theme = normalize_theme_mode(raw_theme)
        except ValueError:
            saved_theme = "Dark"
        self._current_theme = saved_theme
        self.theme_var = ctk.StringVar(value=saved_theme)
        self._settings_dialog: SettingsDialog | None = None
        ctk.set_appearance_mode(saved_theme)

        manual_pref = self.db.get_setting("sidebar_manual_state", "")
        if manual_pref == "collapsed":
            self._sidebar_manual: bool | None = True
            self._sidebar_collapsed = True
        elif manual_pref == "expanded":
            self._sidebar_manual = False
            self._sidebar_collapsed = False
        else:
            self._sidebar_manual = None
            self._sidebar_collapsed = True

        self._last_auto_compact = False
        self._collapsed_by_resize = False
        self._sidebar_width = self.SIDEBAR_COLLAPSED if self._sidebar_collapsed else self.SIDEBAR_EXPANDED
        self._sidebar_anim_id: str | None = None
        self._search_after_id: str | None = None
        self._note_save_after_id: str | None = None
        self._desc_save_after_id: str | None = None
        self._topic_reflow_id: str | None = None
        self._resp_after_id: str | None = None
        self._init_sync_after_id: str | None = None
        self._save_toast: ctk.CTkToplevel | None = None
        self._save_toast_after_id: str | None = None
        self._sync_lock = threading.Lock()
        self._stop_event = threading.Event()

        self._selected_item: SearchResult | None = None
        self._results_by_iid: dict[str, SearchResult] = {}
        self._current_results: list[SearchResult] = []
        self._current_topics: list[str] = []
        self._last_query_key: tuple[str, str, str, str] | None = None
        self._dashboard_dirty: bool = True
        self._dash_last_key: tuple[str, str] | None = None
        self._dash_filter_after_id: str | None = None
        self._source_filter = "Dashboard"
        self._sort_col: str | None = None
        self._sort_reverse = False
        self._nav_buttons: dict[str, _NavRow] = {}
        self._nav_count_labels: dict[str, ctk.CTkLabel] = {}
        self._nav_meta: dict[str, tuple[str, str]] = {}
        self._topic_pool: list[ctk.CTkButton] = []
        self._more_menu: Menu | None = None
        self._preview_open = True
        self._last_inspector_w = 0
        self._splitter_drag_start_x: int | None = None
        self._splitter_drag_start_w: int = self._inspector_user_width
        self._suppress_auto_note = False
        self._tooltips: list[_Tooltip] = []

        self._build_layout()
        self._apply_sidebar_visual_state()
        self._apply_treeview_style(self._current_theme)

        self.bind("<Control-f>", lambda _e: self._focus_search())
        self.bind("<Control-k>", lambda _e: self._focus_search())
        self.bind("<Control-b>", lambda _e: self.toggle_sidebar())
        self.bind("<Control-l>", lambda _e: self._open_save_link_dialog())
        self.bind("<Control-e>", lambda _e: self._export_selected_markdown())
        self.bind("<Control-E>", lambda _e: self._export_selected_markdown())
        self.bind("<Control-U>", lambda _e: self._open_design_studio())
        self.bind("<Control-Shift-U>", lambda _e: self._open_design_studio())
        self.bind("<Escape>", lambda _e: self._clear_search())
        self.bind("<Configure>", self._on_window_resize)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._share_token = self.db.get_or_create_share_token()
        lan_enabled = self.db.get_setting("lan_sharing_enabled", "1") != "0"
        self.tunnel_manager: TunnelManager | None = None
        self.share_server = ShareServerManager(
            self.db,
            port=self.share_port,
            lan_enabled=lan_enabled,
            auth_token=self._share_token,
            on_saved=lambda title: self._safe_ui_call(lambda t=title: self._on_link_saved(f"Captured: '{t}'")),
        )
        self._share_running = self.share_server.start()
        self.share_port = self.share_server.port
        remote_default = "1" if self.db.db_path == DEFAULT_DB_PATH else "0"
        if (
            self._share_running
            and self.share_port != 0
            and not self._live_dev
            and (self._allow_background_handover or self.db.db_path == DEFAULT_DB_PATH)
            and self.db.get_setting("remote_tunnel_enabled", remote_default) != "0"
        ):
            self.set_remote_tunnel_enabled(True)

        self._highlight_nav("Dashboard")
        self._refresh_categories()
        self._restore_live_dev_state()
        self._sync_center_view()
        self._run_search(force=True)
        self._restore_live_dev_selection()
        self._resp_after_id = self.after(100, self._update_responsive_widths)
        if not self._live_dev:
            self._init_sync_after_id = self.after(600, self._trigger_sync_async)
            self._start_watcher_thread()
        else:
            self.after(200, self._poll_live_dev_signal)

    # ── Live Design Customization Sync & Rebuild ────────────────────────────────
    def _sync_design_tokens(self) -> None:
        cfg = self.design
        self._font_family = _resolve_font_family(cfg.font_family)
        self.SIDEBAR_EXPANDED = max(160, int(cfg.sidebar_width))
        self._inspector_user_width = max(
            self.INSPECTOR_MIN_WIDTH,
            min(self.INSPECTOR_MAX_WIDTH, int(cfg.inspector_width)),
        )
        _THEME.update(cfg.to_theme_dict())
        _TREE_PALETTES.update(cfg.to_tree_palettes())

    def apply_design_live(self, cfg: DesignConfig, *, rebuild: bool = True) -> None:
        """Apply updated colors, typography, or layout proportions instantaneously."""
        old_theme = dict(_THEME)
        self.design = cfg
        self._sync_design_tokens()
        if not rebuild:
            self._apply_theme_in_place(old_theme, self._current_theme)
            self._last_inspector_w = 0
            self._update_responsive_widths()
            if not self._sidebar_collapsed:
                self._sidebar_width = self.SIDEBAR_EXPANDED
                self.sidebar.configure(width=self._sidebar_width)
        else:
            self._rebuild_main_ui()
        if self._design_studio is not None and self._design_studio.winfo_exists():
            self._design_studio.refresh_theme(old_theme)
        if self._settings_dialog is not None and self._settings_dialog.winfo_exists():
            self._settings_dialog.refresh_theme(old_theme)

    def _apply_theme_in_place(self, old_theme: dict[str, Any], mode: str) -> None:
        """Update all main-window CTk widgets, nav rows, table, and dashboard without destroying widgets."""
        if old_theme != _THEME:
            _recolor_ctk_widget_tree(self, old_theme)
        self.configure(fg_color=_THEME["bg"])
        if hasattr(self, "_splitter_line") and self._splitter_line.winfo_exists():
            self._splitter_line.configure(fg_color=_THEME["border"])
        for row in self._nav_buttons.values():
            row.refresh_theme()
        for extra_btn_name in ("import_wa_btn", "feedback_nav_btn", "settings_btn"):
            btn = getattr(self, extra_btn_name, None)
            if btn is not None and btn.winfo_exists():
                btn.refresh_theme()
        self._apply_treeview_style(mode)
        self._dashboard_dirty = True
        if hasattr(self, "dash_canvas") and self.dash_canvas.winfo_exists():
            self.dash_canvas.set_theme(font_family=self._font_family, theme_mode=mode, palette=_THEME)
        if getattr(self, "_source_filter", "") == "Dashboard":
            self._render_dashboard(force=True)

    def _rebuild_main_ui(self) -> None:
        """Rebuild the 3 main panels cleanly in ~40ms while preserving live state & open Design Studio."""
        self._flush_note_autosave()
        self._selected_item = None

        saved_query = self.search_var.get()
        saved_ext = self.ext_var.get()
        saved_cat = self.cat_var.get()
        saved_sort = self.sort_var.get()
        saved_source = self._source_filter
        sel = self.tree.selection()
        saved_iid = sel[0] if sel else ""

        for aid in (
            self._search_after_id,
            self._sidebar_anim_id,
            self._desc_save_after_id,
            self._note_save_after_id,
            self._topic_reflow_id,
        ):
            if aid is not None:
                try:
                    self.after_cancel(aid)
                except Exception:
                    pass
        self._search_after_id = None
        self._sidebar_anim_id = None
        self._desc_save_after_id = None
        self._note_save_after_id = None
        self._topic_reflow_id = None

        for tt in self._tooltips:
            tt._hide()
        self._tooltips.clear()
        self._nav_buttons.clear()
        self._nav_count_labels.clear()
        self._nav_meta.clear()
        self._topic_pool.clear()
        self._sidebar_width = self.SIDEBAR_COLLAPSED if self._sidebar_collapsed else self.SIDEBAR_EXPANDED
        self._last_inspector_w = 0
        self._last_query_key = None
        self._dashboard_dirty = True
        self._dash_last_key = None
        if self._dash_filter_after_id is not None:
            try:
                self.after_cancel(self._dash_filter_after_id)
            except Exception:
                pass
            self._dash_filter_after_id = None

        for widget in (self.sidebar, self.main_area, self.panel_splitter, self.inspector_shell, self.status_label):
            try:
                widget.destroy()
            except Exception:
                pass

        self._build_layout()
        self._apply_sidebar_visual_state()
        self._apply_treeview_style(self._current_theme)
        self._source_filter = saved_source
        self._highlight_nav(saved_source)
        self._refresh_categories()
        self.search_var.set(saved_query)
        if saved_query.strip():
            self.clear_btn.pack(side="left", padx=(0, 4), before=self.count_pill)
        if saved_ext in self.ext_menu.cget("values"):
            self.ext_var.set(saved_ext)
        if saved_cat in self.cat_menu.cget("values"):
            self.cat_var.set(saved_cat)
        if saved_sort in self.sort_menu.cget("values"):
            self.sort_var.set(saved_sort)
        self._sync_center_view()
        self._run_search(force=True)
        if saved_iid and self.tree.exists(saved_iid):
            self.tree.selection_set(saved_iid)
            self.tree.focus(saved_iid)
            self.tree.see(saved_iid)
            item = self._results_by_iid.get(saved_iid)
            if item is not None:
                self._display_item(item)
        self._update_responsive_widths()

    # ── Three-Column Layout Construction ────────────────────────────────────────
    def _build_layout(self) -> None:
        ff = self._font_family
        cfg = self.design
        r = max(2, min(18, cfg.corner_radius))
        t_title = cfg.title_size
        t_body = cfg.body_size
        t_ui = cfg.ui_size
        t_cap = cfg.caption_size
        self.configure(fg_color=_THEME["bg"])
        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_columnconfigure(2, weight=0)
        self.grid_columnconfigure(3, weight=0)
        self.grid_rowconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=0)

        # ══ 1. LEFT MENU (Push-to-resize collapsible sidebar) ═══════════════════
        self.sidebar = ctk.CTkFrame(
            self,
            width=self._sidebar_width,
            corner_radius=0,
            fg_color=_THEME["panel"],
            border_width=1,
            border_color=_THEME["border"],
        )
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)
        self.sidebar.pack_propagate(False)

        self.brand_row = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        self.brand_row.pack(fill="x", padx=12, pady=(12, 8))

        self.menu_toggle_btn = ctk.CTkButton(
            self.brand_row,
            text="☰",
            width=38,
            height=34,
            corner_radius=r,
            font=ctk.CTkFont(family=ff, size=t_body, weight="bold"),
            fg_color="transparent",
            hover_color=_THEME["surface"],
            text_color=_THEME["text"],
            command=self.toggle_sidebar,
        )
        self.menu_toggle_btn.pack(side="left")
        self._tooltips.append(_Tooltip(self.menu_toggle_btn, "Toggle sidebar (Ctrl+B)", self))

        self.brand_label = ctk.CTkLabel(
            self.brand_row,
            text="RecallDesk",
            font=ctk.CTkFont(family=ff, size=t_title, weight="bold"),
            text_color=_THEME["text"],
            anchor="w",
        )
        self.brand_label.pack(side="left", padx=(8, 0), fill="x", expand=True)

        self.add_cta_wrap = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        self.add_cta_wrap.pack(fill="x", padx=12, pady=(0, 8))
        self.add_cta_btn = ctk.CTkButton(
            self.add_cta_wrap,
            text="+ Add link or file",
            height=36,
            corner_radius=r,
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=t_ui, weight="bold"),
            command=self._open_save_link_dialog,
        )
        self.add_cta_btn.pack(fill="x")
        self._tooltips.append(_Tooltip(self.add_cta_btn, "Add link or file (Ctrl+L)", self))

        # Pack footer actions BEFORE scrollable nav so Settings & Feedback stay pinned and never clip
        bottom_nav = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        bottom_nav.pack(side="bottom", fill="x", padx=10, pady=(4, 10))
        ctk.CTkFrame(bottom_nav, height=1, fg_color=_THEME["border"]).pack(fill="x", padx=4, pady=(0, 6))

        self.import_wa_btn = _NavRow(
            bottom_nav,
            glyph="↓",
            label="Import WhatsApp chat",
            font_family=ff,
            font_size=t_ui,
            caption_size=t_cap,
            corner_radius=r,
            command=self._import_whatsapp_dialog,
            app=self,
        )
        self.import_wa_btn.pack(fill="x", pady=(0, 2))

        self.feedback_nav_btn = _NavRow(
            bottom_nav,
            glyph="✎",
            label="Send feedback",
            font_family=ff,
            font_size=t_ui,
            caption_size=t_cap,
            corner_radius=r,
            command=self._open_feedback_dialog,
            app=self,
        )
        self.feedback_nav_btn.pack(fill="x", pady=(0, 2))

        self.settings_btn = _NavRow(
            bottom_nav,
            glyph="⚙",
            label="Settings and theme",
            font_family=ff,
            font_size=t_ui,
            caption_size=t_cap,
            corner_radius=r,
            command=self._open_settings_dialog,
            app=self,
        )
        self.settings_btn.pack(fill="x")

        self.nav_scroll = ctk.CTkScrollableFrame(
            self.sidebar,
            fg_color="transparent",
            corner_radius=0,
            scrollbar_button_color=_THEME["border"],
            scrollbar_button_hover_color=_THEME["muted"],
        )
        self.nav_scroll.pack(fill="both", expand=True, padx=4, pady=(0, 2))

        for glyph, label, source_key in self._PRIMARY_NAV:
            self._build_nav_row(glyph, label, source_key)

        self.sources_divider = ctk.CTkFrame(self.nav_scroll, height=1, fg_color=_THEME["border"])
        self.sources_divider.pack(fill="x", padx=10, pady=(8, 6))

        self.sources_hdr = ctk.CTkLabel(
            self.nav_scroll,
            text="Sources",
            font=ctk.CTkFont(family=ff, size=t_cap, weight="bold"),
            text_color=_THEME["muted"],
            anchor="w",
        )
        self.sources_hdr.pack(fill="x", padx=12, pady=(0, 4))

        for glyph, label, source_key in self._SOURCE_NAV:
            self._build_nav_row(glyph, label, source_key)

        # Sync persistent theme_var (kept across _rebuild_main_ui so dialogs stay bound)
        self.theme_var.set(self._current_theme)

        # ══ 2. MIDDLE CORE PANEL (Search + Resizable Virtualized Table) ════════
        self.main_area = ctk.CTkFrame(self, fg_color="transparent")
        self.main_area.grid(row=0, column=1, sticky="nsew", padx=(16, 10), pady=(16, 8))
        self.main_area.grid_rowconfigure(1, weight=1)
        self.main_area.grid_columnconfigure(0, weight=1)

        search_bar = ctk.CTkFrame(
            self.main_area,
            corner_radius=r,
            fg_color=_THEME["panel"],
            border_width=1,
            border_color=_THEME["border"],
        )
        search_bar.grid(row=0, column=0, sticky="ew", pady=(0, 12))

        self.search_label = ctk.CTkLabel(
            search_bar,
            text="Search",
            font=ctk.CTkFont(family=ff, size=t_ui, weight="bold"),
            text_color=_THEME["accent_text"],
        )
        self.search_label.pack(side="left", padx=(14, 8), pady=8)

        self.search_var = ctk.StringVar()
        self.search_entry = ctk.CTkEntry(
            search_bar,
            textvariable=self.search_var,
            placeholder_text="Search titles, notes and transcripts (Ctrl+K)…",
            placeholder_text_color=_THEME["muted"],
            text_color=_THEME["text"],
            height=36,
            border_width=0,
            fg_color="transparent",
            font=ctk.CTkFont(family=ff, size=t_body),
        )
        self.search_entry.pack(side="left", fill="x", expand=True, padx=(0, 4), pady=6)
        self.search_entry.bind("<KeyRelease>", self._on_search_typed)
        self.search_entry.bind("<Return>", lambda _e: self._run_search(force=True))

        self.clear_btn = ctk.CTkButton(
            search_bar,
            text="✕",
            width=28,
            height=28,
            corner_radius=max(4, r - 2),
            font=ctk.CTkFont(family=ff, size=t_cap),
            fg_color="transparent",
            hover_color=_THEME["selected"],
            text_color=_THEME["muted"],
            command=self._clear_search,
        )

        self.count_pill = ctk.CTkLabel(
            search_bar,
            text="Ctrl K",
            font=ctk.CTkFont(family=ff, size=t_cap),
            text_color=_THEME["muted"],
            padx=8,
        )
        self.count_pill.pack(side="left", padx=4)

        ctk.CTkButton(
            search_bar,
            text="Search",
            width=80,
            height=34,
            corner_radius=r,
            font=ctk.CTkFont(family=ff, size=t_ui, weight="bold"),
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            command=lambda: self._run_search(force=True),
        ).pack(side="left", padx=(2, 4), pady=6)

        self.mobile_share_btn = ctk.CTkButton(
            search_bar,
            text="Phone",
            width=72,
            height=34,
            corner_radius=r,
            font=ctk.CTkFont(family=ff, size=t_ui),
            fg_color=_THEME["surface"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["accent_text"],
            command=self._open_share_dialog,
        )
        self.mobile_share_btn.pack(side="right", padx=(2, 10), pady=6)

        ctk.CTkButton(
            search_bar,
            text="Sync",
            width=68,
            height=34,
            corner_radius=r,
            font=ctk.CTkFont(family=ff, size=t_ui),
            fg_color=_THEME["surface"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            command=self._trigger_sync_async,
        ).pack(side="right", padx=(2, 4), pady=6)

        # Retained Core Table Card
        self.grid_container = ctk.CTkFrame(
            self.main_area,
            corner_radius=r,
            fg_color=_THEME["bg"],
            border_width=1,
            border_color=_THEME["border"],
        )
        grid_container = self.grid_container
        grid_container.grid(row=1, column=0, sticky="nsew")
        grid_container.grid_rowconfigure(1, weight=1)
        grid_container.grid_columnconfigure(0, weight=1)

        # Dashboard View (Full-width Fortune 500 Single-Canvas Bento Dashboard)
        self.dashboard_frame = ctk.CTkFrame(
            self.main_area,
            corner_radius=0,
            fg_color="transparent",
            border_width=0,
        )
        self.dashboard_frame.grid_rowconfigure(1, weight=1)
        self.dashboard_frame.grid_columnconfigure(0, weight=1)

        dash_hdr = ctk.CTkFrame(self.dashboard_frame, fg_color="transparent")
        dash_hdr.grid(row=0, column=0, sticky="ew", padx=12, pady=(6, 14))
        dash_title_col = ctk.CTkFrame(dash_hdr, fg_color="transparent")
        dash_title_col.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            dash_title_col,
            text="KNOWLEDGE OVERVIEW",
            font=ctk.CTkFont(family=ff, size=max(10, t_cap - 2), weight="bold"),
            text_color=_THEME["accent_text"],
            anchor="w",
        ).pack(anchor="w")
        ctk.CTkLabel(
            dash_title_col,
            text="Library Portfolio",
            font=ctk.CTkFont(family=ff, size=max(20, t_title + 2), weight="bold"),
            text_color=_THEME["text"],
            anchor="w",
        ).pack(anchor="w", pady=(2, 0))
        self.dash_subtitle_lbl = ctk.CTkLabel(
            dash_title_col,
            text="Every PDF, document, link, Reel, Short & note organized cleanly by category",
            font=ctk.CTkFont(family=ff, size=max(13, t_cap)),
            text_color=_THEME["muted"],
            anchor="w",
        )
        self.dash_subtitle_lbl.pack(anchor="w", pady=(4, 0))

        dash_ctrl = ctk.CTkFrame(dash_hdr, fg_color="transparent")
        dash_ctrl.pack(side="right", anchor="s", pady=(4, 0))
        self.dash_type_var = ctk.StringVar(value="All")
        self.dash_type_seg = ctk.CTkSegmentedButton(
            dash_ctrl,
            values=["All", "PDFs & Docs", "Links & Media"],
            variable=self.dash_type_var,
            height=32,
            corner_radius=8,
            font=ctk.CTkFont(family=ff, size=t_cap, weight="bold"),
            fg_color=_THEME["panel"],
            selected_color=_THEME["selected"],
            selected_hover_color=_THEME["selected"],
            unselected_color=_THEME["panel"],
            unselected_hover_color=_THEME["surface"],
            text_color=_THEME["text"],
            command=lambda _v: self._render_dashboard(force=True),
        )
        self.dash_type_seg.pack(side="left", padx=(0, 8))

        self.dash_filter_var = ctk.StringVar()
        self.dash_filter_entry = ctk.CTkEntry(
            dash_ctrl,
            textvariable=self.dash_filter_var,
            width=195,
            height=32,
            corner_radius=8,
            fg_color=_THEME["surface"],
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            placeholder_text="Filter categories…",
            placeholder_text_color=_THEME["muted"],
            font=ctk.CTkFont(family=ff, size=t_cap),
        )
        self.dash_filter_entry.pack(side="left", padx=(0, 8))
        self.dash_filter_entry.bind("<KeyRelease>", self._on_dash_filter_typed)

        self.dash_reclassify_btn = ctk.CTkButton(
            dash_ctrl,
            text="↻ Re-categorize",
            width=126,
            height=30,
            corner_radius=8,
            fg_color=_THEME["panel"],
            hover_color=_THEME["surface"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=t_cap, weight="bold"),
            command=self._auto_categorize_all,
        )
        self.dash_reclassify_btn.pack(side="left")

        self.dash_canvas = ExecutiveDashboardCanvas(
            self.dashboard_frame,
            font_family=ff,
            theme_mode=self._current_theme,
            palette=_THEME,
            on_select_category=self._drill_down_category,
            on_select_nav=self._select_source,
            on_select_format=self._on_dashboard_format_selected,
        )
        self.dash_canvas.grid(row=1, column=0, sticky="nsew")

        self.dashboard_frame.grid_remove()

        hdr_bar = ctk.CTkFrame(grid_container, fg_color="transparent")
        hdr_bar.grid(row=0, column=0, columnspan=2, sticky="ew", padx=14, pady=(10, 8))

        self.back_dash_btn = ctk.CTkButton(
            hdr_bar,
            text="← Dashboard",
            width=96,
            height=26,
            corner_radius=6,
            fg_color=_THEME["surface"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["accent_text"],
            font=ctk.CTkFont(family=ff, size=t_cap, weight="bold"),
            command=lambda: self._select_source("Dashboard"),
        )
        self.back_dash_btn.pack(side="left", padx=(0, 10))

        self.results_header = ctk.CTkLabel(
            hdr_bar,
            text="ALL SOURCES (0)",
            font=ctk.CTkFont(family=ff, size=t_cap, weight="bold"),
            text_color=_THEME["muted"],
            anchor="w",
        )
        self.results_header.pack(side="left")

        self.sort_var = ctk.StringVar(value="Sort: Date")
        self.sort_menu = ctk.CTkOptionMenu(
            hdr_bar,
            variable=self.sort_var,
            values=["Sort: Date", "Sort: Title", "Sort: Type", "Sort: Category"],
            height=28,
            width=112,
            corner_radius=max(4, r - 2),
            font=ctk.CTkFont(family=ff, size=t_cap),
            fg_color=_THEME["surface"],
            button_color=_THEME["border"],
            button_hover_color=_THEME["selected"],
            dropdown_fg_color=_THEME["surface"],
            dropdown_hover_color=_THEME["selected"],
            dropdown_text_color=_THEME["text"],
            text_color=_THEME["text"],
            command=self._on_sort_menu_changed,
        )
        self.sort_menu.pack(side="right", padx=(6, 0))

        self.cat_var = ctk.StringVar(value="Category: All")
        self.cat_menu = ctk.CTkOptionMenu(
            hdr_bar,
            variable=self.cat_var,
            values=["Category: All"],
            height=28,
            width=142,
            corner_radius=max(4, r - 2),
            font=ctk.CTkFont(family=ff, size=t_cap),
            fg_color=_THEME["surface"],
            button_color=_THEME["border"],
            button_hover_color=_THEME["selected"],
            dropdown_fg_color=_THEME["surface"],
            dropdown_hover_color=_THEME["selected"],
            dropdown_text_color=_THEME["text"],
            text_color=_THEME["text"],
            command=lambda _v: self._run_search(),
        )
        self.cat_menu.pack(side="right", padx=(6, 0))

        self.ext_var = ctk.StringVar(value="Type: All")
        self.ext_menu = ctk.CTkOptionMenu(
            hdr_bar,
            variable=self.ext_var,
            values=["Type: All", "Type: PDF", "Type: Excel", "Type: Word / ePub / PPT", "Type: Text / Code"],
            height=28,
            width=124,
            corner_radius=max(4, r - 2),
            font=ctk.CTkFont(family=ff, size=t_cap),
            fg_color=_THEME["surface"],
            button_color=_THEME["border"],
            button_hover_color=_THEME["selected"],
            dropdown_fg_color=_THEME["surface"],
            dropdown_hover_color=_THEME["selected"],
            dropdown_text_color=_THEME["text"],
            text_color=_THEME["text"],
            command=lambda _v: self._run_search(),
        )
        self.ext_menu.pack(side="right")

        columns = ("type", "title", "category", "date", "summary")
        self.tree = RecallTable(
            grid_container,
            columns=columns,
            font_family=ff,
            row_size=cfg.table_row_size,
            head_size=cfg.table_head_size,
            row_height=cfg.table_row_height,
            theme_mode=self._current_theme,
            palette=_TREE_PALETTES.get(self._current_theme, _TREE_PALETTES["Dark"]),
        )
        self._col_labels = {
            "type": "TYPE",
            "title": "TITLE / DOCUMENT",
            "category": "CATEGORY",
            "date": "DATE",
            "summary": "SUMMARY",
        }
        col_specs = [
            ("type", 76, "center", False),
            ("title", 250, "w", True),
            ("category", 168, "w", False),
            ("date", 112, "w", False),
            ("summary", 280, "w", True),
        ]
        for col_id, width, anchor, stretch in col_specs:
            self.tree.heading(
                col_id,
                text=self._col_labels[col_id],
                anchor="w" if anchor != "center" else "center",
                command=lambda c=col_id: self._sort_by_column(c),
            )
            self.tree.column(col_id, width=width, minwidth=60, anchor=anchor, stretch=stretch)

        self.tree.grid(row=1, column=0, sticky="nsew", padx=(4, 0), pady=(0, 6))
        y_scroll = ctk.CTkScrollbar(grid_container, command=self.tree.yview)
        y_scroll.grid(row=1, column=1, sticky="ns", padx=(4, 6), pady=(0, 6))
        self.tree.configure(yscrollcommand=y_scroll.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree.bind("<Double-1>", lambda _e: self._open_selected())

        # ══ DRAGGABLE SPLITTER (Center Panel <-> Right Inspector) ═══════════════
        self.panel_splitter = ctk.CTkFrame(
            self,
            width=6,
            corner_radius=0,
            fg_color="transparent",
            cursor="sb_h_double_arrow",
        )
        self.panel_splitter.grid(row=0, column=2, sticky="ns")
        self.panel_splitter.grid_propagate(False)
        self._splitter_line = ctk.CTkFrame(
            self.panel_splitter,
            width=1,
            corner_radius=0,
            fg_color=_THEME["border"],
            cursor="sb_h_double_arrow",
        )
        self._splitter_line.place(relx=0.5, rely=0, relheight=1.0, anchor="n")
        for sp_w in (self.panel_splitter, self._splitter_line):
            sp_w.bind("<Enter>", lambda _e: self._splitter_line.configure(width=2, fg_color=_THEME["primary"]))
            sp_w.bind("<Leave>", self._on_splitter_leave)
            sp_w.bind("<ButtonPress-1>", self._on_splitter_press)
            sp_w.bind("<B1-Motion>", self._on_splitter_drag)
            sp_w.bind("<ButtonRelease-1>", self._on_splitter_release)
            sp_w.bind("<Double-1>", self._reset_inspector_width)

        # ══ 3. RIGHT DETAIL PANEL (Slimmer 300px, aligned topics, 12.5px transcript) ══
        self.inspector_shell = ctk.CTkFrame(
            self,
            width=self._inspector_user_width,
            corner_radius=0,
            fg_color=_THEME["panel"],
            border_width=1,
            border_color=_THEME["border"],
        )
        self.inspector_shell.grid(row=0, column=3, sticky="nsew")
        self.inspector_shell.grid_propagate(False)
        self.inspector_shell.grid_rowconfigure(0, weight=1)
        self.inspector_shell.grid_columnconfigure(0, weight=1)

        self.inspector = ctk.CTkScrollableFrame(
            self.inspector_shell,
            fg_color="transparent",
            corner_radius=0,
        )
        self.inspector.grid(row=0, column=0, sticky="nsew", padx=0, pady=4)
        self.inspector.grid_columnconfigure(0, weight=1)

        t_sub = cfg.subhead_size
        t_trans = cfg.transcript_size

        # Title + Source/Date metadata
        self.detail_title = ctk.CTkLabel(
            self.inspector,
            text="Select an item",
            font=ctk.CTkFont(family=ff, size=t_sub, weight="bold"),
            text_color=_THEME["text"],
            anchor="w",
            wraplength=256,
            justify="left",
        )
        self.detail_title.pack(fill="x", padx=16, pady=(12, 4))

        self.detail_meta = ctk.CTkLabel(
            self.inspector,
            text="",
            font=ctk.CTkFont(family=ff, size=t_cap),
            text_color=_THEME["muted"],
            anchor="w",
            wraplength=256,
            justify="left",
        )
        self.detail_meta.pack(fill="x", padx=16, pady=(0, 10))

        # Action row: [Open post / Open file] [Copy link / path] [⋯]
        actions = ctk.CTkFrame(self.inspector, fg_color="transparent")
        actions.pack(fill="x", padx=16, pady=(0, 12))

        self.more_btn = ctk.CTkButton(
            actions,
            text="⋯",
            width=38,
            height=36,
            corner_radius=r,
            fg_color=_THEME["surface"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=t_body, weight="bold"),
            state="disabled",
            command=self._show_more_menu,
        )
        self.more_btn.pack(side="right")

        self.open_btn = ctk.CTkButton(
            actions,
            text="Open post",
            width=84,
            height=36,
            corner_radius=r,
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=t_ui, weight="bold"),
            state="disabled",
            command=self._open_selected,
        )
        self.open_btn.pack(side="left", expand=True, fill="x", padx=(0, 6))

        self.copy_btn = ctk.CTkButton(
            actions,
            text="Copy link",
            width=74,
            height=36,
            corner_radius=r,
            fg_color=_THEME["surface"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=t_ui, weight="bold"),
            state="disabled",
            command=self._copy_selected_path,
        )
        self.copy_btn.pack(side="left", expand=True, fill="x", padx=(0, 6))

        self.preview_btn = ctk.CTkButton(
            actions,
            text="Preview",
            width=68,
            height=36,
            corner_radius=r,
            fg_color=_THEME["surface"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=t_ui, weight="bold"),
            state="disabled",
            command=self._open_media_preview_modal,
        )
        self.preview_btn.pack(side="left", padx=(0, 6))

        # ── Card 1: Transcript (clean tinted badge + range + editable preview_text) ──
        self.desc_section = ctk.CTkFrame(
            self.inspector,
            corner_radius=r,
            fg_color=_THEME["surface"],
            border_width=1,
            border_color=_THEME["border"],
        )
        self.desc_section.pack(fill="x", padx=16, pady=(0, 10))

        preview_hdr = ctk.CTkFrame(self.desc_section, fg_color="transparent")
        preview_hdr.pack(fill="x", padx=12, pady=(10, 4))

        ctk.CTkLabel(
            preview_hdr,
            text="💬",
            width=28,
            height=28,
            corner_radius=8,
            fg_color=("#D1FAE5", "#064E3B"),
            text_color=("#059669", "#34D399"),
            font=ctk.CTkFont(family=ff, size=13, weight="bold"),
        ).pack(side="left", padx=(0, 8))

        self.preview_toggle_btn = ctk.CTkButton(
            preview_hdr,
            text="▾  Transcript",
            height=26,
            anchor="w",
            corner_radius=max(4, r - 2),
            font=ctk.CTkFont(family=ff, size=t_ui, weight="bold"),
            fg_color="transparent",
            hover_color=_THEME["panel"],
            text_color=_THEME["text"],
            command=self._toggle_preview,
        )
        self.preview_toggle_btn.pack(side="left")

        self.save_desc_btn = ctk.CTkButton(
            preview_hdr,
            text="Save",
            width=52,
            height=24,
            corner_radius=6,
            font=ctk.CTkFont(family=ff, size=11, weight="bold"),
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            state="disabled",
            command=self._save_description_transcript,
        )
        self.save_desc_btn.pack(side="right", padx=(6, 0))

        self.transcript_range_lbl = ctk.CTkLabel(
            preview_hdr,
            text="",
            font=ctk.CTkFont(family=ff, size=11),
            text_color=_THEME["muted"],
        )
        self.transcript_range_lbl.pack(side="right")

        self.preview_wrap = ctk.CTkFrame(self.desc_section, fg_color="transparent")
        self.preview_wrap.pack(fill="x", padx=8, pady=(0, 8))
        self.preview_wrap.grid_columnconfigure(0, weight=1)

        self.match_banner = ctk.CTkLabel(
            self.preview_wrap,
            text="",
            anchor="w",
            justify="left",
            wraplength=236,
            corner_radius=6,
            padx=10,
            pady=5,
            font=ctk.CTkFont(family=ff, size=t_cap),
            fg_color=_THEME["selected"],
            text_color=_THEME["accent_text"],
        )
        self.match_banner.grid(row=0, column=0, sticky="ew", padx=4, pady=(4, 0))
        self.match_banner.grid_remove()

        self.preview_text = ctk.CTkTextbox(
            self.preview_wrap,
            height=110,
            wrap="word",
            corner_radius=6,
            border_width=0,
            font=ctk.CTkFont(family=ff, size=t_trans),
            fg_color="transparent",
            text_color=_THEME["text"],
        )
        _apply_transcript_spacing(self.preview_text)
        self.preview_text.grid(row=1, column=0, sticky="ew", padx=4, pady=(2, 2))
        self.preview_text.configure(state="disabled")
        self.preview_text.bind("<Control-s>", lambda _e: self._save_description_transcript())

        # ── Card 2: Metadata (bullets left + rounded thumbnail right) ───────────
        self.metadata_card = ctk.CTkFrame(
            self.inspector,
            corner_radius=r,
            fg_color=_THEME["surface"],
            border_width=1,
            border_color=_THEME["border"],
        )
        self.metadata_card.pack(fill="x", padx=16, pady=(0, 10))

        meta_body = ctk.CTkFrame(self.metadata_card, fg_color="transparent")
        meta_body.pack(fill="x", padx=12, pady=10)

        self.thumb_card = ctk.CTkFrame(
            meta_body,
            width=92,
            height=108,
            corner_radius=max(6, r),
            fg_color="#A2226A",
            cursor="hand2",
        )
        if cfg.show_thumbnail:
            self.thumb_card.pack(side="right", padx=(10, 0), pady=2)
        self.thumb_card.pack_propagate(False)
        self.thumb_label = ctk.CTkLabel(
            self.thumb_card,
            text="Select",
            wraplength=84,
            justify="center",
            font=ctk.CTkFont(family=ff, size=11, weight="bold"),
            text_color="#FFFFFF",
            cursor="hand2",
        )
        self.thumb_label.place(relx=0.5, rely=0.5, anchor="center")
        self.thumb_card.bind("<Button-1>", lambda _e: self._open_media_preview_modal())
        self.thumb_label.bind("<Button-1>", lambda _e: self._open_media_preview_modal())
        self._preview_req_id = getattr(self, "_preview_req_id", 0)
        self._thumb_ctk_img = None

        meta_left = ctk.CTkFrame(meta_body, fg_color="transparent")
        meta_left.pack(side="left", fill="both", expand=True)

        meta_hdr = ctk.CTkFrame(meta_left, fg_color="transparent")
        meta_hdr.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(
            meta_hdr,
            text="i",
            width=28,
            height=28,
            corner_radius=14,
            fg_color=("#E0E7FF", "#312E81"),
            text_color=("#4F46E5", "#A5B4FC"),
            font=ctk.CTkFont(family=ff, size=13, weight="bold"),
        ).pack(side="left", padx=(0, 8))
        ctk.CTkLabel(
            meta_hdr,
            text="Metadata",
            font=ctk.CTkFont(family=ff, size=t_ui, weight="bold"),
            text_color=_THEME["text"],
        ).pack(side="left")

        self.meta_bullets_lbl = ctk.CTkLabel(
            meta_left,
            text="• Select an item to view details",
            anchor="w",
            justify="left",
            wraplength=150,
            font=ctk.CTkFont(family=ff, size=t_cap),
            text_color=_THEME["text"],
        )
        self.meta_bullets_lbl.pack(fill="x", anchor="w")

        # ── Card 3: Summary (document badge + concise paragraph + Edit button) ──
        self.summary_card = ctk.CTkFrame(
            self.inspector,
            corner_radius=r,
            fg_color=_THEME["surface"],
            border_width=1,
            border_color=_THEME["border"],
        )
        self.summary_card.pack(fill="x", padx=16, pady=(0, 10))

        sum_hdr = ctk.CTkFrame(self.summary_card, fg_color="transparent")
        sum_hdr.pack(fill="x", padx=12, pady=(10, 4))
        ctk.CTkLabel(
            sum_hdr,
            text="📄",
            width=28,
            height=28,
            corner_radius=8,
            fg_color=("#D1FAE5", "#064E3B"),
            text_color=("#059669", "#34D399"),
            font=ctk.CTkFont(family=ff, size=13, weight="bold"),
        ).pack(side="left", padx=(0, 8))
        ctk.CTkLabel(
            sum_hdr,
            text="Summary",
            font=ctk.CTkFont(family=ff, size=t_ui, weight="bold"),
            text_color=_THEME["text"],
        ).pack(side="left")
        self.edit_summary_btn = ctk.CTkButton(
            sum_hdr,
            text="Edit",
            width=48,
            height=24,
            corner_radius=6,
            fg_color="transparent",
            hover_color=_THEME["panel"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=11, weight="bold"),
            state="disabled",
            command=self._open_edit_summary_dialog,
        )
        self.edit_summary_btn.pack(side="right")

        self.summary_card_lbl = ctk.CTkLabel(
            self.summary_card,
            text="Select any item to view its structured summary.",
            anchor="w",
            justify="left",
            wraplength=236,
            font=ctk.CTkFont(family=ff, size=t_cap),
            text_color=_THEME["text"],
        )
        self.summary_card_lbl.pack(fill="x", padx=12, pady=(0, 10))

        # ── Card 4: Insights (lightbulb badge + checkmark list) ────────────────
        self.insights_card = ctk.CTkFrame(
            self.inspector,
            corner_radius=r,
            fg_color=_THEME["surface"],
            border_width=1,
            border_color=_THEME["border"],
        )
        self.insights_card.pack(fill="x", padx=16, pady=(0, 12))

        ins_hdr = ctk.CTkFrame(self.insights_card, fg_color="transparent")
        ins_hdr.pack(fill="x", padx=12, pady=(10, 4))
        ctk.CTkLabel(
            ins_hdr,
            text="💡",
            width=28,
            height=28,
            corner_radius=8,
            fg_color=("#FFEDD5", "#431407"),
            text_color=("#EA580C", "#FB923C"),
            font=ctk.CTkFont(family=ff, size=13, weight="bold"),
        ).pack(side="left", padx=(0, 8))
        ctk.CTkLabel(
            ins_hdr,
            text="Insights",
            font=ctk.CTkFont(family=ff, size=t_ui, weight="bold"),
            text_color=_THEME["text"],
        ).pack(side="left")

        self.insights_lbl = ctk.CTkLabel(
            self.insights_card,
            text="✓ Structured takeaways appear here",
            anchor="w",
            justify="left",
            wraplength=236,
            font=ctk.CTkFont(family=ff, size=t_cap),
            text_color=("#047857", "#6EE7B7"),
        )
        self.insights_lbl.pack(fill="x", padx=12, pady=(0, 10))

        # Your note (auto-saving)
        ctk.CTkLabel(
            self.inspector,
            text="Your note",
            font=ctk.CTkFont(family=ff, size=t_ui, weight="bold"),
            text_color=_THEME["text"],
            anchor="w",
        ).pack(fill="x", padx=16, pady=(0, 6))

        self.note_box = ctk.CTkTextbox(
            self.inspector,
            height=68,
            wrap="word",
            corner_radius=r,
            fg_color=_THEME["surface"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=t_ui),
        )
        _apply_body_spacing(self.note_box)
        self.note_box.pack(fill="x", padx=16, pady=(0, 4))
        self.note_box.configure(state="disabled")
        self.note_box.bind("<KeyRelease>", self._on_note_typed)
        self.note_box.bind("<FocusOut>", lambda _e: self._flush_note_autosave())

        self.auto_saved_lbl = ctk.CTkLabel(
            self.inspector,
            text="Saved automatically",
            font=ctk.CTkFont(family=ff, size=t_cap),
            text_color=_THEME["muted"],
            anchor="w",
        )
        self.auto_saved_lbl.pack(fill="x", padx=16, pady=(0, 12))

        # Topics (flex-wrap pills with 6px gap + '+ Add topic')
        ctk.CTkLabel(
            self.inspector,
            text="Topics",
            font=ctk.CTkFont(family=ff, size=t_ui, weight="bold"),
            text_color=_THEME["text"],
            anchor="w",
        ).pack(fill="x", padx=16, pady=(0, 6))

        self.kw_chips_frame = ctk.CTkFrame(self.inspector, fg_color="transparent", height=30)
        self.kw_chips_frame.pack(fill="x", padx=16, pady=(0, 6))
        self.kw_chips_frame.pack_propagate(False)
        self._last_topics_width = 0
        self.kw_chips_frame.bind("<Configure>", self._on_topics_frame_configure)

        for _idx in range(8):
            btn = ctk.CTkButton(
                self.kw_chips_frame,
                text="",
                height=26,
                width=44,
                corner_radius=6,
                font=ctk.CTkFont(family=ff, size=12, weight="bold"),
                fg_color=_THEME["selected"],
                hover_color=_THEME["selected"],
                text_color=_THEME["accent_text"],
            )
            self._topic_pool.append(btn)

        self.add_topic_btn = ctk.CTkButton(
            self.kw_chips_frame,
            text="+ Add topic",
            height=26,
            width=92,
            corner_radius=6,
            font=ctk.CTkFont(family=ff, size=12),
            fg_color="transparent",
            hover_color=_THEME["surface"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            state="disabled",
            command=self._toggle_add_topic_input,
        )

        self.add_topic_entry = ctk.CTkEntry(
            self.inspector,
            height=32,
            corner_radius=6,
            fg_color=_THEME["surface"],
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            font=ctk.CTkFont(family=ff, size=12),
            placeholder_text="Type a topic and press Enter…",
        )
        self.add_topic_entry.bind("<Return>", self._commit_new_topic)
        self.add_topic_entry.bind("<Escape>", lambda _e: self.add_topic_entry.pack_forget())

        # Bottom Status Bar spanning all columns
        self.status_label = ctk.CTkLabel(
            self,
            text="Initializing…",
            anchor="w",
            font=ctk.CTkFont(family=ff, size=t_cap),
            text_color=_THEME["muted"],
        )
        self.status_label.grid(row=1, column=0, columnspan=4, sticky="ew", padx=16, pady=(2, 8))

    def _build_nav_row(self, glyph: str, label: str, source_key: str) -> None:
        ff = self._font_family
        cfg = self.design
        has_count = source_key in {"Documents", "Reels & Links"}
        row = _NavRow(
            self.nav_scroll,
            glyph=glyph,
            label=label,
            font_family=ff,
            font_size=cfg.ui_size,
            caption_size=cfg.caption_size,
            corner_radius=max(2, min(18, cfg.corner_radius)),
            command=lambda k=source_key: self._select_source(k),
            has_count=has_count,
            app=self,
        )
        row.pack(fill="x", padx=6, pady=2)
        self._nav_buttons[source_key] = row
        self._nav_meta[source_key] = (glyph, label)
        if has_count and row.count_lbl is not None:
            self._nav_count_labels[source_key] = row.count_lbl

    # ── Push-to-Resize Collapsible Sidebar (220ms cubic-bezier) ─────────────────
    def toggle_sidebar(self) -> None:
        self._collapsed_by_resize = False
        self._sidebar_collapsed = not self._sidebar_collapsed
        self._sidebar_manual = self._sidebar_collapsed
        self.db.set_setting("sidebar_manual_state", "collapsed" if self._sidebar_collapsed else "expanded")
        self._animate_sidebar_to(self.SIDEBAR_COLLAPSED if self._sidebar_collapsed else self.SIDEBAR_EXPANDED)
        self._apply_sidebar_visual_state()

    def _animate_sidebar_to(self, target_w: int) -> None:
        if self._sidebar_anim_id is not None:
            self.after_cancel(self._sidebar_anim_id)
            self._sidebar_anim_id = None

        # Single crisp geometry snap eliminates 18x Canvas/CTk border redraw stutter on Windows
        self._sidebar_width = target_w
        self.sidebar.configure(width=target_w)
        self.after_idle(self._update_responsive_widths)

    def _apply_sidebar_visual_state(self) -> None:
        collapsed = self._sidebar_collapsed
        if collapsed:
            self.brand_label.pack_forget()
            self.menu_toggle_btn.pack_forget()
            self.menu_toggle_btn.pack(anchor="center")
            self.add_cta_btn.pack_forget()
            self.add_cta_btn.configure(text="+", width=40)
            self.add_cta_btn.pack(anchor="center")
            self.sources_hdr.pack_forget()
            self.import_wa_btn.set_collapsed(True)
            self.feedback_nav_btn.set_collapsed(True)
            self.settings_btn.set_collapsed(True)
            for row in self._nav_buttons.values():
                row.set_collapsed(True)
        else:
            self.menu_toggle_btn.pack_forget()
            self.menu_toggle_btn.pack(side="left")
            if not self.brand_label.winfo_manager():
                self.brand_label.pack(side="left", padx=(8, 0), fill="x", expand=True)
            self.add_cta_btn.pack_forget()
            self.add_cta_btn.configure(text="+ Add link or file", width=180)
            self.add_cta_btn.pack(fill="x")
            if not self.sources_hdr.winfo_manager():
                first_source_row = self._nav_buttons["YouTube"]
                self.sources_hdr.pack(fill="x", padx=12, pady=(0, 4), before=first_source_row)
            self.import_wa_btn.set_collapsed(False)
            self.feedback_nav_btn.set_collapsed(False)
            self.settings_btn.set_collapsed(False)
            for row in self._nav_buttons.values():
                row.set_collapsed(False)

    # ── Responsive Widths, Splitter & Table Styling ─────────────────────────────
    def _on_splitter_leave(self, _e=None) -> None:
        if self._splitter_drag_start_x is None:
            self._splitter_line.configure(width=1, fg_color=_THEME["border"])

    def _on_splitter_press(self, event) -> None:
        self._splitter_drag_start_x = event.x_root
        self._splitter_drag_start_w = self._inspector_user_width
        self._splitter_line.configure(width=2, fg_color=_THEME["primary"])

    def _on_splitter_drag(self, event) -> None:
        if self._splitter_drag_start_x is None:
            return
        try:
            scale = float(self.inspector_shell._get_widget_scaling()) or 1.0
        except Exception:
            scale = 1.0
        dx_logical = (event.x_root - self._splitter_drag_start_x) / scale
        new_w = int(round(self._splitter_drag_start_w - dx_logical))
        new_w = max(self.INSPECTOR_MIN_WIDTH, min(self.INSPECTOR_MAX_WIDTH, new_w))
        self._inspector_user_width = new_w
        self._last_inspector_w = 0
        self._update_responsive_widths()

    def _on_splitter_release(self, _event=None) -> None:
        self._splitter_drag_start_x = None
        self._splitter_line.configure(width=1, fg_color=_THEME["border"])

    def _reset_inspector_width(self, _event=None) -> None:
        self._inspector_user_width = max(
            self.INSPECTOR_MIN_WIDTH,
            min(self.INSPECTOR_MAX_WIDTH, int(self.design.inspector_width)),
        )
        self._last_inspector_w = 0
        self._update_responsive_widths()

    def _on_window_resize(self, event) -> None:
        if event.widget is not self:
            return
        self._update_responsive_widths()
        try:
            scale = float(self._get_window_scaling()) or 1.0
        except Exception:
            scale = 1.0
        logical_w = self.winfo_width() / scale
        if logical_w <= 200:
            return
        should_compact = logical_w < self.SIDEBAR_AUTO_BREAKPOINT
        if should_compact != self._last_auto_compact:
            self._last_auto_compact = should_compact
            if should_compact and not self._sidebar_collapsed:
                self._collapsed_by_resize = True
                self._sidebar_collapsed = True
                self._animate_sidebar_to(self.SIDEBAR_COLLAPSED)
                self._apply_sidebar_visual_state()
            elif not should_compact and self._collapsed_by_resize:
                self._collapsed_by_resize = False
                self._sidebar_collapsed = False
                self._animate_sidebar_to(self.SIDEBAR_EXPANDED)
                self._apply_sidebar_visual_state()

    def _update_responsive_widths(self) -> None:
        if getattr(self, "_source_filter", "") == "Dashboard":
            return
        total_phys_w = self.winfo_width()
        if total_phys_w <= 240:
            return
        try:
            scale = float(self.inspector_shell._get_widget_scaling()) or 1.0
        except Exception:
            scale = 1.0
        logical_w = total_phys_w / scale
        max_allowed = max(self.INSPECTOR_MIN_WIDTH, int(logical_w - self._sidebar_width - 420))
        target = max(self.INSPECTOR_MIN_WIDTH, min(self._inspector_user_width, max_allowed))
        if abs(target - self._last_inspector_w) < 3:
            return
        self._last_inspector_w = target
        self.inspector_shell.configure(width=target)
        wrap_w = max(210, target - 48)
        self.detail_title.configure(wraplength=wrap_w)
        self.detail_meta.configure(wraplength=wrap_w)
        self.match_banner.configure(wraplength=max(180, wrap_w - 32))
        self.summary_card_lbl.configure(wraplength=max(180, wrap_w - 28))
        self.insights_lbl.configure(wraplength=max(180, wrap_w - 28))
        self.meta_bullets_lbl.configure(wraplength=max(115, wrap_w - 118 if self.thumb_card.winfo_manager() else wrap_w - 28))
        self._schedule_topic_reflow()

    def _apply_treeview_style(self, mode: str) -> None:
        pal = _TREE_PALETTES.get(mode, _TREE_PALETTES["Dark"])
        cfg = self.design
        self.tree.apply_style(
            font_family=self._font_family,
            row_size=cfg.table_row_size,
            head_size=cfg.table_head_size,
            row_height=cfg.table_row_height,
            theme_mode=mode,
            palette=pal,
        )

    def _windows_set_titlebar_color(self, color_mode: str) -> None:
        self._deactivate_windows_window_header_manipulation = True
        try:
            self.after(20, lambda m=color_mode: _set_win32_titlebar_mode(self, m))
        except Exception:
            pass

    def _switch_theme(self, mode: str) -> bool:
        """Validate, synchronize, and apply a Dark/Light theme transition in-place safely."""
        prev_theme = self._current_theme
        try:
            norm = normalize_theme_mode(mode)
        except ValueError as exc:
            self.theme_var.set(prev_theme)
            if hasattr(self, "status_label") and self.status_label.winfo_exists():
                self.status_label.configure(text=str(exc))
            return False

        cur_ctk_mode = str(ctk.get_appearance_mode()).strip().lower()
        if norm == prev_theme and cur_ctk_mode == norm.lower():
            old_theme = dict(_THEME)
            self._sync_design_tokens()
            self.theme_var.set(norm)
            if old_theme != _THEME:
                self._apply_theme_in_place(old_theme, norm)
            if self._design_studio is not None and self._design_studio.winfo_exists():
                self._design_studio.refresh_theme(old_theme)
            if self._settings_dialog is not None and self._settings_dialog.winfo_exists():
                self._settings_dialog.refresh_theme(old_theme)
            return True

        old_theme = dict(_THEME)
        try:
            if hasattr(self, "status_label") and self.status_label.winfo_exists():
                self.status_label.configure(text=f"Switching to {norm} theme…")
            self.configure(cursor="watch")
            self.update_idletasks()

            # Sync global _THEME & _TREE_PALETTES BEFORE switching appearance mode or updating widgets
            self._sync_design_tokens()
            self._current_theme = norm
            self.theme_var.set(norm)
            self.db.set_setting("ui_theme", norm)

            ctk.set_appearance_mode(norm)
            if str(ctk.get_appearance_mode()).strip().lower() != norm.lower():
                raise RuntimeError(f"Appearance mode did not transition to {norm}")

            # Apply in-place across all widgets, nav links, table & dashboard without destroying active widgets
            self._apply_theme_in_place(old_theme, norm)

            if self._design_studio is not None and self._design_studio.winfo_exists():
                self._design_studio.refresh_theme(old_theme)
            if self._settings_dialog is not None and self._settings_dialog.winfo_exists():
                self._settings_dialog.refresh_theme(old_theme)

            if hasattr(self, "status_label") and self.status_label.winfo_exists():
                self.status_label.configure(text=f"Theme switched to {norm} mode")
            return True
        except Exception as exc:
            self._current_theme = prev_theme
            self.theme_var.set(prev_theme)
            self.db.set_setting("ui_theme", prev_theme)
            try:
                ctk.set_appearance_mode(prev_theme)
                self._sync_design_tokens()
                self._apply_theme_in_place(old_theme, prev_theme)
            except Exception:
                pass
            if hasattr(self, "status_label") and self.status_label.winfo_exists():
                self.status_label.configure(text=f"Theme switch failed: {exc}")
            return False
        finally:
            try:
                self.configure(cursor="")
                self.update_idletasks()
            except Exception:
                pass

    # ── Navigation, Dashboard, Search & Table Rendering ─────────────────────────
    def _on_dash_filter_typed(self, _event=None) -> None:
        if self._dash_filter_after_id is not None:
            self.after_cancel(self._dash_filter_after_id)
        self._dash_filter_after_id = self.after(120, lambda: self._render_dashboard(force=True))

    def _sync_center_view(self) -> None:
        if not hasattr(self, "dashboard_frame") or not hasattr(self, "grid_container"):
            return
        if self._source_filter == "Dashboard":
            self.grid_container.grid_remove()
            self.panel_splitter.grid_remove()
            self.inspector_shell.grid_remove()
            self.main_area.grid_configure(columnspan=3, padx=(20, 20), pady=(14, 8))
            self.dashboard_frame.grid(row=1, column=0, sticky="nsew")
            self._render_dashboard(force=False)
        else:
            self.dashboard_frame.grid_remove()
            self.main_area.grid_configure(columnspan=1, padx=(16, 10), pady=(16, 8))
            self.panel_splitter.grid(row=0, column=2, sticky="ns")
            self.inspector_shell.grid(row=0, column=3, sticky="nsew")
            self.grid_container.grid(row=1, column=0, sticky="nsew")
            self._last_inspector_w = 0
            self.after_idle(self._update_responsive_widths)

    def _select_source(self, source_key: str) -> None:
        was_dashboard = self._source_filter == "Dashboard"
        self._source_filter = source_key
        self._highlight_nav(source_key)
        self._sync_center_view()
        if source_key != "Dashboard":
            self._run_search(force=not was_dashboard)

    def _render_dashboard(self, *, force: bool = True) -> None:
        if not hasattr(self, "dash_canvas") or not self.dash_canvas.winfo_exists():
            return
        item_type = self.dash_type_var.get() if hasattr(self, "dash_type_var") else "All"
        filter_txt = self.dash_filter_var.get().strip() if hasattr(self, "dash_filter_var") else ""
        cur_key = (item_type, filter_txt)
        if not force and not self._dashboard_dirty and cur_key == self._dash_last_key:
            return
        self._dash_last_key = cur_key
        self._dashboard_dirty = False

        data = self.db.get_category_dashboard(item_type=item_type, filter_text=filter_txt)
        summary = data["summary"]
        self.dash_subtitle_lbl.configure(
            text=f"{summary['total']:,} indexed items grouped across {summary['categories']} categories"
        )
        self.dash_canvas.set_data(data)

    def _drill_down_category(self, category: str) -> None:
        item_type = self.dash_type_var.get() if hasattr(self, "dash_type_var") else "All"
        target_source = "All Sources"
        if item_type == "PDFs & Docs":
            target_source = "Documents"
        elif item_type == "Links & Media":
            target_source = "Reels & Links"

        self._source_filter = target_source
        self._highlight_nav(target_source)
        self._refresh_categories()
        cat_label = f"Category: {category}"
        self.cat_var.set(cat_label if cat_label in self.cat_menu.cget("values") else "Category: All")
        self.ext_var.set("Type: All")
        self._sync_center_view()
        self._run_search(force=True)

    def _on_dashboard_format_selected(self, fmt_label: str) -> None:
        self.cat_var.set("Category: All")
        if fmt_label == "PDF":
            self._source_filter = "Documents"
            self.ext_var.set("Type: PDF")
        elif fmt_label == "Docs & Notes":
            self._source_filter = "Documents"
            self.ext_var.set("Type: All")
        elif fmt_label in {"YouTube", "Instagram", "LinkedIn"}:
            self._source_filter = fmt_label
            self.ext_var.set("Type: All")
        else:
            self._source_filter = "Reels & Links"
            self.ext_var.set("Type: All")
        self._highlight_nav(self._source_filter)
        self._sync_center_view()
        self._run_search(force=True)

    def _auto_categorize_all(self) -> None:
        updated = self.db.recategorize_all()
        self._dashboard_dirty = True
        self._refresh_categories()
        self._render_dashboard(force=True)
        self._show_saved_popup("Categories Updated", f"{updated} items organized")

    def _highlight_nav(self, active_key: str) -> None:
        for key, row in self._nav_buttons.items():
            row.set_active(key == active_key)

    def _focus_search(self) -> None:
        self.search_entry.focus_set()
        self.search_entry.select_range(0, "end")

    def _on_search_typed(self, _event=None) -> None:
        if self._source_filter == "Dashboard" and self.search_var.get().strip():
            self._source_filter = "All Sources"
            self._highlight_nav("All Sources")
            self._sync_center_view()
        if self.search_var.get().strip():
            self.clear_btn.pack(side="left", padx=(0, 4), before=self.count_pill)
        else:
            self.clear_btn.pack_forget()
        if self._search_after_id is not None:
            self.after_cancel(self._search_after_id)
        self._search_after_id = self.after(200, self._run_search)

    def _clear_search(self) -> None:
        self.search_var.set("")
        self.clear_btn.pack_forget()
        self._run_search(force=True)

    def _selected_ext_group(self) -> str:
        val = self.ext_var.get()
        return val[6:].strip() if val.startswith("Type: ") else (val or "All")

    def _selected_category(self) -> str:
        val = self.cat_var.get()
        return val[10:].strip() if val.startswith("Category: ") else (val or "All")

    def _on_sort_menu_changed(self, label: str) -> None:
        mapping = {
            "Sort: Date": ("date", True),
            "Sort: Title": ("title", False),
            "Sort: Type": ("type", False),
            "Sort: Category": ("category", False),
        }
        col, rev = mapping.get(label, ("date", True))
        self._sort_col = col
        self._sort_reverse = rev
        for cid, base_label in self._col_labels.items():
            arrow = (" ▼" if self._sort_reverse else " ▲") if cid == self._sort_col else ""
            self.tree.heading(cid, text=base_label + arrow)
        self._apply_sort(self._current_results)
        self._populate_tree(self._current_results)

    def _run_search(self, *, force: bool = False) -> None:
        self._search_after_id = None
        if self._source_filter == "Dashboard":
            if force:
                self._last_query_key = None
                self._render_dashboard(force=True)
            return
        query = self.search_var.get().strip()
        ext_group = self._selected_ext_group()
        category = self._selected_category()
        key = (query, self._source_filter, ext_group, category)
        if not force and key == self._last_query_key:
            return
        self._last_query_key = key

        limit = 200
        results = self.db.search(
            query,
            ext_group=ext_group,
            category=category,
            source_filter=self._source_filter,
            limit=limit,
        )
        self._current_results = results
        if self._sort_col:
            self._apply_sort(results)

        doc_count, link_count, _cats = self.db.get_stats()
        total_items = doc_count + link_count
        if (
            not query
            and self._source_filter == "All Sources"
            and ext_group == "All"
            and category == "All"
            and len(results) == limit
            and total_items > limit
        ):
            count_text = f"{len(results)} of {total_items}"
        else:
            count_text = str(len(results))

        if query:
            self.count_pill.configure(text=f"{count_text} found")
            self.results_header.configure(text=f"RESULTS ({count_text})")
        else:
            self.count_pill.configure(text="Ctrl K")
            scope = category.upper() if category != "All" else self._source_filter.upper()
            self.results_header.configure(text=f"{scope} ({count_text})")
        self._populate_tree(results)

    def _sort_by_column(self, col_id: str) -> None:
        if self._sort_col == col_id:
            self._sort_reverse = not self._sort_reverse
        else:
            self._sort_col = col_id
            self._sort_reverse = False

        for cid, base_label in self._col_labels.items():
            arrow = (" ▼" if self._sort_reverse else " ▲") if cid == self._sort_col else ""
            self.tree.heading(cid, text=base_label + arrow)

        sort_label_map = {
            "date": "Sort: Date",
            "title": "Sort: Title",
            "type": "Sort: Type",
            "category": "Sort: Category",
        }
        if col_id in sort_label_map:
            self.sort_var.set(sort_label_map[col_id])

        self._apply_sort(self._current_results)
        self._populate_tree(self._current_results)

    def _apply_sort(self, items: list[SearchResult]) -> None:
        col = self._sort_col
        if col == "type":
            items.sort(key=lambda r: r.ext.lower(), reverse=self._sort_reverse)
        elif col == "title":
            items.sort(key=lambda r: _display_title(r).lower(), reverse=self._sort_reverse)
        elif col == "category":
            items.sort(key=lambda r: (r.topic_category or r.category).lower(), reverse=self._sort_reverse)
        elif col == "date":
            items.sort(key=lambda r: r.mtime_ns, reverse=self._sort_reverse)
        elif col == "summary":
            items.sort(key=lambda r: _single_line_summary(r).lower(), reverse=self._sort_reverse)

    def _populate_tree(self, results: list[SearchResult]) -> None:
        self.tree.delete(*self.tree.get_children())
        self._results_by_iid.clear()

        first_iid: str | None = None
        for idx, item in enumerate(results):
            prefix = "L" if item.is_link else ("P" if item.is_phone else "D")
            iid = f"{prefix}_{item.doc_id}"
            self._results_by_iid[iid] = item
            badge = (
                f"📱 {item.ext.lstrip('.').upper() or 'FILE'}"
                if item.is_phone
                else (item.ext.lstrip(".").upper() or "FILE")
            )
            tag = "odd" if idx % 2 else "even"
            cat_display = item.topic_category or item.category
            self.tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    badge,
                    _display_title(item),
                    cat_display,
                    _format_mtime(item.mtime_ns),
                    _single_line_summary(item),
                ),
                tags=(tag,),
            )
            if first_iid is None:
                first_iid = iid

        if first_iid is not None:
            self.tree.selection_set(first_iid)
            self.tree.focus(first_iid)
            self._display_item(self._results_by_iid[first_iid])
        else:
            self._clear_inspector()

    def _on_tree_select(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        item = self._results_by_iid.get(sel[0])
        if item is not None:
            self._display_item(item)

    # ── Right Detail Panel Rendering & Auto-Save ────────────────────────────────
    def _clear_inspector(self) -> None:
        self._selected_item = None
        self._preview_req_id = getattr(self, "_preview_req_id", 0) + 1
        self._thumb_ctk_img = None
        self.thumb_card.configure(fg_color=_THEME["panel"])
        self.thumb_label.configure(image=None, text="No item selected", text_color=_THEME["muted"])
        self.detail_title.configure(text="No matching items")
        self.detail_meta.configure(text="")
        self.open_btn.configure(state="disabled")
        self.copy_btn.configure(state="disabled")
        self.preview_btn.configure(state="disabled")
        self.more_btn.configure(state="disabled")
        self.add_topic_btn.configure(state="disabled")
        self.note_box.configure(state="normal")
        self.note_box.delete("1.0", "end")
        self.note_box.configure(state="disabled")
        self.preview_text.configure(state="normal")
        self.preview_text.delete("1.0", "end")
        self.preview_text.configure(state="disabled")
        self.save_desc_btn.configure(state="disabled")
        self.edit_summary_btn.configure(state="disabled")
        self.transcript_range_lbl.configure(text="")
        self.meta_bullets_lbl.configure(text="• Select an item to view details")
        self.summary_card_lbl.configure(text="Select any item to view its structured summary.")
        self.insights_lbl.configure(text="✓ Structured takeaways appear here")
        self._render_topics([])

    def _display_item(self, item: SearchResult) -> None:
        self._flush_note_autosave()
        self._selected_item = item
        title_str = _display_title(item)
        self.detail_title.configure(text=title_str)

        structured = build_structured_detail(item)

        # Thumbnail card inside Metadata
        banner_bg = _THUMB_COLORS.get(item.category, "#2563EB")
        self.thumb_card.configure(fg_color=banner_bg)
        if item.is_link:
            thumb_caption = f"{item.category}\nthumbnail" if item.category != "Web" else "Web\nbookmark"
        else:
            pages = f"\n{item.page_count}p" if item.page_count else ""
            ext = item.ext.lstrip(".").upper() or "FILE"
            thumb_caption = f"{ext}{pages}"
        self._thumb_ctk_img = None
        self.thumb_label.configure(image=None, text=thumb_caption, text_color="#FFFFFF")
        self.preview_btn.configure(state="normal")
        self._preview_req_id = getattr(self, "_preview_req_id", 0) + 1
        req_id = self._preview_req_id
        thumb_url = structured.thumbnail_url

        def _load_thumb() -> None:
            pil = load_thumbnail_pil(item, thumbnail_url=thumb_url, size=(92, 108))
            if pil is None:
                return

            def _apply() -> None:
                if req_id != getattr(self, "_preview_req_id", 0) or not self.thumb_label.winfo_exists():
                    return
                ctk_im = ctk.CTkImage(light_image=pil, dark_image=pil, size=(92, 108))
                self._thumb_ctk_img = ctk_im
                self.thumb_card.configure(fg_color=_THEME["panel"])
                self.thumb_label.configure(image=ctk_im, text="")

            try:
                self.after(0, _apply)
            except Exception:
                pass

        if thumb_url or (not item.is_link and item.path.is_file()):
            threading.Thread(target=_load_thumb, daemon=True).start()

        self.transcript_range_lbl.configure(text=structured.transcript_range)
        self.meta_bullets_lbl.configure(text="\n".join(f"• {b}" for b in structured.metadata_bullets))
        self.summary_card_lbl.configure(text=structured.summary_text)
        self.insights_lbl.configure(text="\n".join(f"✓  {ins}" for ins in structured.insights))
        self.edit_summary_btn.configure(state="normal")

        cat_display = item.topic_category or item.category
        if item.is_link:
            date_str = _format_mtime(item.mtime_ns)
            via_wa = "from WhatsApp" if "whatsapp" in (item.keywords + " " + item.user_notes).lower() else ""
            author_part = f" · {item.author}" if item.author else ""
            via_part = f" {via_wa}" if via_wa else ""
            self.detail_meta.configure(text=f"{item.category} · {cat_display}{author_part}, saved {date_str}{via_part}")
            self.open_btn.configure(text="Open post", state="normal")
            self.copy_btn.configure(text="Copy link", state="normal")
        else:
            pages = f" · {item.page_count}p" if item.page_count else ""
            self.detail_meta.configure(
                text=f"{cat_display}{pages} · {_format_size(item.size_bytes)}, modified {_format_mtime(item.mtime_ns)}"
            )
            self.open_btn.configure(text="Open file", state="normal")
            self.copy_btn.configure(text="Copy path", state="normal")

        self.more_btn.configure(state="normal")

        # Note box (auto-saving)
        self._suppress_auto_note = True
        self.note_box.configure(state="normal")
        self.note_box.delete("1.0", "end")
        self.note_box.insert("1.0", item.user_notes)
        self._suppress_auto_note = False
        self.auto_saved_lbl.configure(text="Saved automatically" if item.user_notes.strip() else "Add a note above — saves automatically")

        # Topics pills + Add topic
        keywords = [k.strip() for k in item.keywords.split(",") if k.strip()][:8]
        self._render_topics(keywords)
        self.add_topic_btn.configure(state="normal")
        self.add_topic_entry.pack_forget()

        # Transcript / Description (hide when it only repeats source/platform name & no match snippet)
        active_query = self.search_var.get().strip()
        snippet = item.snippet or (
            self.db.get_item_snippet(item.doc_id, active_query, is_link=item.is_link)
            if active_query
            else ""
        )
        if snippet:
            self.match_banner.configure(text=f"Match: {snippet.replace('«', '[').replace('»', ']')}")
            self.match_banner.grid(row=0, column=0, sticky="ew", padx=4, pady=(4, 0))
        else:
            self.match_banner.grid_remove()

        self.preview_text.configure(state="normal")
        self.preview_text.delete("1.0", "end")
        self.preview_text.insert("1.0", item.preview_text)
        self.save_desc_btn.configure(state="normal")

        t_mode = self.design.transcript_mode
        if t_mode == "hide" or (t_mode == "auto" and _is_redundant_transcript(item) and not snippet):
            self.desc_section.pack_forget()
        else:
            if not self.desc_section.winfo_manager():
                self.desc_section.pack(fill="x", padx=16, pady=(0, 10), before=self.metadata_card)

    def _on_topics_frame_configure(self, event) -> None:
        if event.width != self._last_topics_width and event.width > 40:
            self._last_topics_width = event.width
            self._schedule_topic_reflow()

    def _schedule_topic_reflow(self) -> None:
        if self._topic_reflow_id is not None:
            return
        self._topic_reflow_id = self.after_idle(self._flush_topic_reflow)

    def _flush_topic_reflow(self) -> None:
        self._topic_reflow_id = None
        if hasattr(self, "kw_chips_frame") and self.kw_chips_frame.winfo_exists():
            self._render_topics(self._current_topics)

    def _render_topics(self, keywords: list[str]) -> None:
        self._current_topics = list(keywords)
        for child in self.kw_chips_frame.winfo_children():
            child.place_forget()

        try:
            scale = float(self.kw_chips_frame._get_widget_scaling()) or 1.0
        except Exception:
            scale = 1.0
        measured_w = self.kw_chips_frame.winfo_width()
        if measured_w > 40:
            avail_w = max(180, int(measured_w / scale))
        else:
            avail_w = max(180, self._inspector_user_width - 52)

        px_font_size = -max(10, int(round(12 * scale)))
        chip_font = tkfont.Font(family=self._font_family, size=px_font_size, weight="bold")
        btn_font = tkfont.Font(family=self._font_family, size=px_font_size, weight="normal")
        gap = 6
        pill_h = 26
        x = 0
        y = 0

        for idx, btn in enumerate(self._topic_pool):
            if idx >= len(keywords):
                continue
            kw = keywords[idx]
            pill_w = min(avail_w, max(44, int(round(chip_font.measure(kw) / scale)) + 22))
            if x > 0 and x + pill_w > avail_w:
                x = 0
                y += pill_h + gap
            btn.configure(text=kw, width=pill_w, height=pill_h, command=lambda word=kw: self._search_keyword(word))
            btn.place(x=x, y=y)
            x += pill_w + gap

        add_w = max(96, int(round(btn_font.measure("+ Add topic") / scale)) + 22)
        if x > 0 and x + add_w > avail_w:
            x = 0
            y += pill_h + 8
        elif x == 0 and keywords:
            y += 8
        self.add_topic_btn.configure(width=add_w, height=pill_h)
        self.add_topic_btn.place(x=x, y=y)
        self.kw_chips_frame.configure(height=y + pill_h + 2)

    def _toggle_add_topic_input(self) -> None:
        if not self._selected_item:
            return
        if self.add_topic_entry.winfo_manager():
            self.add_topic_entry.pack_forget()
            return
        self.add_topic_entry.delete(0, "end")
        self.add_topic_entry.pack(fill="x", padx=16, pady=(6, 8), after=self.kw_chips_frame)
        self.add_topic_entry.focus_set()

    def _commit_new_topic(self, _event=None) -> None:
        if not self._selected_item:
            return
        new_topic = self.add_topic_entry.get().strip().strip(",")
        if not new_topic:
            self.add_topic_entry.pack_forget()
            return
        existing = [k.strip() for k in self._selected_item.keywords.split(",") if k.strip()]
        if new_topic.lower() not in {k.lower() for k in existing}:
            existing.append(new_topic)
        joined = ", ".join(existing[:8])
        edited_key = (self._selected_item.is_link, self._selected_item.doc_id)
        self.db.update_item_details(
            self._selected_item.doc_id,
            is_link=self._selected_item.is_link,
            title=self._selected_item.filename,
            author=self._selected_item.author,
            description=self._selected_item.description,
            keywords=joined,
            user_notes=self._selected_item.user_notes,
        )
        self.add_topic_entry.pack_forget()
        self._refresh_selected_after_silent_save(edited_key)
        self.auto_saved_lbl.configure(text=f"Saved automatically · added '{new_topic}'")

    def _on_note_typed(self, _event=None) -> None:
        if self._suppress_auto_note or not self._selected_item:
            return
        self.auto_saved_lbl.configure(text="Saving…")
        if self._note_save_after_id is not None:
            self.after_cancel(self._note_save_after_id)
        self._note_save_after_id = self.after(450, self._flush_note_autosave)

    def _flush_note_autosave(self) -> None:
        if self._note_save_after_id is not None:
            try:
                self.after_cancel(self._note_save_after_id)
            except Exception:
                pass
            self._note_save_after_id = None
        if not self._selected_item:
            return
        new_note = self.note_box.get("1.0", "end").strip()
        if new_note == (self._selected_item.user_notes or "").strip():
            return
        edited_key = (self._selected_item.is_link, self._selected_item.doc_id)
        self.db.update_item_details(
            self._selected_item.doc_id,
            is_link=self._selected_item.is_link,
            title=self._selected_item.filename,
            author=self._selected_item.author,
            description=self._selected_item.description,
            keywords=self._selected_item.keywords,
            user_notes=new_note,
        )
        self._refresh_selected_after_silent_save(edited_key)
        self.auto_saved_lbl.configure(text="✓ Saved automatically")

    def _refresh_selected_after_silent_save(self, edited_key: tuple[bool, int]) -> None:
        """Update cached item and matching Treeview row without stealing text focus."""
        iid = f"{'L' if edited_key[0] else 'D'}_{edited_key[1]}"
        # Update in-memory copy from DB so UI stays consistent
        updated = self.db.search(
            self.search_var.get().strip(),
            ext_group=self._selected_ext_group(),
            category=self._selected_category(),
            source_filter=self._source_filter,
            limit=200,
        )
        refreshed_item = next(
            (r for r in updated if r.is_link == edited_key[0] and r.doc_id == edited_key[1]),
            None,
        )
        if refreshed_item is not None:
            self._selected_item = refreshed_item
            self._results_by_iid[iid] = refreshed_item
            if self.tree.exists(iid):
                badge = refreshed_item.ext.lstrip(".").upper() or "FILE"
                self.tree.item(
                    iid,
                    values=(
                        badge,
                        _display_title(refreshed_item),
                        refreshed_item.category,
                        _format_mtime(refreshed_item.mtime_ns),
                        _single_line_summary(refreshed_item),
                    ),
                )
            keywords = [k.strip() for k in refreshed_item.keywords.split(",") if k.strip()][:8]
            self._render_topics(keywords)

    def _toggle_preview(self) -> None:
        self._preview_open = not self._preview_open
        if self._preview_open:
            self.preview_wrap.pack(fill="x", padx=8, pady=(0, 8))
            self.preview_toggle_btn.configure(text="▾  Transcript")
        else:
            self.preview_wrap.pack_forget()
            self.preview_toggle_btn.configure(text="▸  Transcript")

    def _search_keyword(self, keyword: str) -> None:
        self.search_var.set(keyword)
        self.clear_btn.pack(side="left", padx=(0, 4), before=self.count_pill)
        self._run_search(force=True)

    def _save_description_transcript(self) -> None:
        if not self._selected_item:
            return
        new_content = self.preview_text.get("1.0", "end").strip()
        new_notes = self.note_box.get("1.0", "end").strip()
        item_title = _display_title(self._selected_item)
        edited_key = (self._selected_item.is_link, self._selected_item.doc_id)
        self.db.update_item_details(
            self._selected_item.doc_id,
            is_link=self._selected_item.is_link,
            title=self._selected_item.filename,
            author=self._selected_item.author,
            description=self._selected_item.description,
            keywords=self._selected_item.keywords,
            user_notes=new_notes,
            content=new_content,
        )
        self._on_summary_edited(edited_key, popup_section="Description / Transcript", item_title=item_title)
        self.status_label.configure(text=f"Saved description/transcript for '{item_title}'.")

    # ── Saved Notification Pop-Up ───────────────────────────────────────────────
    def _dismiss_saved_popup(self) -> None:
        if self._save_toast_after_id is not None:
            try:
                self.after_cancel(self._save_toast_after_id)
            except Exception:
                pass
            self._save_toast_after_id = None
        if self._save_toast is not None:
            try:
                if self._save_toast.winfo_exists():
                    self._save_toast.destroy()
            except Exception:
                pass
            self._save_toast = None

    def _show_saved_popup(self, section: str, item_title: str) -> None:
        """Display a themed pop-up notifying the user that changes were saved."""
        ff = self._font_family
        self._dismiss_saved_popup()
        popup = _SafeCTkToplevel(self)
        popup._deactivate_windows_window_header_manipulation = True
        self._save_toast = popup
        popup.title("Saved")
        popup.resizable(False, False)
        popup.transient(self)
        popup.attributes("-topmost", True)
        if ICON_ICO_PATH.exists():
            self.after(50, lambda p=popup: p.iconbitmap(str(ICON_ICO_PATH)) if p.winfo_exists() else None)

        pop_w, pop_h = 380, 168
        try:
            self.update_idletasks()
            x = self.winfo_rootx() + max(20, (self.winfo_width() - pop_w) // 2)
            y = self.winfo_rooty() + max(20, (self.winfo_height() - pop_h) // 2)
            popup.geometry(f"{pop_w}x{pop_h}+{x}+{y}")
        except Exception:
            popup.geometry(f"{pop_w}x{pop_h}")

        card = ctk.CTkFrame(
            popup,
            corner_radius=10,
            fg_color=_THEME["bg"],
            border_width=1,
            border_color=("#16A34A", "#22C55E"),
        )
        card.pack(fill="both", expand=True, padx=10, pady=10)

        top = ctk.CTkFrame(card, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(
            top,
            text="✓",
            width=28,
            height=28,
            corner_radius=14,
            fg_color=("#DCFCE7", "#14532D"),
            text_color=("#15803D", "#4ADE80"),
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
        ).pack(side="left", padx=(0, 10))
        ctk.CTkLabel(
            top,
            text="Changes Saved",
            font=ctk.CTkFont(family=ff, size=FS_SUBHEAD, weight="bold"),
            text_color=_THEME["text"],
        ).pack(side="left")

        short_title = item_title if len(item_title) <= 34 else item_title[:31] + "…"
        ctk.CTkLabel(
            card,
            text=f"{section} saved for '{short_title}'.",
            wraplength=328,
            justify="left",
            anchor="w",
            font=ctk.CTkFont(family=ff, size=FS_UI),
            text_color=_THEME["muted"],
        ).pack(fill="x", padx=14, pady=(2, 8))

        ok_btn = ctk.CTkButton(
            card,
            text="OK",
            width=82,
            height=30,
            corner_radius=10,
            fg_color="#16A34A",
            hover_color="#15803D",
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=FS_UI, weight="bold"),
            command=self._dismiss_saved_popup,
        )
        ok_btn.pack(anchor="e", padx=14, pady=(0, 10))
        popup.bind("<Return>", lambda _e: self._dismiss_saved_popup())
        popup.bind("<Escape>", lambda _e: self._dismiss_saved_popup())
        popup.protocol("WM_DELETE_WINDOW", self._dismiss_saved_popup)
        self._save_toast_after_id = self.after(2500, self._dismiss_saved_popup)

    # ── Item Actions & ⋯ Menu ───────────────────────────────────────────────────
    def _show_more_menu(self) -> None:
        if not self._selected_item:
            return
        is_dark = self._current_theme == "Dark"
        menu = Menu(
            self,
            tearoff=0,
            bg="#111827" if is_dark else "#FFFFFF",
            fg="#EEF2FA" if is_dark else "#131A2A",
            activebackground="#2563EB",
            activeforeground="#FFFFFF",
            borderwidth=1,
            font=(self._font_family, 11),
        )
        menu.add_command(label="Edit Summary & Details…", command=self._open_edit_summary_dialog)
        if self._selected_item.is_link:
            menu.add_command(label="Re-fetch Link Details", command=self._refetch_selected_link)
        else:
            menu.add_command(label="Open Containing Folder", command=self._reveal_selected)
        menu.add_command(label="Refresh Incomplete Links", command=self._refresh_incomplete_links)
        menu.add_separator()
        menu.add_command(label="Export as Markdown (.md)…   Ctrl+E", command=self._export_selected_markdown)
        menu.add_command(label="Copy as Markdown", command=self._copy_selected_markdown)
        menu.add_command(label="Export Visible List to Folder (.md)…", command=self._export_visible_markdown_folder)
        menu.add_separator()
        delete_label = "Delete Saved Link…" if self._selected_item.is_link else "Remove from Index…"
        menu.add_command(label=delete_label, command=self._confirm_delete_selected)

        x = self.more_btn.winfo_rootx()
        y = self.more_btn.winfo_rooty() + self.more_btn.winfo_height() + 4
        self._more_menu = menu
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _merge_link_keywords(self, old_keywords: str, new_keywords: str) -> str:
        merged: list[str] = []
        for raw in (new_keywords + "," + old_keywords).split(","):
            tok = raw.strip().lower()
            if tok and tok not in merged:
                merged.append(tok)
        return ", ".join(merged[:14])

    def _refetch_selected_link(self) -> None:
        item = self._selected_item
        if not item or not item.is_link or not item.url:
            return
        self._flush_note_autosave()
        target_id = item.doc_id
        url = item.url
        existing_notes = item.user_notes
        existing_kws = item.keywords
        self.status_label.configure(text=f"Re-fetching details for {url[:55]}…")

        def worker() -> None:
            try:
                info = extract_link_info(url, user_note=existing_notes, timeout=10.0)
                if info.content or (info.title and info.title.lower() not in {"instagram", "threads", "linkedin"}):
                    merged_kws = self._merge_link_keywords(existing_kws, info.keywords)
                    self.db.upsert_link(
                        url=url,
                        platform=info.platform,
                        title=info.title,
                        author=info.author or item.author,
                        description=info.description,
                        keywords=merged_kws,
                        content=info.content,
                        user_notes=existing_notes,
                    )
                    self.after(
                        0,
                        lambda: (
                            self._run_search(force=True),
                            self._refresh_selected_after_silent_save((True, target_id)),
                            self.status_label.configure(text=f"Updated: {info.title[:65]} ({info.fetch_note})"),
                        ),
                    )
                else:
                    self.after(0, lambda: self.status_label.configure(text=info.fetch_note))
            except Exception as exc:
                self.after(0, lambda e=exc: self.status_label.configure(text=f"Could not re-fetch link: {e}"))

        threading.Thread(target=worker, daemon=True).start()

    def _refresh_incomplete_links(self) -> None:
        rows = self.db.list_incomplete_links(limit=250)
        if not rows:
            messagebox.showinfo("All Links Enriched", "All saved links already have rich metadata and summaries.", parent=self)
            return
        self.status_label.configure(text=f"Refreshing {len(rows)} incomplete link(s)…")

        def worker() -> None:
            updated = 0
            for idx, row in enumerate(rows, start=1):
                url = str(row["url"])
                old_notes = str(row.get("user_notes") or "")
                old_kws = str(row.get("keywords") or "")
                old_author = str(row.get("author") or "")
                try:
                    info = extract_link_info(url, user_note=old_notes, timeout=8.0)
                    has_rich = "[Meta]" in info.content or (
                        bool(info.content.strip())
                        and "click Edit" not in info.description
                        and "limited preview" not in info.fetch_note.lower()
                    )
                    if has_rich:
                        self.db.upsert_link(
                            url=url,
                            platform=info.platform,
                            title=info.title,
                            author=info.author or old_author,
                            description=info.description,
                            keywords=self._merge_link_keywords(old_kws, info.keywords),
                            content=info.content,
                            user_notes=old_notes,
                        )
                        updated += 1
                except Exception:
                    continue
                if idx % 5 == 0 or idx == len(rows):
                    self.after(
                        0,
                        lambda i=idx, tot=len(rows), upd=updated: self.status_label.configure(
                            text=f"Refreshing links ({i}/{tot}) — {upd} enriched…"
                        ),
                    )
            self.after(
                0,
                lambda upd=updated, tot=len(rows): (
                    self._refresh_categories(),
                    self._run_search(force=True),
                    self.status_label.configure(text=f"Link refresh complete: enriched {upd} of {tot} link(s)."),
                ),
            )

        threading.Thread(target=worker, daemon=True).start()

    def _export_selected_markdown(self, dest_path: Path | None = None) -> Path | None:
        if not self._selected_item:
            return None
        self._flush_note_autosave()
        item = self._selected_item
        if dest_path is None:
            chosen = filedialog.asksaveasfilename(
                parent=self,
                title="Export Item as Markdown (.md)",
                initialfile=suggest_markdown_filename(item),
                defaultextension=".md",
                filetypes=[("Markdown files", "*.md"), ("All files", "*.*")],
            )
            if not chosen:
                return None
            dest_path = Path(chosen)
        written = export_item_to_markdown(item, dest_path)
        self.status_label.configure(text=f"Exported Markdown: {written}")
        self._show_saved_popup("Markdown Export", written.name)
        return written

    def _copy_selected_markdown(self) -> str:
        if not self._selected_item:
            return ""
        self._flush_note_autosave()
        md = format_item_markdown(self._selected_item)
        self.clipboard_clear()
        self.clipboard_append(md)
        title = _display_title(self._selected_item)
        self.status_label.configure(text=f"Copied Markdown for '{title}' to clipboard.")
        return md

    def _export_visible_markdown_folder(self, dest_dir: Path | None = None) -> list[Path]:
        if not self._current_results:
            messagebox.showinfo("Nothing to Export", "No items are currently visible in the table.", parent=self)
            return []
        self._flush_note_autosave()
        if dest_dir is None:
            chosen = filedialog.askdirectory(
                parent=self,
                title="Choose Folder (e.g. Obsidian Vault / Capacities / Logseq Inbox)",
            )
            if not chosen:
                return []
            dest_dir = Path(chosen)
        written = export_items_to_folder(self._current_results, dest_dir)
        self.status_label.configure(text=f"Exported {len(written)} Markdown file(s) to {dest_dir}")
        self._show_saved_popup("Markdown Batch Export", f"{len(written)} .md file(s)")
        return written

    def _confirm_delete_selected(self) -> None:
        if not self._selected_item:
            return
        title = _display_title(self._selected_item)
        kind = "saved link" if self._selected_item.is_link else "index entry for this document"
        confirmed = messagebox.askyesno(
            "Confirm Delete",
            f"Remove {kind}?\n\n'{title}'",
            parent=self,
        )
        if not confirmed:
            return
        if self._selected_item.is_link:
            self.db.delete_link(self._selected_item.doc_id)
        else:
            self.db.delete_document(self._selected_item.doc_id)
        self._selected_item = None
        self._refresh_categories()
        self._run_search(force=True)
        self.status_label.configure(text=f"Removed '{title}'.")

    def _open_media_preview_modal(self) -> None:
        """Open a clean lightbox modal showing full-size Image, Video storyboard/frame, Reel cover, or PDF cover."""
        item = self._selected_item
        if not item:
            return
        ff = self._font_family
        structured = build_structured_detail(item)
        title_str = _display_title(item)

        win = _SafeCTkToplevel(self)
        win._deactivate_windows_window_header_manipulation = True
        win.title(f"Preview — {title_str[:60]}")
        win.geometry("760x590")
        win.minsize(560, 440)
        win.transient(self)
        win.grab_set()
        win.configure(fg_color=_THEME["bg"])
        if ICON_ICO_PATH.exists():
            self.after(50, lambda w=win: w.iconbitmap(str(ICON_ICO_PATH)) if w.winfo_exists() else None)

        header = ctk.CTkFrame(win, fg_color=_THEME["panel"], corner_radius=0, height=54)
        header.pack(fill="x")
        header.pack_propagate(False)
        ctk.CTkLabel(
            header,
            text=title_str[:70],
            font=ctk.CTkFont(family=ff, size=14, weight="bold"),
            text_color=_THEME["text"],
            anchor="w",
        ).pack(side="left", fill="x", expand=True, padx=16)

        ctk.CTkButton(
            header,
            text="Close",
            width=74,
            height=32,
            corner_radius=8,
            fg_color=_THEME["surface"],
            hover_color=_THEME["selected"],
            border_width=1,
            border_color=_THEME["border"],
            text_color=_THEME["text"],
            command=win.destroy,
        ).pack(side="right", padx=(6, 14))

        ctk.CTkButton(
            header,
            text="Open / Play" if not item.is_link else f"Open on {item.category}",
            width=128,
            height=32,
            corner_radius=8,
            fg_color=_THEME["primary"],
            hover_color=_THEME["primary_hover"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=ff, size=12, weight="bold"),
            command=lambda: (self._open_selected(), win.destroy()),
        ).pack(side="right", padx=(6, 0))

        body = ctk.CTkFrame(win, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=16, pady=12)

        subtitle_lbl = ctk.CTkLabel(
            body,
            text="Loading high-resolution preview…",
            font=ctk.CTkFont(family=ff, size=12),
            text_color=_THEME["muted"],
            anchor="w",
        )
        subtitle_lbl.pack(fill="x", pady=(0, 8))

        canvas_box = ctk.CTkFrame(body, fg_color=_THEME["surface"], corner_radius=12, border_width=1, border_color=_THEME["border"])
        canvas_box.pack(fill="both", expand=True)

        img_lbl = ctk.CTkLabel(
            canvas_box,
            text="Preparing visual preview…",
            font=ctk.CTkFont(family=ff, size=13),
            text_color=_THEME["muted"],
        )
        img_lbl.pack(expand=True, padx=12, pady=12)

        strip = ctk.CTkFrame(body, fg_color="transparent")
        win._modal_imgs = []  # keep strong references to CTkImage instances

        def _worker() -> None:
            payload = load_full_preview_payload(item, thumbnail_url=structured.thumbnail_url, max_size=(690, 410))

            def _render() -> None:
                if not win.winfo_exists():
                    return
                if payload.main_image is not None:
                    w, h = payload.main_image.size
                    ctk_main = ctk.CTkImage(light_image=payload.main_image, dark_image=payload.main_image, size=(w, h))
                    win._modal_imgs.append(ctk_main)
                    img_lbl.configure(image=ctk_main, text="")
                    subtitle_lbl.configure(text=payload.subtitle or f"{item.category} · {structured.summary_text[:110]}")
                else:
                    img_lbl.configure(
                        image=None,
                        text=f"No direct image/video preview available.\n\n{structured.summary_text[:240]}",
                        wraplength=520,
                    )
                    subtitle_lbl.configure(text=f"{item.category} · Use 'Open / Play' above to view full media")

                if payload.storyboard:
                    strip.pack(fill="x", pady=(10, 0))
                    ctk.CTkLabel(
                        strip,
                        text="Video Timeline:",
                        font=ctk.CTkFont(family=ff, size=11, weight="bold"),
                        text_color=_THEME["muted"],
                    ).pack(side="left", padx=(0, 8))
                    for ts_label, fr_pil in payload.storyboard:
                        fw, fh = fr_pil.size
                        ctk_fr = ctk.CTkImage(light_image=fr_pil, dark_image=fr_pil, size=(fw, fh))
                        win._modal_imgs.append(ctk_fr)
                        btn = ctk.CTkButton(
                            strip,
                            text=ts_label,
                            image=ctk_fr,
                            compound="top",
                            width=fw + 8,
                            height=fh + 22,
                            corner_radius=8,
                            fg_color=_THEME["surface"],
                            hover_color=_THEME["selected"],
                            border_width=1,
                            border_color=_THEME["border"],
                            text_color=_THEME["text"],
                            font=ctk.CTkFont(family=ff, size=10, weight="bold"),
                            command=lambda im=fr_pil: _show_frame_large(im),
                        )
                        btn.pack(side="left", padx=(0, 8))

            def _show_frame_large(small_im) -> None:
                # Re-use already rendered image scaled cleanly for quick inspect
                from PIL import ImageOps
                big = ImageOps.contain(small_im, (640, 380))
                ctk_big = ctk.CTkImage(light_image=big, dark_image=big, size=big.size)
                win._modal_imgs.append(ctk_big)
                img_lbl.configure(image=ctk_big, text="")

            try:
                win.after(0, _render)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _open_selected(self) -> None:
        if not self._selected_item:
            return
        if self._selected_item.is_phone:
            messagebox.showinfo(
                "Stored on Phone",
                f"Device: {self._selected_item.source_device or 'Phone'}\n"
                f"Phone Path: {self._selected_item.path}\n\n"
                f"Open RecallMobile on your phone and tap 'Send to PC' on this file to pull a copy directly into RecallDesk.",
            )
            return
        if self._selected_item.is_link:
            scheme = urllib.parse.urlsplit(self._selected_item.url).scheme.lower()
            if scheme not in {"http", "https"}:
                messagebox.showerror("Blocked Link", f"Unsupported URL scheme: {scheme}")
                return
            webbrowser.open(self._selected_item.url)
            return
        if not self._selected_item.path.exists():
            messagebox.showerror("Missing File", f"File not found:\n{self._selected_item.path}")
            return
        os.startfile(str(self._selected_item.path))

    def _reveal_selected(self) -> None:
        if not self._selected_item or self._selected_item.is_link:
            return
        if self._selected_item.is_phone:
            self._copy_selected_path()
            return
        if not self._selected_item.path.exists():
            messagebox.showerror("Missing File", f"File not found:\n{self._selected_item.path}")
            return
        subprocess.Popen(["explorer", "/select,", str(self._selected_item.path)])

    def _copy_selected_path(self) -> None:
        if not self._selected_item:
            return
        val = self._selected_item.url if self._selected_item.is_link else str(self._selected_item.path)
        self.clipboard_clear()
        self.clipboard_append(val)
        self.status_label.configure(text=f"Copied: {val}")

    # ── Dialog Launchers & Sync ─────────────────────────────────────────────────
    def _import_whatsapp_dialog(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="Select Exported WhatsApp Chat (.txt or .zip)",
            filetypes=[("WhatsApp Chat Export", "*.txt *.zip"), ("All files", "*.*")],
        )
        if not chosen:
            return

        path = Path(chosen)
        self.status_label.configure(text=f"Scanning WhatsApp export: {path.name}…")

        def worker() -> None:
            try:
                stats = import_whatsapp_chat(
                    self.db,
                    path,
                    on_progress=lambda msg: self.after(0, lambda m=msg: self.status_label.configure(text=m)),
                )
                self.after(
                    0,
                    lambda: self._on_link_saved(
                        f"WhatsApp import complete: {stats.imported} link(s) imported from {stats.links_found} found."
                    ),
                )
            except Exception as exc:
                self.after(0, lambda e=str(exc): messagebox.showerror("WhatsApp Import Error", e))

        threading.Thread(target=worker, daemon=True).start()

    def _open_design_studio(self) -> None:
        if self._design_studio is not None and self._design_studio.winfo_exists():
            self._design_studio.lift()
            self._design_studio.focus_set()
            return
        self._design_studio = DesignStudioDialog(self)

    def _open_settings_dialog(self) -> None:
        if self._settings_dialog is not None and self._settings_dialog.winfo_exists():
            self._settings_dialog.lift()
            self._settings_dialog.focus_set()
            return
        self._settings_dialog = SettingsDialog(self)

    def _open_feedback_dialog(self) -> None:
        FeedbackDialog(self)

    def _re_authenticate_or_exit(self) -> None:
        self.withdraw()
        acct = get_active_account(self.db)
        gate = ctk.CTkToplevel(self)
        gate.title("RecallDesk — Unlock Workspace")
        gate.geometry("400x260")
        gate.configure(fg_color=_THEME["bg"])
        ff = self._font_family
        unlocked = [False]

        ctk.CTkLabel(
            gate,
            text=f"Unlock ({acct.login_id if acct else 'Workspace'})",
            font=ctk.CTkFont(family=ff, size=FS_TITLE, weight="bold"),
            text_color=_THEME["text"],
        ).pack(anchor="w", padx=22, pady=(20, 6))
        uid_entry = ctk.CTkEntry(gate, height=34, fg_color=_THEME["surface"], border_color=_THEME["border"], text_color=_THEME["text"])
        uid_entry.pack(fill="x", padx=22, pady=(4, 8))
        if acct:
            uid_entry.insert(0, acct.login_id)
        pw_entry = ctk.CTkEntry(gate, show="•", placeholder_text="Password", height=34, fg_color=_THEME["surface"], border_color=_THEME["border"], text_color=_THEME["text"])
        pw_entry.pack(fill="x", padx=22, pady=(0, 6))
        err_lbl = ctk.CTkLabel(gate, text="", font=ctk.CTkFont(family=ff, size=FS_CAPTION, weight="bold"), text_color=("#B91C1C", "#F87171"))
        err_lbl.pack(anchor="w", padx=22, pady=(0, 6))

        def _try_unlock() -> None:
            res = authenticate_local_account(self.db, uid_entry.get().strip(), pw_entry.get(), keep_signed_in=True)
            if not res.ok:
                err_lbl.configure(text=res.reason)
                return
            unlocked[0] = True
            gate.destroy()

        ctk.CTkButton(gate, text="Unlock RecallDesk", height=36, corner_radius=8, fg_color=_THEME["primary"], hover_color=_THEME["primary_hover"], text_color="#FFFFFF", command=_try_unlock).pack(fill="x", padx=22, pady=(4, 16))
        pw_entry.bind("<Return>", lambda _e: _try_unlock())
        gate.after(60, pw_entry.focus_set)
        self.wait_window(gate)
        if unlocked[0]:
            self.deiconify()
            self.focus_force()
            return
        # Locking preserves _allow_background_handover (bridge_stopped_by_user remains "0") so 24h sync stays active
        self._on_close()

    def _open_folders_dialog(self) -> None:
        WatchFoldersDialog(self, self.db, self._trigger_sync_async)

    def _open_save_link_dialog(self) -> None:
        SaveLinkDialog(self, self.db, self._on_link_saved)

    def _open_edit_summary_dialog(self) -> None:
        if not self._selected_item:
            return
        EditSummaryDialog(self, self.db, self._selected_item, self._on_summary_edited)

    def _on_summary_edited(
        self,
        edited_key: tuple[bool, int],
        *,
        popup_section: str | None = "Summary",
        item_title: str = "",
    ) -> None:
        self._refresh_categories()
        self._run_search(force=True)
        iid = f"{'L' if edited_key[0] else 'D'}_{edited_key[1]}"
        resolved_title = item_title
        if iid in self._results_by_iid:
            self.tree.selection_set(iid)
            self.tree.focus(iid)
            item = self._results_by_iid[iid]
            resolved_title = resolved_title or _display_title(item)
            self._display_item(item)
        self.status_label.configure(text="Updated item and search index.")
        if popup_section:
            self._show_saved_popup(popup_section, resolved_title or "Item")

    def _open_share_dialog(self) -> None:
        ShareSetupDialog(self, self.db, self.share_port, self._share_token)

    def set_remote_tunnel_enabled(self, enabled: bool) -> None:
        if not enabled:
            if self.tunnel_manager is not None:
                self.tunnel_manager.stop()
                self.tunnel_manager = None
            if hasattr(self, "share_server"):
                self.share_server.tunnel_manager = None
            return
        if self.tunnel_manager is None:
            self.tunnel_manager = TunnelManager(
                self.share_port,
                self._share_token,
                on_url_ready=lambda url: self.db.set_setting("remote_tunnel_url", url),
                on_status_change=lambda msg: self._safe_ui_call(lambda m=msg: self.status_label.configure(text=m)),
            )
        else:
            self.tunnel_manager.local_port = self.share_port
        if hasattr(self, "share_server"):
            self.share_server.tunnel_manager = self.tunnel_manager
        self.tunnel_manager.start()

    def restart_share_server(self, *, lan_enabled: bool) -> None:
        if hasattr(self, "share_server"):
            self.share_server.stop()
        self.share_server = ShareServerManager(
            self.db,
            port=DEFAULT_SHARE_PORT,
            lan_enabled=lan_enabled,
            auth_token=self._share_token,
            on_saved=lambda title: self._safe_ui_call(lambda t=title: self._on_link_saved(f"Captured: '{t}'")),
            tunnel_manager=self.tunnel_manager,
        )
        self._share_running = self.share_server.start()
        self.share_port = self.share_server.port
        if self.tunnel_manager is not None:
            self.tunnel_manager.local_port = self.share_port
        self._refresh_categories()

    def _on_link_saved(self, status_msg: str) -> None:
        self._refresh_categories()
        self._run_search(force=True)
        self.status_label.configure(text=status_msg)

    def _refresh_categories(self) -> None:
        self._dashboard_dirty = True
        doc_count, link_count, cats = self.db.get_stats()
        values = ["Category: All", *(f"Category: {c}" for c in cats)]
        self.cat_menu.configure(values=values)
        if self.cat_var.get() not in values:
            self.cat_var.set("Category: All")
        if "Documents" in self._nav_count_labels:
            self._nav_count_labels["Documents"].configure(text=str(doc_count))
        if "Reels & Links" in self._nav_count_labels:
            self._nav_count_labels["Reels & Links"].configure(text=str(link_count))
        folders = len(self.db.get_watch_folders())
        share_info = (
            f" · Sharing on (port {self.share_port})"
            if getattr(self, "_share_running", False)
            else ""
        )
        self.status_label.configure(
            text=f"RecallDesk · {doc_count} docs · {link_count} links · {folders} watched locations{share_info}"
        )
        if getattr(self, "_source_filter", "") == "Dashboard":
            self._render_dashboard(force=True)

    def _trigger_sync_async(self) -> None:
        threading.Thread(target=self._run_sync_worker, daemon=True).start()

    def _safe_ui_call(self, fn) -> None:
        if self._stop_event.is_set():
            return
        try:
            self.after(0, fn)
        except Exception:
            pass

    def _run_sync_worker(self) -> None:
        if not self._sync_lock.acquire(blocking=False):
            return
        try:
            stats = sync_database(
                self.db,
                cloud_inbox_dir=resolve_cloud_inbox_dir(self.db),
                on_progress=lambda msg: self._safe_ui_call(lambda m=msg: self.status_label.configure(text=m)),
            )
            self._safe_ui_call(lambda: self._on_sync_complete(stats))
            if should_run_auto_backup(self.db):
                try:
                    bk = create_cloud_backup(self.db)
                    self._safe_ui_call(
                        lambda name=bk.archive_path.name: self.status_label.configure(
                            text=f"Synced & backed up to Google Drive ({name})"
                        )
                    )
                except Exception:
                    pass
        finally:
            self._sync_lock.release()

    def _trigger_cloud_backup_async(self) -> None:
        def worker() -> None:
            try:
                res = create_cloud_backup(self.db)
                self._safe_ui_call(
                    lambda r=res: self.status_label.configure(
                        text=f"Google Drive backup saved ({r.archive_path.name})"
                    )
                )
            except Exception as exc:
                self._safe_ui_call(
                    lambda msg=str(exc): self.status_label.configure(text=f"Cloud backup skipped: {msg}")
                )

        threading.Thread(target=worker, daemon=True).start()

    def _poll_cloud_inbox_once(self) -> None:
        if not self._sync_lock.acquire(blocking=False):
            return
        try:
            imported, _errs = import_cloud_inbox(self.db)
        finally:
            self._sync_lock.release()
        if imported > 0:
            self._safe_ui_call(
                lambda n=imported: self._on_link_saved(f"Imported {n} item(s) from Google Drive Inbox.")
            )

    def _on_sync_complete(self, stats) -> None:
        self._refresh_categories()
        if stats.added_or_updated > 0 or stats.removed > 0 or stats.links_imported > 0:
            self._run_search(force=True)
            self.status_label.configure(
                text=f"Synced: +{stats.added_or_updated} docs, +{stats.links_imported} links, -{stats.removed} removed."
            )

    def _start_watcher_thread(self) -> None:
        def loop() -> None:
            ticks = 0
            ticks_per_full_sync = max(1, self.POLL_INTERVAL_SECONDS // self.CLOUD_POLL_INTERVAL_SECONDS)
            while not self._stop_event.wait(self.CLOUD_POLL_INTERVAL_SECONDS):
                ticks += 1
                if ticks % ticks_per_full_sync == 0:
                    self._run_sync_worker()
                else:
                    self._poll_cloud_inbox_once()

        threading.Thread(target=loop, daemon=True).start()

    def _save_live_dev_state(self) -> None:
        if not self._live_dev or not self._dev_state_path:
            return
        try:
            sel = self.tree.selection()
            payload = {
                "geometry": self.geometry(),
                "source_filter": self._source_filter,
                "search_query": self.search_var.get(),
                "ext_group": self.ext_var.get(),
                "category": self.cat_var.get(),
                "selected_iid": sel[0] if sel else "",
            }
            self._dev_state_path.write_text(json.dumps(payload), encoding="utf-8")
        except Exception:
            pass

    def _restore_live_dev_state(self) -> None:
        self._pending_dev_iid = ""
        if not self._live_dev:
            return
        state: dict = {}
        if self._dev_state_path and self._dev_state_path.exists():
            try:
                state = json.loads(self._dev_state_path.read_text(encoding="utf-8"))
            except Exception:
                state = {}
        geom = state.get("geometry")
        if geom:
            try:
                self.geometry(geom)
            except Exception:
                pass
        else:
            # First live dev launch: snap to right half of display for side-by-side coding
            try:
                scale = float(self._get_window_scaling()) or 1.0
            except Exception:
                scale = 1.0
            sw = int(self.winfo_screenwidth() / scale)
            sh = int(self.winfo_screenheight() / scale)
            half_w = max(720, sw // 2 - 12)
            right_x = max(0, sw - half_w - 8)
            self.geometry(f"{half_w}x{max(620, sh - 72)}+{right_x}+12")

        src = state.get("source_filter")
        if src and src in self._nav_buttons:
            self._source_filter = src
            self._highlight_nav(src)
        if state.get("search_query"):
            self.search_var.set(state["search_query"])
            self.clear_btn.pack(side="left", padx=(0, 4), before=self.count_pill)
        if state.get("ext_group") and state["ext_group"] in self.ext_menu.cget("values"):
            self.ext_var.set(state["ext_group"])
        if state.get("category") and state["category"] in self.cat_menu.cget("values"):
            self.cat_var.set(state["category"])
        self._pending_dev_iid = state.get("selected_iid", "")

    def _restore_live_dev_selection(self) -> None:
        iid = getattr(self, "_pending_dev_iid", "")
        if iid and self.tree.exists(iid):
            self.tree.selection_set(iid)
            self.tree.focus(iid)
            self.tree.see(iid)
            item = self._results_by_iid.get(iid)
            if item is not None:
                self._display_item(item)
        self._pending_dev_iid = ""

    def _poll_live_dev_signal(self) -> None:
        if self._stop_event.is_set() or not self._live_dev:
            return
        if self._dev_signal_path and self._dev_signal_path.exists():
            try:
                self._dev_signal_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._on_close()
            return
        self.after(180, self._poll_live_dev_signal)

    def _on_close(self) -> None:
        self._save_live_dev_state()
        self._flush_note_autosave()
        self._dismiss_saved_popup()
        if hasattr(self, "tree"):
            self.tree._hide_tooltip()
        self._stop_event.set()
        for aid in (
            self._search_after_id,
            self._sidebar_anim_id,
            self._desc_save_after_id,
            self._topic_reflow_id,
            self._resp_after_id,
            self._init_sync_after_id,
            self._dash_filter_after_id,
        ):
            if aid is not None:
                try:
                    self.after_cancel(aid)
                except Exception:
                    pass
        if getattr(self, "tunnel_manager", None) is not None:
            self.tunnel_manager.stop()
        if hasattr(self, "share_server"):
            self.share_server.stop()
        should_spawn_bg = (
            getattr(self, "_allow_background_handover", False)
            and not self._live_dev
            and self.db.get_setting("bridge_stopped_by_user", "0") != "1"
            and self.db.get_setting("remote_tunnel_enabled", "1") != "0"
        )
        db_path = self.db.db_path
        self.destroy()
        if should_spawn_bg:
            try:
                from doc_finder.app import spawn_bridge_daemon

                spawn_bridge_daemon(db_path, delay_seconds=0.5)
            except Exception:
                pass
