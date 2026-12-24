"""Visual UI/UX customization model, presets, and SQLite persistence for RecallDesk."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

from doc_finder.database import DocumentDatabase

DESIGN_SETTING_KEY = "custom_ui_design_v1"


@dataclass
class DesignConfig:
    """User-customizable colors, typography, and layout parameters."""

    # Font & radius
    font_family: str = "Auto (Figtree / Segoe UI)"
    corner_radius: int = 10

    # Typographic sizes (logical px)
    title_size: int = 20
    subhead_size: int = 18
    body_size: int = 16
    ui_size: int = 14
    caption_size: int = 12
    table_row_size: int = 13
    table_head_size: int = 11
    table_row_height: int = 44
    transcript_size: int = 14

    # Layout widths & visibility
    sidebar_width: int = 220
    inspector_width: int = 300
    show_thumbnail: bool = True
    transcript_mode: str = "auto"  # "auto", "always", "hide"

    # Light mode colors
    light_bg: str = "#FFFFFF"
    light_panel: str = "#F3F5F9"
    light_surface: str = "#FFFFFF"
    light_text: str = "#131A2A"
    light_muted: str = "#556077"
    light_border: str = "#D8DEEA"
    light_selected: str = "#DBE6FF"
    light_accent_text: str = "#1D4CC0"

    # Dark mode colors (Dark Navy Slate elevation)
    dark_bg: str = "#0B1120"
    dark_panel: str = "#111827"
    dark_surface: str = "#1E293B"
    dark_text: str = "#EEF2FA"
    dark_muted: str = "#94A3B8"
    dark_border: str = "#1F283B"
    dark_selected: str = "#1E3A5F"
    dark_accent_text: str = "#60A5FA"

    # Primary brand button
    primary_color: str = "#2563EB"
    primary_hover: str = "#1D4ED8"

    def to_theme_dict(self) -> dict[str, Any]:
        return {
            "bg": (self.light_bg, self.dark_bg),
            "panel": (self.light_panel, self.dark_panel),
            "surface": (self.light_surface, self.dark_surface),
            "text": (self.light_text, self.dark_text),
            "muted": (self.light_muted, self.dark_muted),
            "border": (self.light_border, self.dark_border),
            "selected": (self.light_selected, self.dark_selected),
            "accent_text": (self.light_accent_text, self.dark_accent_text),
            "primary": self.primary_color,
            "primary_hover": self.primary_hover,
        }

    def to_tree_palettes(self) -> dict[str, dict[str, str]]:
        return {
            "Dark": {
                "tree_bg": self.dark_bg,
                "tree_alt": _blend_hex(self.dark_bg, self.dark_panel, 0.45),
                "tree_hover": _blend_hex(self.dark_bg, self.dark_surface, 0.55),
                "tree_head": self.dark_panel,
                "tree_fg": self.dark_text,
                "tree_muted": self.dark_muted,
                "tree_sel": self.dark_selected,
                "tree_sel_fg": self.dark_text,
                "tree_divider": _blend_hex(self.dark_bg, "#FFFFFF", 0.06),
                "tree_border": self.dark_border,
                "pill_bg": self.dark_surface,
                "pill_fg": self.dark_accent_text,
                "accent": self.primary_color,
            },
            "Light": {
                "tree_bg": self.light_bg,
                "tree_alt": _blend_hex(self.light_bg, self.light_panel, 0.55),
                "tree_hover": _blend_hex(self.light_bg, self.light_selected, 0.40),
                "tree_head": self.light_panel,
                "tree_fg": self.light_text,
                "tree_muted": self.light_muted,
                "tree_sel": self.light_selected,
                "tree_sel_fg": self.light_text,
                "tree_divider": _blend_hex(self.light_bg, "#0F172A", 0.07),
                "tree_border": self.light_border,
                "pill_bg": self.light_panel,
                "pill_fg": self.light_accent_text,
                "accent": self.primary_color,
            },
        }


def _blend_hex(hex_a: str, hex_b: str, weight_b: float) -> str:
    try:
        a = hex_a.lstrip("#")
        b = hex_b.lstrip("#")
        ra, ga, ba = int(a[0:2], 16), int(a[2:4], 16), int(a[4:6], 16)
        rb, gb, bb = int(b[0:2], 16), int(b[2:4], 16), int(b[4:6], 16)
        r = int(ra + (rb - ra) * weight_b)
        g = int(ga + (gb - ga) * weight_b)
        bl = int(ba + (bb - ba) * weight_b)
        return f"#{r:02X}{g:02X}{bl:02X}"
    except Exception:
        return hex_a


THEME_PRESETS: dict[str, dict[str, str]] = {
    "RecallDesk Blue (Default)": {
        "light_bg": "#FFFFFF",
        "light_panel": "#F3F5F9",
        "light_surface": "#FFFFFF",
        "light_text": "#131A2A",
        "light_muted": "#556077",
        "light_border": "#D8DEEA",
        "light_selected": "#DBE6FF",
        "light_accent_text": "#1D4CC0",
        "dark_bg": "#0B1120",
        "dark_panel": "#111827",
        "dark_surface": "#1E293B",
        "dark_text": "#EEF2FA",
        "dark_muted": "#94A3B8",
        "dark_border": "#1F283B",
        "dark_selected": "#1E3A5F",
        "dark_accent_text": "#60A5FA",
        "primary_color": "#2563EB",
        "primary_hover": "#1D4ED8",
    },
    "Emerald Minimal": {
        "light_bg": "#FFFFFF",
        "light_panel": "#F2F7F5",
        "light_surface": "#FFFFFF",
        "light_text": "#0F241D",
        "light_muted": "#4B695E",
        "light_border": "#D2E2DC",
        "light_selected": "#D1FAE5",
        "light_accent_text": "#047857",
        "dark_bg": "#0B1613",
        "dark_panel": "#11211D",
        "dark_surface": "#162B25",
        "dark_text": "#ECFDF5",
        "dark_muted": "#9BB8AE",
        "dark_border": "#244037",
        "dark_selected": "#144336",
        "dark_accent_text": "#6EE7B7",
        "primary_color": "#059669",
        "primary_hover": "#047857",
    },
    "Royal Violet": {
        "light_bg": "#FFFFFF",
        "light_panel": "#F5F3FA",
        "light_surface": "#FFFFFF",
        "light_text": "#1B152A",
        "light_muted": "#62587A",
        "light_border": "#DFD9EC",
        "light_selected": "#EDE9FE",
        "light_accent_text": "#5B21B6",
        "dark_bg": "#110F1D",
        "dark_panel": "#181529",
        "dark_surface": "#211D36",
        "dark_text": "#F3F0FA",
        "dark_muted": "#ACA4C4",
        "dark_border": "#332C4D",
        "dark_selected": "#2E2354",
        "dark_accent_text": "#C4B5FD",
        "primary_color": "#6D28D9",
        "primary_hover": "#5B21B6",
    },
    "Warm Editorial": {
        "light_bg": "#FCFBF7",
        "light_panel": "#F4F1EA",
        "light_surface": "#FFFFFF",
        "light_text": "#1F1D18",
        "light_muted": "#6B6559",
        "light_border": "#E2DDD2",
        "light_selected": "#FDE68A",
        "light_accent_text": "#92400E",
        "dark_bg": "#161411",
        "dark_panel": "#1F1C17",
        "dark_surface": "#28241E",
        "dark_text": "#F7F4EC",
        "dark_muted": "#B5AEA0",
        "dark_border": "#3A342B",
        "dark_selected": "#423319",
        "dark_accent_text": "#FCD34D",
        "primary_color": "#D97706",
        "primary_hover": "#B45309",
    },
    "Graphite Neutral": {
        "light_bg": "#FFFFFF",
        "light_panel": "#F4F4F5",
        "light_surface": "#FFFFFF",
        "light_text": "#18181B",
        "light_muted": "#52525B",
        "light_border": "#E4E4E7",
        "light_selected": "#E4E4E7",
        "light_accent_text": "#18181B",
        "dark_bg": "#111113",
        "dark_panel": "#18181B",
        "dark_surface": "#222226",
        "dark_text": "#FAFAFA",
        "dark_muted": "#A1A1AA",
        "dark_border": "#2E2E34",
        "dark_selected": "#2E2E36",
        "dark_accent_text": "#E4E4E7",
        "primary_color": "#2563EB",
        "primary_hover": "#1D4ED8",
    },
}


def apply_preset(cfg: DesignConfig, preset_name: str) -> DesignConfig:
    """Return a copy of cfg with colors updated from the named preset."""
    preset = THEME_PRESETS.get(preset_name)
    data = asdict(cfg)
    if preset:
        data.update(preset)
    return DesignConfig(**data)


def load_design_config(db: DocumentDatabase) -> DesignConfig:
    """Load saved custom UI configuration from SQLite, safely falling back to defaults."""
    raw = db.get_setting(DESIGN_SETTING_KEY, "")
    if not raw:
        return DesignConfig()
    try:
        parsed = json.loads(raw)
    except Exception:
        return DesignConfig()
    if not isinstance(parsed, dict):
        return DesignConfig()

    base = asdict(DesignConfig())
    for key, default_val in list(base.items()):
        if key not in parsed:
            continue
        val = parsed[key]
        if isinstance(default_val, bool):
            base[key] = bool(val)
        elif isinstance(default_val, int):
            try:
                base[key] = int(val)
            except (TypeError, ValueError):
                pass
        elif isinstance(default_val, str) and isinstance(val, str):
            base[key] = val
    return DesignConfig(**base)


def save_design_config(db: DocumentDatabase, cfg: DesignConfig) -> None:
    db.set_setting(DESIGN_SETTING_KEY, json.dumps(asdict(cfg)))


def reset_design_config(db: DocumentDatabase) -> DesignConfig:
    default = DesignConfig()
    save_design_config(db, default)
    return default
