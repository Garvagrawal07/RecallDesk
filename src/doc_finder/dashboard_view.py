"""High-DPI Canvas-rendered Fortune 500 Executive Portfolio Dashboard for RecallDesk."""

from __future__ import annotations

import math
import tkinter as tk
from tkinter import font as tkfont
from typing import Callable

import customtkinter as ctk

from doc_finder.categorizer import CATEGORY_ACCENTS


_MONOGRAMS: dict[str, str] = {
    "CA Final": "CA",
    "CFA & Investing": "CF",
    "Work & Client Ops": "WK",
    "Career & Resumes": "CR",
    "Tech, AI & Dev": "AI",
    "Lifestyle & Personal": "LF",
    "Saved Media": "SM",
    "General Documents": "GD",
}

_FORMAT_COLORS: dict[str, tuple[str, str]] = {
    "PDF": ("#EF4444", "PDF"),
    "Docs & Notes": ("#3B82F6", "DOC"),
    "YouTube": ("#F43F5E", "YT"),
    "Instagram": ("#D946EF", "IG"),
    "LinkedIn": ("#0EA5E9", "LI"),
    "Web": ("#10B981", "WEB"),
}


def _mix_hex(hex_fg: str, hex_bg: str, alpha: float) -> str:
    """Blend foreground hex color over background hex for subtle enterprise tints."""
    fg = hex_fg.lstrip("#")
    bg = hex_bg.lstrip("#")
    if len(fg) != 6 or len(bg) != 6:
        return hex_fg
    r1, g1, b1 = int(fg[0:2], 16), int(fg[2:4], 16), int(fg[4:6], 16)
    r2, g2, b2 = int(bg[0:2], 16), int(bg[2:4], 16), int(bg[4:6], 16)
    r = int(round(r1 * alpha + r2 * (1.0 - alpha)))
    g = int(round(g1 * alpha + g2 * (1.0 - alpha)))
    b = int(round(b1 * alpha + b2 * (1.0 - alpha)))
    return f"#{max(0, min(255, r)):02X}{max(0, min(255, g)):02X}{max(0, min(255, b)):02X}"


def _truncate_px(text: str, font_obj: tkfont.Font, max_px: int) -> str:
    if max_px <= 16:
        return ""
    if font_obj.measure(text) <= max_px:
        return text
    ell = "…"
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font_obj.measure(text[:mid] + ell) <= max_px:
            lo = mid
        else:
            hi = mid - 1
    return (text[:lo].rstrip() + ell) if lo > 0 else ell


class ExecutiveDashboardCanvas(ctk.CTkFrame):
    """Single-canvas Fortune 500 Dashboard with zero widget churn and instant hover/click."""

    CONTENT_FONT_PX = 13

    def __init__(
        self,
        master,
        *,
        font_family: str,
        theme_mode: str,
        palette: dict[str, str | tuple[str, str]],
        on_select_category: Callable[[str], None],
        on_select_nav: Callable[[str], None],
        on_select_format: Callable[[str], None],
    ) -> None:
        super().__init__(master, fg_color="transparent", corner_radius=0, border_width=0)
        self._font_family = font_family
        self._theme_mode = theme_mode
        self._palette = palette
        self.content_font_size = self.CONTENT_FONT_PX
        self._body_font_px = -self.CONTENT_FONT_PX
        self._on_select_category = on_select_category
        self._on_select_nav = on_select_nav
        self._on_select_format = on_select_format

        self._data: dict = {
            "summary": {"total": 0, "docs": 0, "links": 0, "categories": 0, "needs_note": 0},
            "source_mix": {},
            "categories": [],
        }
        self._hit_regions: list[tuple[float, float, float, float, str, str, str]] = []
        self._hovered_key: str = ""
        self._content_h: int = 600
        self._redraw_after: str | None = None

        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self.canvas = tk.Canvas(
            self,
            highlightthickness=0,
            bd=0,
            bg=self._c("bg", "#F4F6FA", "#0B1120"),
        )
        self.canvas.grid(row=0, column=0, sticky="nsew")

        self.vbar = ctk.CTkScrollbar(self, command=self.canvas.yview)
        self.vbar.grid(row=0, column=1, sticky="ns", padx=(4, 0))
        self.canvas.configure(yscrollcommand=self.vbar.set)

        self.canvas.bind("<Configure>", self._on_configure)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", self._on_leave)
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)

    def set_theme(
        self,
        *,
        font_family: str,
        theme_mode: str,
        palette: dict[str, str | tuple[str, str]],
    ) -> None:
        self._font_family = font_family
        self._theme_mode = theme_mode
        self._palette = palette
        self._hovered_key = ""
        self.canvas.configure(bg=self._c("bg", "#F4F6FA", "#0B1120"))
        self.redraw()

    def set_data(self, data: dict) -> None:
        self._data = data
        self._hovered_key = ""
        self.canvas.yview_moveto(0.0)
        self.redraw()

    def _c(self, key: str, fallback_light: str, fallback_dark: str) -> str:
        idx = 1 if self._theme_mode == "Dark" else 0
        val = self._palette.get(key)
        if isinstance(val, tuple) and len(val) == 2:
            return str(val[idx])
        if isinstance(val, str) and val.startswith("#"):
            return val
        return fallback_dark if self._theme_mode == "Dark" else fallback_light

    def _on_configure(self, _event=None) -> None:
        if self._redraw_after is not None:
            try:
                self.after_cancel(self._redraw_after)
            except Exception:
                pass
        self._redraw_after = self.after(12, self.redraw)

    def _on_mousewheel(self, event) -> None:
        if self._content_h <= self.canvas.winfo_height():
            return
        delta = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(delta * 2, "units")

    def _on_motion(self, event) -> None:
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        hit_key = ""
        for x0, y0, x1, y1, _kind, _payload, rkey in reversed(self._hit_regions):
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                hit_key = rkey
                break
        if hit_key != self._hovered_key:
            self._hovered_key = hit_key
            self.canvas.configure(cursor="hand2" if hit_key else "")
            self.redraw()

    def _on_leave(self, _event=None) -> None:
        if self._hovered_key:
            self._hovered_key = ""
            self.canvas.configure(cursor="")
            self.redraw()

    def _on_click(self, event) -> None:
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        for x0, y0, x1, y1, kind, payload, _rkey in reversed(self._hit_regions):
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                if kind == "cat":
                    self._on_select_category(payload)
                elif kind == "nav":
                    self._on_select_nav(payload)
                elif kind == "fmt":
                    self._on_select_format(payload)
                return

    def _rounded_rect(
        self,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        radius: float,
        *,
        fill: str,
        outline: str = "",
        width: float = 1.0,
    ) -> None:
        ix0, iy0 = int(round(x0)), int(round(y0))
        ix1, iy1 = max(ix0 + 1, int(round(x1))), max(iy0 + 1, int(round(y1)))
        r = max(0.0, min(float(radius), (ix1 - ix0) / 2.0, (iy1 - iy0) / 2.0))
        if r < 1.5:
            self.canvas.create_rectangle(
                ix0,
                iy0,
                ix1,
                iy1,
                fill=fill,
                outline=outline if outline else fill,
                width=width if outline else 0,
            )
            return

        # True circular-arc polygon with smooth=False keeps horizontal/vertical edges razor-sharp
        steps = 6
        pts: list[float] = []
        corners = (
            (ix1 - r, iy0 + r, -math.pi / 2.0, 0.0),          # top-right
            (ix1 - r, iy1 - r, 0.0, math.pi / 2.0),           # bottom-right
            (ix0 + r, iy1 - r, math.pi / 2.0, math.pi),       # bottom-left
            (ix0 + r, iy0 + r, math.pi, 1.5 * math.pi),       # top-left
        )
        for cx, cy, a0, a1 in corners:
            for k in range(steps + 1):
                ang = a0 + (a1 - a0) * (k / steps)
                pts.append(cx + r * math.cos(ang))
                pts.append(cy + r * math.sin(ang))

        self.canvas.create_polygon(
            pts,
            smooth=False,
            fill=fill,
            outline=outline if outline else "",
            width=width if outline else 0,
        )

    def redraw(self) -> None:
        self._redraw_after = None
        w = self.canvas.winfo_width()
        if w < 220:
            return

        is_dark = self._theme_mode == "Dark"
        bg = self._c("bg", "#F4F6FA", "#0B1120")
        card = self._c("panel", "#FFFFFF", "#111827")
        card_hover = _mix_hex("#3B82F6", card, 0.08 if is_dark else 0.05)
        surf = self._c("surface", "#EEF2F7", "#1E293B")
        border = self._c("border", "#E2E8F0", "#1F2937")
        text_col = self._c("text", "#0F172A", "#F1F5F9")
        muted = self._c("muted", "#64748B", "#94A3B8")
        primary = self._c("primary", "#2563EB", "#3B82F6")
        accent_txt = self._c("accent_text", "#1D4ED8", "#60A5FA")

        self.canvas.configure(bg=bg)
        self.canvas.delete("all")
        self._hit_regions.clear()

        try:
            scale = float(self._get_widget_scaling()) or 1.0
        except Exception:
            scale = 1.0

        def s(logical_px: float) -> float:
            return logical_px * scale

        def px(logical_px: int) -> int:
            return -max(8, int(round(logical_px * scale)))

        pad_x = s(14)
        avail_w = max(s(300), w - pad_x * 2)
        ff = self._font_family

        self._body_font_px = px(self.CONTENT_FONT_PX)
        f_eyebrow = tkfont.Font(family=ff, size=px(11), weight="bold")
        f_kpi = tkfont.Font(family=ff, size=px(26), weight="bold")
        f_section = tkfont.Font(family=ff, size=px(self.CONTENT_FONT_PX), weight="bold")
        f_card_title = tkfont.Font(family=ff, size=px(15), weight="bold")
        f_card_num = tkfont.Font(family=ff, size=px(20), weight="bold")
        f_body = tkfont.Font(family=ff, size=self._body_font_px)
        f_body_b = tkfont.Font(family=ff, size=self._body_font_px, weight="bold")
        f_cap = tkfont.Font(family=ff, size=px(12))
        f_mono = tkfont.Font(family="Consolas" if tk.TkVersion else ff, size=px(10), weight="bold")

        data = self._data or {}
        summary = data.get("summary") or {}
        categories: list[dict] = list(data.get("categories") or [])
        source_mix: dict[str, int] = dict(data.get("source_mix") or {})

        total = int(summary.get("total", 0))
        docs_n = int(summary.get("docs", 0))
        links_n = int(summary.get("links", 0))
        cats_n = int(summary.get("categories", 0))
        needs_note = int(summary.get("needs_note", 0))
        denom = max(1, total)

        y = s(10)

        # ══ ROW 1: 4 EXECUTIVE KPI TILES ═══════════════════════════════════════
        kpi_gap = s(14)
        kpi_w = (avail_w - kpi_gap * 3) / 4.0
        kpi_h = s(116)
        docs_pct = round((docs_n / denom) * 100) if total else 0
        links_pct = (100 - docs_pct) if total else 0
        ann_pct = round(((total - needs_note) / denom) * 100) if total else 100

        kpis = [
            ("TOTAL LIBRARY", f"{total:,}", f"{cats_n} organized categories", "100% indexed", primary, "All Sources", "kpi_all"),
            ("DOCUMENTS & PDFS", f"{docs_n:,}", "PDFs, Word, Excel & notes", f"{docs_pct}% of library", "#3B82F6", "Documents", "kpi_docs"),
            ("SAVED LINKS & MEDIA", f"{links_n:,}", "YouTube, Instagram, LinkedIn, Web", f"{links_pct}% of library", "#6366F1", "Reels & Links", "kpi_links"),
            ("NEEDS A NOTE", f"{needs_note:,}", "Unannotated items ready to tag", f"{ann_pct}% annotated", "#F59E0B" if needs_note else "#10B981", "Needs a note", "kpi_note"),
        ]
        for idx, (eyebrow, big_val, sub, pill_txt, accent, nav_target, rkey) in enumerate(kpis):
            x0 = pad_x + idx * (kpi_w + kpi_gap)
            x1 = x0 + kpi_w
            is_hov = self._hovered_key == rkey
            self._rounded_rect(
                x0, y, x1, y + kpi_h, s(12),
                fill=card_hover if is_hov else card,
                outline=accent if is_hov else border,
                width=1.3 if is_hov else 1.0,
            )
            self.canvas.create_text(x0 + s(18), y + s(22), text=eyebrow, anchor="w", fill=muted, font=f_eyebrow)
            # Subtle pill top-right with safe clearance from eyebrow
            pw = max(s(66), f_cap.measure(pill_txt) + s(18))
            eyebrow_end = x0 + s(18) + f_eyebrow.measure(eyebrow)
            if x1 - s(16) - pw > eyebrow_end + s(10):
                pill_bg = _mix_hex(accent, card, 0.16 if is_dark else 0.12)
                self._rounded_rect(x1 - s(16) - pw, y + s(11), x1 - s(16), y + s(33), s(6), fill=pill_bg)
                self.canvas.create_text(x1 - s(16) - pw / 2, y + s(22), text=pill_txt, anchor="center", fill=accent, font=f_cap)

            self.canvas.create_text(x0 + s(18), y + s(58), text=big_val, anchor="w", fill=text_col, font=f_kpi)
            self.canvas.create_text(x0 + s(18), y + s(92), text=_truncate_px(sub, f_cap, int(kpi_w - s(36))), anchor="w", fill=muted, font=f_cap)
            self._hit_regions.append((x0, y, x1, y + kpi_h, "nav", nav_target, rkey))

        y += kpi_h + s(20)

        # ══ ROW 2: ANALYTICS BENTO SPLIT (DONUT ALLOCATION + SOURCE MIX) ═════════
        bento_gap = s(16)
        left_bw = round((avail_w - bento_gap) * 0.60)
        right_bw = avail_w - bento_gap - left_bw
        bento_h = s(248)

        # Left Bento Card: Category Allocation Donut + Ranked Distribution
        lx0, lx1 = float(pad_x), float(pad_x + left_bw)
        self._rounded_rect(lx0, y, lx1, y + bento_h, s(12), fill=card, outline=border)
        self.canvas.create_text(lx0 + s(18), y + s(22), text="PORTFOLIO ALLOCATION", anchor="w", fill=muted, font=f_eyebrow)
        self.canvas.create_text(lx1 - s(18), y + s(22), text="Click any category to explore", anchor="e", fill=muted, font=f_cap)

        donut_cx = lx0 + s(86)
        donut_cy = y + s(138)
        donut_r = s(60)
        hole_r = s(38)
        if total > 0 and categories:
            start_ang = 90.0
            for cat_info in categories:
                cnt = int(cat_info["total"])
                if cnt <= 0:
                    continue
                extent = -(cnt / denom) * 360.0
                cname = cat_info["category"]
                caccent = CATEGORY_ACCENTS.get(cname, primary)
                is_cat_hov = self._hovered_key == f"cat_{cname}" or self._hovered_key == f"leg_{cname}"
                rad = donut_r + (s(3) if is_cat_hov else 0)
                if abs(extent) >= 359.5:
                    self.canvas.create_oval(
                        donut_cx - rad, donut_cy - rad, donut_cx + rad, donut_cy + rad,
                        fill=caccent, outline=card, width=2,
                    )
                else:
                    self.canvas.create_arc(
                        donut_cx - rad, donut_cy - rad, donut_cx + rad, donut_cy + rad,
                        start=start_ang, extent=extent,
                        fill=caccent, outline=card, width=2, style="pieslice",
                    )
                start_ang += extent
        else:
            self.canvas.create_oval(
                donut_cx - donut_r, donut_cy - donut_r, donut_cx + donut_r, donut_cy + donut_r,
                fill=surf, outline="",
            )
        self.canvas.create_oval(
            donut_cx - hole_r, donut_cy - hole_r, donut_cx + hole_r, donut_cy + hole_r,
            fill=card, outline="",
        )
        self.canvas.create_text(donut_cx, donut_cy - s(10), text=f"{total}", anchor="center", fill=text_col, font=f_card_num)
        self.canvas.create_text(donut_cx, donut_cy + s(14), text="ITEMS", anchor="center", fill=muted, font=f_eyebrow)

        # Ranked horizontal legend next to donut with non-overlapping measured columns
        leg_x0 = lx0 + s(172)
        leg_x1 = lx1 - s(18)
        top_cats = categories[:6]
        max_cat_w = max([s(110), *(f_body_b.measure(c["category"]) for c in top_cats)])
        count_col_w = max([s(58), *(f_cap.measure(f"{int(c['total'])}  (100%)") for c in top_cats)])
        avail_for_cat = max(s(100), (leg_x1 - leg_x0) - count_col_w - s(92))
        cat_label_w = min(max_cat_w, avail_for_cat)
        bx0 = leg_x0 + s(16) + cat_label_w + s(14)
        bx1 = leg_x1 - count_col_w - s(14)

        ly = y + s(54)
        for cat_info in top_cats:
            cname = cat_info["category"]
            cnt = int(cat_info["total"])
            pct = round((cnt / denom) * 100) if total else 0
            caccent = CATEGORY_ACCENTS.get(cname, primary)
            rkey = f"leg_{cname}"
            is_hov = self._hovered_key in (rkey, f"cat_{cname}")
            if is_hov:
                self._rounded_rect(leg_x0 - s(8), ly - s(4), leg_x1 + s(6), ly + s(24), s(6), fill=surf)
            self.canvas.create_oval(leg_x0, ly + s(6), leg_x0 + s(8), ly + s(14), fill=caccent, outline="")
            self.canvas.create_text(
                leg_x0 + s(16), ly + s(10),
                text=_truncate_px(cname, f_body, int(cat_label_w + s(2))),
                anchor="w", fill=text_col, font=f_body_b if is_hov else f_body,
            )
            if bx1 > bx0 + s(24):
                self._rounded_rect(bx0, ly + s(7), bx1, ly + s(13), s(3), fill=surf)
                fill_w = max(s(6), (cnt / denom) * (bx1 - bx0))
                self._rounded_rect(bx0, ly + s(7), bx0 + fill_w, ly + s(13), s(3), fill=caccent)
            self.canvas.create_text(leg_x1, ly + s(10), text=f"{cnt}  ({pct}%)", anchor="e", fill=muted, font=f_cap)
            self._hit_regions.append((leg_x0 - s(8), ly - s(4), leg_x1 + s(6), ly + s(24), "cat", cname, rkey))
            ly += s(30)

        # Right Bento Card: Format & Source Mix with measured label width
        rx0, rx1 = lx1 + bento_gap, float(pad_x + avail_w)
        self._rounded_rect(rx0, y, rx1, y + bento_h, s(12), fill=card, outline=border)
        self.canvas.create_text(rx0 + s(18), y + s(22), text="SOURCE & FORMAT MIX", anchor="w", fill=muted, font=f_eyebrow)
        self.canvas.create_text(rx1 - s(18), y + s(22), text="Filter by format", anchor="e", fill=muted, font=f_cap)

        fy = y + s(54)
        mix_items = [
            ("PDF", source_mix.get("PDF", 0)),
            ("Docs & Notes", source_mix.get("Docs & Notes", 0)),
            ("Instagram", source_mix.get("Instagram", 0)),
            ("YouTube", source_mix.get("YouTube", 0)),
            ("Web", source_mix.get("Web", 0)),
            ("LinkedIn", source_mix.get("LinkedIn", 0)),
        ]
        max_mix = max([1, *(c for _, c in mix_items)])
        max_fmt_lbl_w = max(f_body_b.measure(lbl) for lbl, _ in mix_items)
        max_fmt_cnt_w = max(f_body_b.measure(str(cnt)) for _, cnt in mix_items)
        f_lbl_x = rx0 + s(68)
        f_bar_x0 = f_lbl_x + max_fmt_lbl_w + s(16)
        f_bar_x1 = rx1 - s(24) - max_fmt_cnt_w - s(12)
        for label, cnt in mix_items:
            col, badge = _FORMAT_COLORS.get(label, (primary, "ITEM"))
            rkey = f"fmt_{label}"
            is_hov = self._hovered_key == rkey
            if is_hov:
                self._rounded_rect(rx0 + s(10), fy - s(4), rx1 - s(10), fy + s(24), s(6), fill=surf)
            pill_bg = _mix_hex(col, card, 0.20 if is_dark else 0.14)
            self._rounded_rect(rx0 + s(18), fy + s(1), rx0 + s(58), fy + s(19), s(5), fill=pill_bg)
            self.canvas.create_text(rx0 + s(38), fy + s(10), text=badge, anchor="center", fill=col, font=f_mono)
            self.canvas.create_text(f_lbl_x, fy + s(10), text=label, anchor="w", fill=text_col, font=f_body_b if is_hov else f_body)
            if f_bar_x1 > f_bar_x0 + s(20):
                self._rounded_rect(f_bar_x0, fy + s(7), f_bar_x1, fy + s(13), s(3), fill=surf)
                if cnt > 0:
                    fw = max(s(6), (cnt / max_mix) * (f_bar_x1 - f_bar_x0))
                    self._rounded_rect(f_bar_x0, fy + s(7), f_bar_x0 + fw, fy + s(13), s(3), fill=col)
            self.canvas.create_text(rx1 - s(18), fy + s(10), text=f"{cnt}", anchor="e", fill=muted if cnt == 0 else text_col, font=f_body_b)
            self._hit_regions.append((rx0 + s(10), fy - s(4), rx1 - s(10), fy + s(24), "fmt", label, rkey))
            fy += s(30)

        y += bento_h + s(24)

        # ══ ROW 3: CLEAN CATEGORY CARDS GRID (NO SUBCATEGORIES) ════════════════
        self.canvas.create_text(pad_x + s(2), y + s(10), text=f"CATEGORIES ({len(categories)})", anchor="w", fill=muted, font=f_eyebrow)
        self.canvas.create_text(pad_x + avail_w - s(2), y + s(10), text="Select any card to view all documents & links inside", anchor="e", fill=muted, font=f_cap)
        y += s(34)

        if not categories:
            empty_h = s(116)
            self._rounded_rect(pad_x, y, pad_x + avail_w, y + empty_h, s(12), fill=card, outline=border)
            self.canvas.create_text(
                pad_x + avail_w / 2, y + empty_h / 2,
                text="No categories match your current filter. Click 'Re-categorize' or reset filter.",
                anchor="center", fill=muted, font=f_body,
            )
            self._content_h = int(y + empty_h + s(24))
            self.canvas.configure(scrollregion=(0, 0, w, self._content_h))
            return

        cols = 3 if avail_w >= s(880) else (2 if avail_w >= s(540) else 1)
        col_gap = s(16)
        card_w = (avail_w - col_gap * (cols - 1)) / cols
        card_h = s(210)

        for idx, cat_info in enumerate(categories):
            col_i = idx % cols
            row_i = idx // cols
            cx0 = pad_x + col_i * (card_w + col_gap)
            cy0 = y + row_i * (card_h + col_gap)
            cx1 = cx0 + card_w
            cy1 = cy0 + card_h

            cname = cat_info["category"]
            cnt = int(cat_info["total"])
            c_docs = int(cat_info["docs"])
            c_links = int(cat_info["links"])
            c_nn = int(cat_info["needs_note"])
            share_pct = round((cnt / denom) * 100) if total else 0
            accent = CATEGORY_ACCENTS.get(cname, primary)
            rkey = f"cat_{cname}"
            is_hov = self._hovered_key in (rkey, f"leg_{cname}")

            self._rounded_rect(
                cx0, cy0, cx1, cy1, s(12),
                fill=card_hover if is_hov else card,
                outline=accent if is_hov else border,
                width=1.4 if is_hov else 1.0,
            )

            # Top row: monogram icon badge + Category title + bold count
            mono = _MONOGRAMS.get(cname, cname[:2].upper())
            mono_bg = _mix_hex(accent, card, 0.22 if is_dark else 0.14)
            self._rounded_rect(cx0 + s(16), cy0 + s(18), cx0 + s(52), cy0 + s(54), s(8), fill=mono_bg)
            self.canvas.create_text(cx0 + s(34), cy0 + s(36), text=mono, anchor="center", fill=accent, font=f_body_b)

            title_max_px = int(card_w - s(142))
            self.canvas.create_text(
                cx0 + s(62), cy0 + s(27),
                text=_truncate_px(cname, f_card_title, title_max_px),
                anchor="w", fill=text_col, font=f_card_title,
            )
            sub_parts: list[str] = []
            if c_docs:
                sub_parts.append(f"{c_docs} docs")
            if c_links:
                sub_parts.append(f"{c_links} links")
            meta_line = " · ".join(sub_parts) if sub_parts else "0 items"
            if c_nn:
                meta_line += f" · {c_nn} untagged"
            self.canvas.create_text(
                cx0 + s(62), cy0 + s(50),
                text=_truncate_px(meta_line, f_cap, title_max_px),
                anchor="w", fill=muted, font=f_cap,
            )

            self.canvas.create_text(cx1 - s(16), cy0 + s(27), text=f"{cnt}", anchor="e", fill=text_col, font=f_card_num)
            self.canvas.create_text(cx1 - s(16), cy0 + s(50), text=f"{share_pct}%", anchor="e", fill=accent if is_hov else muted, font=f_cap)

            # Sleek 2-tone Docs vs Links proportional bar
            bar_x0, bar_x1 = cx0 + s(16), cx1 - s(16)
            bar_y0, bar_y1 = cy0 + s(74), cy0 + s(80)
            self._rounded_rect(bar_x0, bar_y0, bar_x1, bar_y1, s(3), fill=surf)
            if cnt > 0:
                total_w = max(s(8), (cnt / denom) * (bar_x1 - bar_x0))
                docs_w = total_w * (c_docs / cnt)
                links_w = total_w - docs_w
                if docs_w >= 2:
                    self._rounded_rect(bar_x0, bar_y0, bar_x0 + docs_w, bar_y1, s(3), fill=accent)
                if links_w >= 2:
                    self._rounded_rect(bar_x0 + docs_w, bar_y0, bar_x0 + docs_w + links_w, bar_y1, s(3), fill="#6366F1")

            # Subtle divider + top 2 recent item previews
            self.canvas.create_line(cx0 + s(16), cy0 + s(96), cx1 - s(16), cy0 + s(96), fill=border)

            samples: list[dict] = list(cat_info.get("samples") or [])
            sy = cy0 + s(118)
            if not samples:
                self.canvas.create_text(cx0 + s(16), sy + s(6), text="No items in current scope", anchor="w", fill=muted, font=f_body)
            else:
                for smp in samples[:2]:
                    s_badge = str(smp.get("badge") or "ITEM")[:4]
                    s_title = str(smp.get("title") or "")
                    self._rounded_rect(cx0 + s(16), sy - s(9), cx0 + s(56), sy + s(10), s(4), fill=surf)
                    self.canvas.create_text(cx0 + s(36), sy + s(0.5), text=s_badge, anchor="center", fill=accent_txt, font=f_mono)
                    self.canvas.create_text(
                        cx0 + s(64), sy + s(0.5),
                        text=_truncate_px(s_title, f_body, int(card_w - s(88))),
                        anchor="w", fill=muted if not is_hov else text_col, font=f_body,
                    )
                    sy += s(29)

            if is_hov:
                self.canvas.create_text(cx1 - s(16), cy1 - s(16), text="Open →", anchor="e", fill=accent_txt, font=f_cap)

            self._hit_regions.append((cx0, cy0, cx1, cy1, "cat", cname, rkey))

        rows_total = math.ceil(len(categories) / cols)
        self._content_h = int(y + rows_total * (card_h + col_gap) + s(28))
        self.canvas.configure(scrollregion=(0, 0, w, self._content_h))
