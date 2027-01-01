"""
ui/widgets.py — Shared reusable widget helpers for Étoffe Laundry UI
"""
import threading
import tkinter as tk
from tkinter import ttk
from ui.theme import COLORS, FONTS


# ── Button factory ─────────────────────────────────────────────────────────────

def make_btn(parent, text, command, style="primary", width=None, **kw):
    """
    Create a flat-styled tk.Button.
    style: 'primary' | 'success' | 'danger' | 'edit' | 'neutral' | 'warning'
    """
    cfg = {
        "primary": (COLORS["btn_primary"],  COLORS["btn_primary_fg"],  COLORS["btn_primary_border"]),
        "success": (COLORS["btn_success"],  COLORS["btn_success_fg"],  COLORS["btn_success_border"]),
        "danger":  (COLORS["btn_danger"],   COLORS["btn_danger_fg"],   COLORS["btn_danger_border"]),
        "edit":    (COLORS["btn_edit"],     COLORS["btn_edit_fg"],     COLORS["btn_edit_border"]),
        "neutral": (COLORS["btn_neutral"],  COLORS["btn_neutral_fg"],  COLORS["btn_neutral_border"]),
        "warning": (COLORS["btn_neutral"],  COLORS["warning_fg"],      COLORS["warning_fg"]),
    }
    bg, fg, border = cfg.get(style, cfg["neutral"])
    kw.setdefault("font", FONTS["bold"])
    kw.setdefault("padx", 14)
    kw.setdefault("pady", 7)

    btn = tk.Button(
        parent, text=text, command=command,
        bg=bg, fg=fg,
        activebackground=border, activeforeground=COLORS["btn_primary_fg"] if style == "primary" else "#FFFFFF",
        relief="flat", bd=0, cursor="hand2",
        highlightthickness=1,
        highlightbackground=border,
        highlightcolor=border,
        **kw
    )
    if width:
        btn.config(width=width)

    # Hover effect
    def _enter(e):
        if style == "primary":
            btn.config(bg=COLORS["accent_dark"], fg="#FFFFFF")
        elif style == "neutral":
            btn.config(bg=COLORS["card_bg2"], fg=COLORS["text"])
        else:
            btn.config(bg=border, fg="#FFFFFF")

    def _leave(e):
        btn.config(bg=bg, fg=fg)

    btn.bind("<Enter>", _enter)
    btn.bind("<Leave>", _leave)
    return btn


def _tint(hex_color: str, amount: int) -> str:
    """Lighten a hex color by `amount`."""
    hex_color = hex_color.lstrip("#")
    r, g, b = (int(hex_color[i:i+2], 16) for i in (0, 2, 4))
    r, g, b = min(255, r+amount), min(255, g+amount), min(255, b+amount)
    return f"#{r:02x}{g:02x}{b:02x}"


# ── Entry / Label helpers ──────────────────────────────────────────────────────

def make_entry(parent, textvariable=None, width=20, **kw):
    kw.setdefault("font", FONTS["default"])
    e = tk.Entry(
        parent,
        textvariable=textvariable,
        width=width,
        bg=COLORS["input_bg"],
        fg=COLORS["input_fg"],
        insertbackground=COLORS["text"],
        relief="flat",
        highlightthickness=1,
        highlightbackground=COLORS["border"],
        highlightcolor=COLORS["accent"],
        **kw
    )
    return e


def _validate_digits_only(action, inserted):
    """Allow only ASCII digits (0-9) on user inserts; allow deletes and programmatic sets."""
    if action != "1":
        return True
    return len(inserted) > 0 and all("0" <= ch <= "9" for ch in inserted)


def is_digits_only(value: str) -> bool:
    """Return True if value is non-empty and contains only ASCII digits (0-9)."""
    return bool(value) and all("0" <= ch <= "9" for ch in value)


def make_phone_entry(parent, textvariable=None, width=20, **kw):
    """Create a styled Entry that only allows numeric digits (0-9) to be typed or inserted."""
    entry = make_entry(parent, textvariable=textvariable, width=width, **kw)
    vcmd = (entry.register(_validate_digits_only), "%d", "%S")
    entry.config(validate="key", validatecommand=vcmd)
    return entry


def make_label(parent, text="", style="default", **kw):
    font_map = {
        "default":  FONTS["default"],
        "bold":     FONTS["bold"],
        "title":    FONTS["title"],
        "large":    FONTS["large"],
        "small":    FONTS["small"],
        "dim":      FONTS["small"],
        "header":   FONTS["header"],
    }
    fg_map = {
        "default": COLORS["text"],
        "bold":    COLORS["text"],
        "title":   COLORS["accent"],
        "large":   COLORS["text"],
        "small":   COLORS["text"],
        "dim":     COLORS["text_dim"],
        "header":  COLORS["accent"],
    }
    kw.setdefault("bg", COLORS["card_bg"])
    return tk.Label(
        parent, text=text,
        font=font_map.get(style, FONTS["default"]),
        fg=fg_map.get(style, COLORS["text"]),
        **kw
    )


# ── Section header bar ─────────────────────────────────────────────────────────

def section_header(parent, title, bg=None):
    bg = bg or COLORS["card_bg"]
    bar = tk.Frame(parent, bg=bg)
    bar.pack(fill="x", pady=(0, 10))

    tk.Label(bar, text=title, bg=bg, fg=COLORS["text"],
             font=FONTS["title"]).pack(side="left", padx=20, pady=12)

    tk.Frame(bar, bg=COLORS["border"], height=1).pack(
        side="bottom", fill="x", padx=20
    )
    return bar


# ── Card frame ─────────────────────────────────────────────────────────────────

def card(parent, padx=16, pady=12, bg=None, **kw):
    bg = bg or COLORS["card_bg"]
    f = tk.Frame(parent, bg=bg, padx=padx, pady=pady, highlightthickness=1,
                 highlightbackground=COLORS["border"], relief="flat", **kw)
    return f


# ── Scrollable frame ──────────────────────────────────────────────────────────

class ScrollableFrame(tk.Frame):
    """A tk.Frame with vertical scrollbar."""

    def __init__(self, parent, bg=None, **kw):
        bg = bg or COLORS["bg"]
        super().__init__(parent, bg=bg, **kw)

        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0)
        self.vscroll = ttk.Scrollbar(
            self, orient="vertical", command=self.canvas.yview
        )
        self.inner = tk.Frame(self.canvas, bg=bg)

        self.canvas.configure(yscrollcommand=self.vscroll.set)
        self.vscroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

        self._win = self.canvas.create_window(
            (0, 0), window=self.inner, anchor="nw"
        )
        self.inner.bind("<Configure>", self._on_inner_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<Enter>", lambda e: self.canvas.bind_all(
            "<MouseWheel>", self._on_mousewheel
        ))
        self.canvas.bind("<Leave>", lambda e: self.canvas.unbind_all("<MouseWheel>"))

    def _on_inner_configure(self, event):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas_configure(self, event):
        self.canvas.itemconfig(self._win, width=event.width)

    def _on_mousewheel(self, event):
        try:
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except tk.TclError:
            pass


def center_window(win, default_w=None, default_h=None, min_w=400, min_h=300):
    """
    Safely centers a window within the usable work area (screen minus taskbar)
    so footer buttons are never hidden behind the Windows taskbar.
    - Uses the Windows Work Area via SystemParametersInfoW on Windows; falls
      back to screen dimensions minus a safe margin on other platforms.
    - Clamps width & height to the usable work area.
    - Positions x >= 10 and y >= 10 so title bars are always reachable.
    """
    win.update_idletasks()

    # --- Determine usable work area ----------------------------------------
    try:
        import ctypes
        from ctypes import wintypes
        rect = wintypes.RECT()
        # SPI_GETWORKAREA = 0x0030
        ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
        wa_left   = rect.left
        wa_top    = rect.top
        wa_right  = rect.right
        wa_bottom = rect.bottom
    except Exception:
        # Fallback for non-Windows: leave a generous margin for taskbar/docks
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        wa_left, wa_top, wa_right, wa_bottom = 10, 10, sw - 10, sh - 60

    wa_w = wa_right  - wa_left
    wa_h = wa_bottom - wa_top

    # Allow a small inner margin so the window never sits flush against edges
    max_w = max(min_w, wa_w - 20)
    max_h = max(min_h, wa_h - 20)

    w = default_w if default_w else win.winfo_width()
    h = default_h if default_h else win.winfo_height()

    if w <= 1:
        w = win.winfo_reqwidth()
    if h <= 1:
        h = win.winfo_reqheight()

    w = min(max(w, min_w), max_w)
    h = min(max(h, min_h), max_h)

    # Center within work area
    x = wa_left + max(10, (wa_w - w) // 2)
    y = wa_top  + max(10, (wa_h - h) // 2)

    win.geometry(f"{w}x{h}+{x}+{y}")


# ── Treeview builder ──────────────────────────────────────────────────────────

def build_tree(parent, columns, headings, col_widths, height=15, show_scrollbar=True):
    """
    Create a styled ttk.Treeview with optional scrollbar.
    Returns (frame, tree).
    """
    frame = tk.Frame(parent, bg=COLORS["bg"])

    tree = ttk.Treeview(frame, columns=columns, show="headings",
                        height=height, selectmode="browse")
    # Row alternating — clean white / subtle warm cream for crisp readability
    tree.tag_configure("odd",  background=COLORS["table_row"],  foreground=COLORS["text"])
    tree.tag_configure("even", background=COLORS["table_alt"],  foreground=COLORS["text"])

    for col, heading, width in zip(columns, headings, col_widths):
        tree.heading(col, text=heading, anchor="w")
        tree.column(col, width=width, minwidth=40, anchor="w")

    if show_scrollbar:
        sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")

    tree.pack(side="left", fill="both", expand=True)
    return frame, tree


def populate_tree(tree, rows, columns):
    """Clear and re-populate a Treeview."""
    tree.delete(*tree.get_children())
    for i, row in enumerate(rows):
        tag = "even" if i % 2 == 0 else "odd"
        values = [row.get(c, "") for c in columns]
        tree.insert("", "end", iid=str(row.get(columns[0], i)),
                    values=values, tags=(tag,))


# ── Tooltip ───────────────────────────────────────────────────────────────────

class Tooltip:
    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self._tip = None
        widget.bind("<Enter>", self.show)
        widget.bind("<Leave>", self.hide)

    def show(self, event=None):
        x, y, _, _ = self.widget.bbox("insert")
        x += self.widget.winfo_rootx() + 25
        y += self.widget.winfo_rooty() + 25
        self._tip = tk.Toplevel(self.widget)
        self._tip.wm_overrideredirect(True)
        self._tip.wm_geometry(f"+{x}+{y}")
        tk.Label(self._tip, text=self.text, bg=COLORS["card_bg2"], fg=COLORS["text"],
                 font=FONTS["small"], relief="solid", bd=1, highlightthickness=0).pack()

    def hide(self, event=None):
        if self._tip:
            self._tip.destroy()
            self._tip = None


# ── Non-blocking background task helper ───────────────────────────────────────

def _resolve_scheduler(parent):
    """Return a live Tk widget that can safely schedule callbacks via .after()."""
    if parent is not None:
        try:
            if hasattr(parent, "winfo_exists") and parent.winfo_exists():
                return parent.winfo_toplevel()
        except Exception:
            pass
    root = getattr(tk, "_default_root", None)
    if root is not None:
        try:
            if root.winfo_exists():
                return root
        except Exception:
            pass
    return None


def _create_busy_dialog(parent, text: str):
    """Create a lightweight non-blocking progress dialog (no grab_set)."""
    scheduler = _resolve_scheduler(parent)
    if scheduler is None:
        return None
    try:
        win = tk.Toplevel(scheduler)
        win.title("Please Wait")
        win.resizable(False, False)
        win.configure(bg=COLORS["card_bg"])
        try:
            win.transient(scheduler)
        except Exception:
            pass

        body = tk.Frame(win, bg=COLORS["card_bg"], padx=22, pady=16)
        body.pack(fill="both", expand=True)

        lbl = tk.Label(
            body, text=text, bg=COLORS["card_bg"],
            fg=COLORS["text"], font=FONTS["bold"], anchor="w", justify="left",
        )
        lbl.pack(fill="x", pady=(0, 10))

        pbar = ttk.Progressbar(body, mode="indeterminate", length=280)
        pbar.pack(fill="x")
        pbar.start(12)

        center_window(win, default_w=340, default_h=105, min_w=300, min_h=95)
        win.update_idletasks()
        return win
    except Exception:
        return None


def run_async(parent, task_fn, on_success=None, on_error=None, busy_text: str | None = None):
    """
    Execute task_fn() on a daemon thread without freezing the Tkinter UI thread.

    Callbacks (on_success(result) / on_error(exc)) are always marshaled back
    onto the main Tk event loop via .after(0, ...). Uses the root window as the
    scheduler fallback so closing a child Toplevel mid-task does not drop errors
    or callbacks.
    """
    scheduler = _resolve_scheduler(parent)
    busy_win = _create_busy_dialog(scheduler, busy_text) if busy_text else None

    def _close_busy():
        if busy_win is not None:
            try:
                if busy_win.winfo_exists():
                    busy_win.destroy()
            except Exception:
                pass

    def _dispatch(fn, arg):
        target = _resolve_scheduler(scheduler)
        if target is None:
            return

        def _finish():
            _close_busy()
            if fn is not None:
                fn(arg)

        try:
            target.after(0, _finish)
        except Exception:
            pass

    def _worker():
        try:
            result = task_fn()
        except Exception as exc:
            _dispatch(on_error, exc)
        else:
            _dispatch(on_success, result)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    return t
