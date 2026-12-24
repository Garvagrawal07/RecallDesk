"""Cross-platform user data, asset, and default watch directory resolution."""

from __future__ import annotations

import ctypes
import os
import string
import sys
from pathlib import Path


APP_NAME = "RecallDesk"


def get_bundle_root() -> Path:
    """Return PyInstaller _MEIPASS root when frozen, else repository root."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parents[2]


def get_assets_dir() -> Path:
    return get_bundle_root() / "assets"


def get_user_data_dir() -> Path:
    """Return writable per-user data directory (preserving existing dev ./data if present)."""
    if not getattr(sys, "frozen", False):
        dev_data = Path(__file__).resolve().parents[2] / "data"
        if (dev_data / "doc_finder.db").exists():
            return dev_data

    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    xdg = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return xdg / APP_NAME


def get_default_db_path() -> Path:
    return get_user_data_dir() / "recalldesk.db" if not (get_user_data_dir() / "doc_finder.db").exists() else (get_user_data_dir() / "doc_finder.db")


def get_default_link_inbox_dir() -> Path:
    return get_user_data_dir() / "inbox_links"


def _detect_cloud_sync_root() -> Path | None:
    """Return synced cloud folder root (Google Drive / OneDrive) if mounted."""
    candidates: list[Path] = []
    if os.name == "nt":
        candidates.append(Path(r"G:\My Drive"))
        for env_key in ("OneDriveConsumer", "OneDrive", "OneDriveCommercial"):
            val = os.environ.get(env_key)
            if val:
                candidates.append(Path(val))
        candidates.append(Path.home() / "OneDrive")
    else:
        cloud_storage = Path.home() / "Library" / "CloudStorage"
        if cloud_storage.exists():
            for child in sorted(cloud_storage.iterdir()):
                if child.is_dir() and ("GoogleDrive" in child.name or "OneDrive" in child.name):
                    my_drive = child / "My Drive"
                    candidates.append(my_drive if my_drive.exists() else child)
        candidates.append(Path.home() / "Google Drive")
        candidates.append(Path.home() / "OneDrive")

    for root in candidates:
        try:
            if root.exists() and root.is_dir():
                return root
        except OSError:
            continue
    return None


def get_default_cloud_inbox_dir() -> Path | None:
    """Return synced cloud folder (Google Drive / OneDrive) inbox path if a sync drive exists."""
    root = _detect_cloud_sync_root()
    return (root / "RecallDesk Inbox") if root is not None else None


def get_default_cloud_backup_dir() -> Path | None:
    """Return synced cloud folder (Google Drive / OneDrive) backup directory if mounted."""
    root = _detect_cloud_sync_root()
    return (root / "RecallDesk Backups") if root is not None else None


def get_default_mobile_notes_dir() -> Path:
    """Return user-visible folder where plain-text mobile shares are saved as .md notes."""
    docs = Path.home() / "Documents"
    base = docs if docs.exists() else get_user_data_dir()
    return base / "RecallDesk Mobile Notes"


def get_default_watch_folders() -> list[str]:
    """Return standard user document folders that actually exist on this machine."""
    candidates = [
        Path.home() / "Downloads",
        Path.home() / "Documents",
    ]
    return [str(p) for p in candidates if p.exists()]


def get_available_drives() -> list[tuple[str, str]]:
    """Return accessible storage drives as (root_path, display_label) pairs."""
    if os.name != "nt":
        return [("/", "Computer Root")]

    drives: list[str] = []
    if hasattr(os, "listdrives"):
        try:
            drives = list(os.listdrives())
        except OSError:
            drives = []
    if not drives:
        for letter in string.ascii_uppercase:
            candidate = f"{letter}:\\"
            if Path(candidate).exists():
                drives.append(candidate)

    kernel32 = getattr(ctypes, "windll", None)
    kernel32 = kernel32.kernel32 if kernel32 is not None else None
    results: list[tuple[str, str]] = []
    for root in drives:
        if not Path(root).exists():
            continue
        label = "Drive"
        if kernel32 is not None:
            try:
                # 2=Removable, 3=Fixed, 4=Remote; skip CD-ROM (5), RAMDisk (6), Unknown (0/1)
                dtype = int(kernel32.GetDriveTypeW(root))
                if dtype not in (2, 3, 4):
                    continue
                buf = ctypes.create_unicode_buffer(261)
                ok = kernel32.GetVolumeInformationW(root, buf, 261, None, None, None, None, 0)
                if ok and buf.value.strip():
                    label = buf.value.strip()
                elif dtype == 2:
                    label = "Removable Drive"
                elif dtype == 4:
                    label = "Network Drive"
                else:
                    label = "Local Disk"
            except Exception:
                label = "Local Disk"
        results.append((root, label))
    return results
