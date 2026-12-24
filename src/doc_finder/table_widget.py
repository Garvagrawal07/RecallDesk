"""Custom virtualized, mouse-resizable table widget for RecallDesk."""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from typing import Any, Callable

import customtkinter as ctk


# Semantic badge colors: (light_bg, light_fg, dark_bg, dark_fg)
_BADGE_TONES: dict[str, tuple[str, str, str, str]] = {
    "MD": ("#E0F2FE", "#0369A1", "#162C46", "#38BDF8"),
    "TXT": ("#E0F2FE", "#0369A1", "#162C46", "#38BDF8"),
    "PDF": ("#FEE2E2", "#B91C1C", "#3B1822", "#F87171"),
    "XLSX": ("#DCFCE7", "#15803D", "#143528", "#4ADE80"),
    "XLSM": ("#DCFCE7", "#15803D", "#143528", "#4ADE80"),
    "CSV": ("#DCFCE7", "#15803D", "#143528", "#4ADE80"),
    "DOCX": ("#DBEAFE", "#1D4ED8", "#172A4D", "#60A5FA"),
    "PPTX": ("#FEF3C7", "#B45309", "#3B2814", "#FBBF24"),
    "EPUB": ("#EDE9FE", "#6D28D9", "#281D45", "#A78BFA"),
    "IG": ("#FCE7F3", "#BE185D", "#3B1730", "#F472B6"),
    "YT": ("#FEE2E2", "#DC2626", "#3D171C", "#F87171"),
    "LI": ("#DBEAFE", "#0A66C2", "#172B47", "#60A5FA"),
    "WEB": ("#CCFBF1", "#0F766E", "#133535", "#2DD4BF"),
}


def _rounded_rect_points(x1: float, y1: float, x2: float, y2: float, r: float) -> list[float]:
    r = max(1.0, min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    return [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]


class RecallTable(ctk.CTkFrame):
    """High-craft virtualized table with mouse-draggable column dividers and pill badges."""

    RESIZE_HANDLE_HALF = 4
    MIN_COL_LOGICAL = 60

    def __init__(
        self,
        master: Any,
        *,
        columns: tuple[str, ...],
        font_family: str = "Segoe UI",
        row_size: int = 13,
        head_size: int = 11,
        row_height: int = 44,
        theme_mode: str = "Dark",
        palette: dict[str, str] | None = None,
    ) -> None:
        super().__init__(master, fg_color="transparent", corner_radius=0)
        self._columns = list(columns)
        self._col_meta: dict[str, dict[str, Any]] = {
            cid: {
                "text": cid.upper(),
                "anchor": "w",
                "command": None,
                "width": 120,
                "minwidth": self.MIN_COL_LOGICAL,
                "stretch": True,
                "weight": 120,
            }
            for cid in columns
        }
        self._col_widths_px: list[int] = [120] * len(columns)
        self._user_resized = False

        self._font_family = font_family
        self._row_size = row_size
        self._head_size = head_size
        self._row_height_logical = row_height
        self._theme_mode = theme_mode
        self._palette = palette or {
            "tree_bg": "#0B1120",
            "tree_alt": "#0E1525",
            "tree_hover": "#162033",
            "tree_head": "#111827",
            "tree_fg": "#EEF2FA",
            "tree_muted": "#94A3B8",
            "tree_sel": "#1E3A5F",
            "tree_sel_fg": "#FFFFFF",
            "tree_divider": "#1A2130",
            "tree_border": "#1F283B",
            "pill_bg": "#1E293B",
            "pill_fg": "#60A5FA",
            "accent": "#2563EB",
        }

        self._order: list[str] = []
        self._rows: dict[str, tuple[str, ...]] = {}
        self._tags: dict[str, tuple[str, ...]] = {}
        self._selected_iid: str | None = None
        self._focus_iid: str | None = None
        self._hover_row: int | None = None
        self._hover_divider: int | None = None
        self._active_divider: int | None = None
        self._drag_start_x = 0
        self._drag_start_widths: list[int] = []

        self._yscrollcommand: Callable[[float, float], None] | None = None
        self._select_callbacks: list[Callable[[Any], None]] = []
        self._double_callbacks: list[Callable[[Any], None]] = []
        self._redraw_job: str | None = None
        self._is_drawing_body = False
        self._last_scrollregion: tuple[int, int, int, int] | None = None
        self._last_yview: tuple[str, str] | None = None

        # Truncation tooltip state
        self._cell_trunc_info: list[tuple[int, int, int, int, str]] = []
        self._tip_after_id: str | None = None
        self._tip_win: tk.Toplevel | None = None
        self._tip_key: tuple[int, int] | None = None

        self._rebuild_fonts()

        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self._header_canvas = tk.Canvas(
            self,
            height=self._header_height_px(),
            highlightthickness=0,
            bd=0,
            bg=self._palette["tree_head"],
        )
        self._header_canvas.grid(row=0, column=0, sticky="ew")

        self._body_canvas = tk.Canvas(
            self,
            highlightthickness=0,
            bd=0,
            bg=self._palette["tree_bg"],
            takefocus=1,
        )
        self._body_canvas.grid(row=1, column=0, sticky="nsew")

        # Header events (sorting + mouse-draggable column resizing)
        self._header_canvas.bind("<Configure>", self._on_canvas_configure)
        self._header_canvas.bind("<Motion>", self._on_header_motion)
        self._header_canvas.bind("<Leave>", self._on_header_leave)
        self._header_canvas.bind("<ButtonPress-1>", self._on_header_press)
        self._header_canvas.bind("<B1-Motion>", self._on_header_drag)
        self._header_canvas.bind("<ButtonRelease-1>", self._on_header_release)

        # Body events (selection, double-click, hover, wheel, keyboard nav)
        self._body_canvas.bind("<Configure>", self._on_canvas_configure)
        self._body_canvas.bind("<Motion>", self._on_body_motion)
        self._body_canvas.bind("<Leave>", self._on_body_leave)
        self._body_canvas.bind("<ButtonPress-1>", self._on_body_click)
        self._body_canvas.bind("<Double-1>", self._on_body_double_click)
        self._body_canvas.bind("<MouseWheel>", self._on_mousewheel)
        self._body_canvas.bind("<Up>", lambda _e: self._move_selection(-1))
        self._body_canvas.bind("<Down>", lambda _e: self._move_selection(1))
        self._body_canvas.bind("<Home>", lambda _e: self._jump_selection(0))
        self._body_canvas.bind("<End>", lambda _e: self._jump_selection(len(self._order) - 1))

    def _scale(self) -> float:
        try:
            return float(self._get_widget_scaling()) or 1.0
        except Exception:
            return 1.0

    def _row_height_px(self) -> int:
        return max(30, int(round(self._row_height_logical * self._scale())))

    def _header_height_px(self) -> int:
        return max(36, int(round(40 * self._scale())))

    def _rebuild_fonts(self) -> None:
        scale = self._scale()
        row_px = -max(7, int(round(self._row_size * scale)))
        head_px = -max(7, int(round(self._head_size * scale)))
        badge_px = -max(7, int(round(max(7, self._row_size - 1) * scale)))
        self._font_head = tkfont.Font(family=self._font_family, size=head_px, weight="bold")
        self._font_title = tkfont.Font(family=self._font_family, size=row_px, weight="bold")
        self._font_body = tkfont.Font(family=self._font_family, size=row_px, weight="normal")
        self._font_badge = tkfont.Font(family="Consolas", size=badge_px, weight="bold")

    # ── Public Treeview-compatible API ──────────────────────────────────────────
    def apply_style(
        self,
        *,
        font_family: str,
        row_size: int,
        head_size: int,
        row_height: int,
        theme_mode: str,
        palette: dict[str, str],
    ) -> None:
        self._font_family = font_family
        self._row_size = row_size
        self._head_size = head_size
        self._row_height_logical = row_height
        self._theme_mode = theme_mode
        self._palette = dict(palette)
        self._rebuild_fonts()
        self._header_canvas.configure(
            height=self._header_height_px(),
            bg=self._palette["tree_head"],
        )
        self._body_canvas.configure(bg=self._palette["tree_bg"])
        self._draw_header()
        self._draw_body()

    def heading(self, col_id: str, **kwargs: Any) -> None:
        meta = self._col_meta.get(col_id)
        if meta is None:
            return
        if "text" in kwargs:
            meta["text"] = str(kwargs["text"])
        if "anchor" in kwargs:
            meta["anchor"] = str(kwargs["anchor"])
        if "command" in kwargs:
            meta["command"] = kwargs["command"]
        self._draw_header()

    def column(self, col_id: str, **kwargs: Any) -> Any:
        meta = self._col_meta.get(col_id)
        if meta is None:
            return None
        if not kwargs:
            idx = self._columns.index(col_id)
            return {"width": self._col_widths_px[idx], **meta}
        if "width" in kwargs:
            meta["width"] = int(kwargs["width"])
            meta["weight"] = int(kwargs["width"])
        if "minwidth" in kwargs:
            meta["minwidth"] = max(self.MIN_COL_LOGICAL, int(kwargs["minwidth"]))
        if "anchor" in kwargs:
            meta["anchor"] = str(kwargs["anchor"])
        if "stretch" in kwargs:
            meta["stretch"] = bool(kwargs["stretch"])
        if not self._user_resized:
            self._recompute_proportional_widths()
        self._schedule_redraw()
        return None

    def tag_configure(self, _tag_name: str, **_kwargs: Any) -> None:
        return None

    def configure(self, **kwargs: Any) -> None:
        if "yscrollcommand" in kwargs:
            self._yscrollcommand = kwargs.pop("yscrollcommand")
            self._body_canvas.configure(yscrollcommand=self._on_body_yscroll)
        if kwargs:
            super().configure(**kwargs)

    def yview(self, *args: Any) -> Any:
        res = self._body_canvas.yview(*args)
        self._draw_body()
        return res

    def bind(self, sequence: str | None = None, command: Callable[[Any], None] | None = None, add: str | bool | None = None) -> Any:
        if sequence == "<<TreeviewSelect>>" and command is not None:
            if not add:
                self._select_callbacks.clear()
            self._select_callbacks.append(command)
            return None
        if sequence == "<Double-1>" and command is not None:
            if not add:
                self._double_callbacks.clear()
            self._double_callbacks.append(command)
            return None
        return super().bind(sequence, command, add)

    def get_children(self) -> tuple[str, ...]:
        return tuple(self._order)

    def exists(self, iid: str) -> bool:
        return iid in self._rows

    def delete(self, *iids: str) -> None:
        if not iids or set(iids) == set(self._order):
            self._order.clear()
            self._rows.clear()
            self._tags.clear()
            self._selected_iid = None
            self._focus_iid = None
        else:
            for iid in iids:
                if iid in self._rows:
                    self._rows.pop(iid, None)
                    self._tags.pop(iid, None)
                    try:
                        self._order.remove(iid)
                    except ValueError:
                        pass
                if self._selected_iid == iid:
                    self._selected_iid = None
                if self._focus_iid == iid:
                    self._focus_iid = None
        self._hover_row = None
        self._schedule_redraw()

    def insert(
        self,
        _parent: str,
        index: int | str,
        *,
        iid: str,
        values: tuple[Any, ...],
        tags: tuple[str, ...] = (),
    ) -> str:
        clean_vals = tuple("" if v is None else str(v) for v in values)
        if iid in self._rows:
            try:
                self._order.remove(iid)
            except ValueError:
                pass
        if index == "end" or not isinstance(index, int):
            self._order.append(iid)
        else:
            self._order.insert(max(0, min(index, len(self._order))), iid)
        self._rows[iid] = clean_vals
        self._tags[iid] = tags
        self._schedule_redraw()
        return iid

    def item(self, iid: str, *, values: tuple[Any, ...] | None = None) -> dict[str, Any] | None:
        if iid not in self._rows:
            return None
        if values is not None:
            self._rows[iid] = tuple("" if v is None else str(v) for v in values)
            self._schedule_redraw()
            return None
        return {"values": self._rows[iid], "tags": self._tags.get(iid, ())}

    def selection(self) -> tuple[str, ...]:
        if self._selected_iid and self._selected_iid in self._rows:
            return (self._selected_iid,)
        return ()

    def selection_set(self, iid: str) -> None:
        if iid in self._rows:
            self._selected_iid = iid
            self._focus_iid = iid
            self._schedule_redraw()

    def focus(self, iid: str | None = None) -> str:
        if iid is not None and iid in self._rows:
            self._focus_iid = iid
        return self._focus_iid or ""

    def see(self, iid: str) -> None:
        if iid not in self._rows:
            return
        idx = self._order.index(iid)
        row_h = self._row_height_px()
        total_h = max(1, len(self._order) * row_h)
        canvas_h = max(1, self._body_canvas.winfo_height())
        if total_h <= canvas_h:
            return
        top_y = self._body_canvas.canvasy(0)
        bot_y = top_y + canvas_h
        row_top = idx * row_h
        row_bot = row_top + row_h
        if row_top < top_y:
            self._body_canvas.yview_moveto(row_top / total_h)
        elif row_bot > bot_y:
            self._body_canvas.yview_moveto(max(0.0, (row_bot - canvas_h) / total_h))
        self._draw_body()

    # ── Layout & Column Width Math ──────────────────────────────────────────────
    def _on_canvas_configure(self, _event=None) -> None:
        if not self._user_resized:
            self._recompute_proportional_widths()
        else:
            self._clamp_widths_to_canvas()
        self._draw_header()
        self._draw_body()

    def _recompute_proportional_widths(self) -> None:
        canvas_w = self._body_canvas.winfo_width()
        scale = self._scale()
        if canvas_w <= 60:
            self._col_widths_px = [max(int(round(self._col_meta[c]["minwidth"] * scale)), int(round(self._col_meta[c]["weight"] * scale))) for c in self._columns]
            return

        fixed_total = 0
        stretch_weights: list[tuple[int, float]] = []
        for idx, cid in enumerate(self._columns):
            meta = self._col_meta[cid]
            base_px = max(int(round(meta["minwidth"] * scale)), int(round(meta["weight"] * scale)))
            if not meta["stretch"]:
                self._col_widths_px[idx] = base_px
                fixed_total += base_px
            else:
                stretch_weights.append((idx, float(meta["weight"])))

        rem = max(0, canvas_w - fixed_total)
        total_sw = sum(w for _, w in stretch_weights) or 1.0
        assigned = 0
        for pos, (idx, w) in enumerate(stretch_weights):
            min_px = int(round(self._col_meta[self._columns[idx]]["minwidth"] * scale))
            if pos == len(stretch_weights) - 1:
                cw = max(min_px, rem - assigned)
            else:
                cw = max(min_px, int(round(rem * (w / total_sw))))
                assigned += cw
            self._col_widths_px[idx] = cw

        # If narrow window leaves less than sum(min_px), trim non-type columns proportionally to fit canvas_w
        excess = sum(self._col_widths_px) - canvas_w
        if excess > 0:
            floor_px = max(36, int(round(48 * scale)))
            for idx in reversed(range(len(self._columns))):
                if excess <= 0:
                    break
                avail = max(0, self._col_widths_px[idx] - floor_px)
                take = min(avail, excess)
                self._col_widths_px[idx] -= take
                excess -= take

    def _clamp_widths_to_canvas(self) -> None:
        canvas_w = self._body_canvas.winfo_width()
        if canvas_w <= 60:
            return
        scale = self._scale()
        mins = [int(round(self._col_meta[c]["minwidth"] * scale)) for c in self._columns]
        for idx, m in enumerate(mins):
            if self._col_widths_px[idx] < m:
                self._col_widths_px[idx] = m
        diff = canvas_w - sum(self._col_widths_px)
        if diff > 0:
            self._col_widths_px[-1] += diff
        elif diff < 0:
            # Trim excess from right-to-left while honoring min widths
            need = -diff
            for idx in range(len(self._col_widths_px) - 1, -1, -1):
                avail = max(0, self._col_widths_px[idx] - mins[idx])
                take = min(avail, need)
                self._col_widths_px[idx] -= take
                need -= take
                if need <= 0:
                    break

    def _column_edges(self) -> list[int]:
        edges = [0]
        x = 0
        for w in self._col_widths_px:
            x += w
            edges.append(x)
        return edges

    # ── Header Drawing & Column Resize Interaction ──────────────────────────────
    def _divider_at_x(self, x: int) -> int | None:
        edges = self._column_edges()
        pad = max(self.RESIZE_HANDLE_HALF, int(round(5 * self._scale())))
        for idx in range(len(self._columns) - 1):
            edge_x = edges[idx + 1]
            if abs(x - edge_x) <= pad:
                return idx
        return None

    def _on_header_motion(self, event) -> None:
        if self._active_divider is not None:
            return
        div = self._divider_at_x(event.x)
        if div != self._hover_divider:
            self._hover_divider = div
            self._header_canvas.configure(cursor="sb_h_double_arrow" if div is not None else "hand2")
            self._draw_header()

    def _on_header_leave(self, _event=None) -> None:
        if self._active_divider is None and self._hover_divider is not None:
            self._hover_divider = None
            self._header_canvas.configure(cursor="")
            self._draw_header()

    def _on_header_press(self, event) -> None:
        div = self._divider_at_x(event.x)
        if div is not None:
            self._active_divider = div
            self._drag_start_x = event.x
            self._drag_start_widths = list(self._col_widths_px)
            self._user_resized = True
            self._draw_header()
            self._draw_body()
            return

        # Clicked inside a column header -> sort
        edges = self._column_edges()
        for idx, cid in enumerate(self._columns):
            if edges[idx] <= event.x < edges[idx + 1]:
                cmd = self._col_meta[cid].get("command")
                if callable(cmd):
                    cmd()
                break

    def _on_header_drag(self, event) -> None:
        if self._active_divider is None:
            return
        idx = self._active_divider
        dx = event.x - self._drag_start_x
        scale = self._scale()
        min_left = int(round(self._col_meta[self._columns[idx]]["minwidth"] * scale))
        min_right = int(round(self._col_meta[self._columns[idx + 1]]["minwidth"] * scale))

        w_left = self._drag_start_widths[idx]
        w_right = self._drag_start_widths[idx + 1]
        pair_total = w_left + w_right

        new_left = max(min_left, min(pair_total - min_right, w_left + dx))
        new_right = pair_total - new_left

        self._col_widths_px[idx] = new_left
        self._col_widths_px[idx + 1] = new_right
        self._draw_header()
        self._draw_body()

    def _on_header_release(self, _event=None) -> None:
        if self._active_divider is not None:
            self._active_divider = None
            self._draw_header()
            self._draw_body()

    def _draw_header(self) -> None:
        c = self._header_canvas
        c.delete("all")
        w = max(c.winfo_width(), sum(self._col_widths_px))
        h = self._header_height_px()
        pal = self._palette
        scale = self._scale()
        pad_x = int(round(14 * scale))

        c.create_rectangle(0, 0, w, h, fill=pal["tree_head"], outline="")
        c.create_line(0, h - 1, w, h - 1, fill=pal["tree_border"], width=1)

        edges = self._column_edges()
        for idx, cid in enumerate(self._columns):
            x1, x2 = edges[idx], edges[idx + 1]
            meta = self._col_meta[cid]
            label = meta["text"].upper()
            avail = max(12, (x2 - x1) - pad_x * 2)
            disp = self._truncate_text(label, self._font_head, avail)
            if meta["anchor"] == "center":
                tx = (x1 + x2) // 2
                anc = "center"
            else:
                tx = x1 + pad_x
                anc = "w"
            c.create_text(
                tx,
                h // 2,
                text=disp,
                font=self._font_head,
                fill=pal["tree_muted"],
                anchor=anc,
            )

            # Vertical resize handle divider on right edge of header
            if idx < len(self._columns) - 1:
                is_active = self._active_divider == idx
                is_hover = self._hover_divider == idx
                div_color = pal["accent"] if (is_active or is_hover) else pal["tree_border"]
                div_w = 2 if (is_active or is_hover) else 1
                pad_v = int(round(7 * scale))
                c.create_line(
                    x2,
                    0 if is_active else pad_v,
                    x2,
                    h if is_active else h - pad_v,
                    fill=div_color,
                    width=div_w,
                )

    # ── Body Drawing, Virtualization & Interaction ──────────────────────────────
    def _schedule_redraw(self) -> None:
        if self._redraw_job is not None:
            return
        self._redraw_job = self.after_idle(self._flush_redraw)

    def _flush_redraw(self) -> None:
        self._redraw_job = None
        self._draw_header()
        self._draw_body()

    def _on_body_yscroll(self, first: str, last: str) -> None:
        if self._yscrollcommand is not None:
            self._yscrollcommand(float(first), float(last))
        cur = (str(first), str(last))
        if cur != self._last_yview:
            self._last_yview = cur
            if not self._is_drawing_body:
                self._draw_body()

    def _on_mousewheel(self, event) -> str:
        delta = -1 * int(event.delta / 120) if event.delta else 0
        if delta == 0:
            delta = -1 if event.delta > 0 else 1
        self._body_canvas.yview_scroll(delta * 2, "units")
        self._hide_tooltip()
        self._draw_body()
        return "break"

    def _on_body_motion(self, event) -> None:
        row_h = self._row_height_px()
        vy = int(self._body_canvas.canvasy(event.y))
        row_idx = vy // row_h
        if row_idx < 0 or row_idx >= len(self._order):
            row_idx = None
        if row_idx != self._hover_row:
            self._hover_row = row_idx
            self._draw_body()

        # Check truncated cell tooltip
        hit_tip: tuple[int, int, str] | None = None
        vx = int(self._body_canvas.canvasx(event.x))
        for r_idx, c_idx, x1, x2, full_txt in self._cell_trunc_info:
            if r_idx == row_idx and x1 <= vx <= x2:
                hit_tip = (r_idx, c_idx, full_txt)
                break
        if hit_tip is None:
            self._hide_tooltip()
        else:
            key = (hit_tip[0], hit_tip[1])
            if key != self._tip_key:
                self._schedule_tooltip(key, hit_tip[2], event.x_root, event.y_root)

    def _on_body_leave(self, _event=None) -> None:
        if self._hover_row is not None:
            self._hover_row = None
            self._draw_body()
        self._hide_tooltip()

    def _on_body_click(self, event) -> None:
        self._body_canvas.focus_set()
        self._hide_tooltip()
        row_h = self._row_height_px()
        vy = int(self._body_canvas.canvasy(event.y))
        row_idx = vy // row_h
        if 0 <= row_idx < len(self._order):
            iid = self._order[row_idx]
            if iid != self._selected_iid:
                self._selected_iid = iid
                self._focus_iid = iid
                self._draw_body()
                self._emit_select(event)
            else:
                self._focus_iid = iid

    def _on_body_double_click(self, event) -> None:
        row_h = self._row_height_px()
        vy = int(self._body_canvas.canvasy(event.y))
        row_idx = vy // row_h
        if 0 <= row_idx < len(self._order):
            iid = self._order[row_idx]
            self._selected_iid = iid
            self._focus_iid = iid
            self._draw_body()
            for cb in list(self._double_callbacks):
                cb(event)

    def _move_selection(self, delta: int) -> str:
        if not self._order:
            return "break"
        if self._selected_iid in self._order:
            idx = self._order.index(self._selected_iid)
            nxt = max(0, min(len(self._order) - 1, idx + delta))
        else:
            nxt = 0
        self._jump_selection(nxt)
        return "break"

    def _jump_selection(self, idx: int) -> str:
        if not self._order:
            return "break"
        idx = max(0, min(len(self._order) - 1, idx))
        iid = self._order[idx]
        self._selected_iid = iid
        self._focus_iid = iid
        self.see(iid)
        self._draw_body()
        self._emit_select(None)
        return "break"

    def _emit_select(self, event: Any) -> None:
        for cb in list(self._select_callbacks):
            cb(event)

    def _truncate_text(self, text: str, fnt: tkfont.Font, max_w: int) -> str:
        if max_w <= 10 or not text:
            return "" if max_w <= 10 else text
        if fnt.measure(text) <= max_w:
            return text
        ellipsis = "…"
        ell_w = fnt.measure(ellipsis)
        if ell_w >= max_w:
            return ellipsis
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if fnt.measure(text[:mid]) + ell_w <= max_w:
                lo = mid
            else:
                hi = mid - 1
        return text[:lo].rstrip() + ellipsis

    def _badge_colors(self, badge: str) -> tuple[str, str]:
        is_dark = self._theme_mode == "Dark"
        tone = _BADGE_TONES.get(badge.upper())
        if tone:
            return (tone[2], tone[3]) if is_dark else (tone[0], tone[1])
        return self._palette["pill_bg"], self._palette["pill_fg"]

    def _draw_body(self) -> None:
        if self._is_drawing_body:
            return
        self._is_drawing_body = True
        try:
            c = self._body_canvas
            c.delete("all")
            self._cell_trunc_info.clear()

            pal = self._palette
            scale = self._scale()
            row_h = self._row_height_px()
            pad_x = int(round(14 * scale))
            canvas_w = max(c.winfo_width(), sum(self._col_widths_px))
            canvas_h = max(1, c.winfo_height())
            total_h = max(canvas_h, len(self._order) * row_h)
            sr = (0, 0, canvas_w, total_h)
            if sr != self._last_scrollregion:
                self._last_scrollregion = sr
                c.configure(scrollregion=sr)

            top_y = c.canvasy(0)
            bot_y = top_y + canvas_h
            first_idx = max(0, int(top_y // row_h) - 1)
            last_idx = min(len(self._order), int(bot_y // row_h) + 2)
            edges = self._column_edges()

            if not self._order:
                c.create_text(
                    canvas_w // 2,
                    min(canvas_h // 2, int(round(120 * scale))),
                    text="No matching documents or links",
                    font=self._font_body,
                    fill=pal["tree_muted"],
                )
                return

            for idx in range(first_idx, last_idx):
                iid = self._order[idx]
                vals = self._rows[iid]
                y1 = idx * row_h
                y2 = y1 + row_h
                ymid = (y1 + y2) // 2

                is_sel = iid == self._selected_iid
                is_hov = idx == self._hover_row and not is_sel
                if is_sel:
                    bg = pal["tree_sel"]
                elif is_hov:
                    bg = pal["tree_hover"]
                else:
                    bg = pal["tree_alt"] if (idx % 2) else pal["tree_bg"]

                c.create_rectangle(0, y1, canvas_w, y2, fill=bg, outline="")
                if is_sel:
                    bar_w = max(3, int(round(3 * scale)))
                    c.create_rectangle(0, y1, bar_w, y2, fill=pal["accent"], outline="")

                for col_idx, cid in enumerate(self._columns):
                    x1, x2 = edges[col_idx], edges[col_idx + 1]
                    cell_val = vals[col_idx] if col_idx < len(vals) else ""
                    if cid == "type":
                        # Uniform centered monospace pill badge (min-width 42px)
                        pill_min = int(round(42 * scale))
                        text_w = self._font_badge.measure(cell_val)
                        pill_w = min(max(pill_min, text_w + int(round(14 * scale))), max(24, (x2 - x1) - int(round(10 * scale))))
                        pill_h = int(round(24 * scale))
                        cx = (x1 + x2) // 2
                        px1 = cx - pill_w // 2
                        px2 = px1 + pill_w
                        py1 = ymid - pill_h // 2
                        py2 = py1 + pill_h
                        p_bg, p_fg = self._badge_colors(cell_val)
                        pts = _rounded_rect_points(px1, py1, px2, py2, int(round(6 * scale)))
                        c.create_polygon(pts, smooth=True, fill=p_bg, outline="")
                        c.create_text(
                            cx,
                            ymid,
                            text=cell_val,
                            font=self._font_badge,
                            fill=p_fg,
                            anchor="center",
                        )
                    else:
                        avail = max(10, (x2 - x1) - pad_x * 2)
                        if cid == "title":
                            fnt = self._font_title
                            fg = pal["tree_sel_fg"] if is_sel else pal["tree_fg"]
                        else:
                            fnt = self._font_body
                            fg = pal["tree_sel_fg"] if is_sel else pal["tree_muted"]

                        disp = self._truncate_text(cell_val, fnt, avail)
                        if disp != cell_val and cell_val:
                            self._cell_trunc_info.append((idx, col_idx, x1, x2, cell_val))
                        c.create_text(
                            x1 + pad_x,
                            ymid,
                            text=disp,
                            font=fnt,
                            fill=fg,
                            anchor="w",
                        )

                # Subtle 1px row divider
                c.create_line(0, y2 - 1, canvas_w, y2 - 1, fill=pal["tree_divider"], width=1)

            # Active column resize vertical guide line across the full table height
            if self._active_divider is not None:
                gx = edges[self._active_divider + 1]
                c.create_line(gx, top_y, gx, bot_y, fill=pal["accent"], width=2)
        finally:
            self._is_drawing_body = False

    # ── Hover Tooltip for Truncated Cells ───────────────────────────────────────
    def _schedule_tooltip(self, key: tuple[int, int], text: str, x_root: int, y_root: int) -> None:
        self._hide_tooltip()
        self._tip_key = key
        self._tip_after_id = self.after(340, lambda: self._show_tooltip(text, x_root, y_root))

    def _show_tooltip(self, text: str, x_root: int, y_root: int) -> None:
        self._tip_after_id = None
        if not self.winfo_exists():
            return
        win = tk.Toplevel(self)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.geometry(f"+{x_root + 12}+{y_root + 18}")
        bg = "#1E293B" if self._theme_mode == "Dark" else "#0F172A"
        lbl = tk.Label(
            win,
            text=text,
            bg=bg,
            fg="#F8FAFC",
            padx=10,
            pady=6,
            justify="left",
            wraplength=420,
            font=(self._font_family, 10),
            relief="solid",
            bd=1,
        )
        lbl.pack()
        self._tip_win = win

    def _hide_tooltip(self) -> None:
        self._tip_key = None
        if self._tip_after_id is not None:
            try:
                self.after_cancel(self._tip_after_id)
            except Exception:
                pass
            self._tip_after_id = None
        if self._tip_win is not None:
            try:
                self._tip_win.destroy()
            except Exception:
                pass
            self._tip_win = None
