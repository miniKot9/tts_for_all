"""Shared colors and widget styles for the TTS interface."""

import ctypes
from ctypes import wintypes
from tkinter import ttk

import win32con
import win32gui


BG = "#0e1522"
HEADER = "#111b2b"
CARD = "#172235"
FIELD = "#111b2b"
LINE = "#2c3b53"
HOVER = "#30435d"
TEXT = "#eef4fc"
MUTED = "#a6b6cc"
ACCENT = "#7aebca"
ACCENT_HOVER = "#9bf5dd"
DARK_INK = "#112723"
DANGER = "#ff9caa"
WARNING = "#f3cb82"
UI_FONT = "Segoe UI"
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36


def style_caption(window):
    hwnd = win32gui.GetAncestor(window.winfo_id(), win32con.GA_ROOT)
    for attribute, color in ((DWMWA_CAPTION_COLOR, HEADER), (DWMWA_TEXT_COLOR, TEXT)):
        red, green, blue = bytes.fromhex(color[1:])
        value = wintypes.COLORREF(red | green << 8 | blue << 16)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(wintypes.HWND(hwnd), attribute,
                                                  ctypes.byref(value), ctypes.sizeof(value))


def attach_scrollbar(scrollable, scrollbar):
    def update(first, last):
        scrollbar.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            scrollbar.grid_remove()
        else:
            scrollbar.grid()

    scrollable.configure(yscrollcommand=update)


def setup_theme(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    root.option_add("*TCombobox*Listbox.background", FIELD)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", HOVER)
    root.option_add("*TCombobox*Listbox.selectForeground", TEXT)

    style.configure("TFrame", background=BG)
    style.configure("Card.TFrame", background=CARD)
    style.configure("TLabel", background=BG, foreground=TEXT, font=(UI_FONT, 10))
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("Card.TLabel", background=CARD)
    style.configure("CardMuted.TLabel", background=CARD, foreground=MUTED)
    style.configure("Title.TLabel", font=(UI_FONT, 21, "bold"))
    style.configure("CardTitle.TLabel", background=CARD, font=(UI_FONT, 11, "bold"))

    style.configure("TButton", background=CARD, foreground=TEXT, bordercolor=LINE, focuscolor=ACCENT,
                    lightcolor=CARD, darkcolor=CARD, padding=(12, 7), font=(UI_FONT, 10))
    style.map("TButton", background=[("disabled", FIELD), ("pressed", LINE), ("active", HOVER)],
              foreground=[("disabled", MUTED)], bordercolor=[("focus", ACCENT)])
    style.configure("Accent.TButton", background=ACCENT, foreground=DARK_INK, bordercolor=ACCENT,
                    lightcolor=ACCENT, darkcolor=ACCENT, font=(UI_FONT, 10, "bold"))
    style.map("Accent.TButton", background=[("disabled", CARD), ("pressed", ACCENT), ("active", ACCENT_HOVER)],
              foreground=[("disabled", MUTED)], bordercolor=[("disabled", LINE), ("focus", TEXT)])
    style.configure("Compact.TButton", padding=(8, 5))
    style.configure("Danger.TButton", foreground=DANGER, padding=(8, 5))

    for name in ("TEntry", "TCombobox"):
        style.configure(name, fieldbackground=FIELD, background=CARD, foreground=TEXT, arrowcolor=MUTED,
                        bordercolor=LINE, lightcolor=FIELD, darkcolor=FIELD, insertcolor=ACCENT,
                        selectbackground=HOVER, selectforeground=TEXT, padding=(9, 5))
        style.map(name, fieldbackground=[("readonly", FIELD), ("disabled", CARD)],
                  foreground=[("disabled", MUTED)], bordercolor=[("focus", ACCENT)])
    style.configure("TCheckbutton", background=BG, foreground=TEXT, indicatorbackground=FIELD,
                    indicatorforeground=ACCENT, focuscolor=ACCENT)
    style.map("TCheckbutton", background=[("active", BG)],
              indicatorbackground=[("selected", ACCENT)], indicatorforeground=[("selected", DARK_INK)])
    style.configure("Card.TCheckbutton", background=CARD)
    style.map("Card.TCheckbutton", background=[("active", CARD)])
    style.configure("Horizontal.TScale", background=HOVER, troughcolor=FIELD, bordercolor=LINE,
                    lightcolor=HOVER, darkcolor=HOVER)
    style.configure("Vertical.TScrollbar", background=HOVER, troughcolor=FIELD, arrowcolor=MUTED,
                    bordercolor=FIELD, lightcolor=HOVER, darkcolor=HOVER)
    style.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor=CARD,
                    bordercolor=LINE, lightcolor=ACCENT, darkcolor=ACCENT, thickness=7)
    style.configure("Treeview", background=FIELD, fieldbackground=FIELD, foreground=TEXT,
                    bordercolor=LINE, lightcolor=FIELD, darkcolor=FIELD, rowheight=32, font=(UI_FONT, 10))
    style.map("Treeview", background=[("selected", HOVER)], foreground=[("selected", TEXT)])
    style.configure("Treeview.Heading", background=CARD, foreground=MUTED, bordercolor=LINE, relief="flat",
                    lightcolor=CARD, darkcolor=CARD, font=(UI_FONT, 9))
    style.map("Treeview.Heading", background=[("active", CARD)])
