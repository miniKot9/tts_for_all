"""Phrase wheel editor and in-game overlays for the Windows desktop app."""

from collections import Counter, OrderedDict
from copy import deepcopy
import json
import math
from pathlib import Path
from queue import Empty, SimpleQueue
import time
import tkinter as tk
from tkinter import filedialog, font, messagebox, simpledialog, ttk

import win32api
import win32con
import win32gui

from game_input import TRIGGER_NAMES, WheelInput
from ui_theme import ACCENT, BG, CARD, DARK_INK, FIELD, HOVER, LINE, MUTED, TEXT, UI_FONT, attach_scrollbar, style_caption
from wheel_art import WheelArt


TRANSPARENT = "#010203"
PANEL = CARD
WHEEL_CELL = "#22354f"
WHEEL_OUTER = "#2e4866"
WHEEL_DRAG = "#3e5c7f"
WHEEL_EMPTY = "#1e2b40"
EMPTY_SECTOR = "Пусто"
WHEEL_CACHE_LIMIT = 12
GROUP_COLORS = (("#17332e", "#6ebca3"), ("#392734", "#d5879a"), ("#383222", "#c7af65"),
                ("#312943", "#ae93d4"), ("#21354a", "#85aedb"), ("#3b2e25", "#d89f7d"))
IMAGE_FILETYPES = [("Изображения", ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp", "*.gif", "*.ico")),
                   ("Все файлы", "*.*")]


def cyclic_delta(start, end, count):
    return (end - start + count / 2) % count - count / 2


class SectorDrag:
    def __init__(self, source, phase, count):
        self.source = source
        self.slot = source
        self.phase = phase
        self.position = float(source)
        self.order = list(range(count))

    def move(self, phase):
        count = len(self.order)
        self.position += cyclic_delta(self.phase, phase, count)
        self.phase = phase
        # A small buffer stops sectors flipping back and forth at a border.
        offset = self.position - self.slot
        if abs(offset) <= 0.56:
            return
        direction = 1 if offset > 0 else -1
        while (self.position - self.slot) * direction > 0.56:
            old = self.slot % count
            self.slot += direction
            new = self.slot % count
            self.order[old], self.order[new] = self.order[new], self.order[old]


def sector_at(dx, dy, sectors, radius):
    distance = math.hypot(dx, dy)
    if not sectors or not radius * 0.22 <= distance <= radius:
        return None
    step = math.tau / len(sectors)
    angle = math.atan2(dy, dx) + math.pi / 2
    index = int((angle + step / 2) % math.tau / step)
    alternate = "outer" in sectors[index] and distance >= radius * 0.62
    return index, "outer" if alternate else "text"


def frame_for_window(hwnd, area="Work"):
    monitor = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
    return win32api.GetMonitorInfo(monitor)[area]


def wheel_size(area):
    left, top, right, bottom = area
    return min(820, int((bottom - top) * 0.82), right - left - 24)


def window_handle(window):
    return win32gui.GetAncestor(window.winfo_id(), win32con.GA_ROOT)


class EditorDialog(simpledialog.Dialog):
    def body(self, parent):
        self.configure(bg=BG)
        parent.configure(bg=BG, padx=10, pady=8)
        self.after_idle(lambda: style_caption(self))

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=(12, 0, 12, 10))
        ttk.Button(buttons, text="Сохранить", style="Accent.TButton", command=self.ok).pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="Отмена", command=self.cancel).pack(side="left")
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)
        buttons.pack(anchor="e")


class WheelDetails(EditorDialog):
    def __init__(self, parent, wheel, wheel_input):
        self.wheel = wheel
        self.wheel_input = wheel_input
        self.trigger = wheel.get("trigger")
        self.capture = None
        super().__init__(parent, "Настройки колеса")

    def body(self, parent):
        super().body(parent)
        ttk.Label(parent, text="Название").pack(anchor="w")
        self.name = ttk.Entry(parent, width=35)
        self.name.insert(0, self.wheel.get("name", ""))
        self.name.pack(fill="x", pady=(0, 8))
        ttk.Label(parent, text="Кнопка удержания").pack(anchor="w")
        self.trigger_button = ttk.Button(parent, command=self._start_capture, style="Compact.TButton")
        self.trigger_button.pack(fill="x", pady=(4, 0))
        self.trigger_button.bind("<FocusOut>", self._stop_capture)
        self.capture_hint = ttk.Label(parent, style="Muted.TLabel", wraplength=315, justify="left")
        self.capture_hint.pack(fill="x", pady=(5, 0))
        self._show_trigger()
        return self.name

    def _show_trigger(self):
        label = TRIGGER_NAMES.get(self.trigger)
        self.trigger_button.config(text=f"{label} · Изменить" if label else "Назначить кнопку")
        self.capture_hint.config(text="Можно назначить клавишу или боковую кнопку мыши.")

    def _start_capture(self):
        if self.capture is not None:
            self._stop_capture()
            return
        if not self.wheel_input.available:
            self.capture_hint.config(text="Не удалось включить захват кнопок.")
            return
        self.trigger_button.focus_set()
        self.capture = self.wheel_input.start_capture(window_handle(self), self._captured)
        self.trigger_button.config(text="Нажми кнопку…")
        self.capture_hint.config(text="Клавиша, Mouse4, Mouse5 или средняя кнопка. Esc — отмена.")

    def _captured(self, capture, trigger):
        if capture is not self.capture:
            return
        if trigger == "key:27":
            self._stop_capture()
        elif trigger not in TRIGGER_NAMES:
            self.capture_hint.config(text="Эту кнопку нельзя назначить. Нажми другую.")
        else:
            self.trigger = trigger
            self._stop_capture()

    def _stop_capture(self, event=None):
        if self.capture is not None:
            self.wheel_input.stop_capture(self.capture)
            self.capture = None
            self._show_trigger()

    def validate(self):
        if not self.name.get().strip():
            self.name.focus_set()
            self.capture_hint.config(text="Введи название колеса.")
            return False
        if self.trigger not in TRIGGER_NAMES:
            if self.capture is None:
                self._start_capture()
            return False
        return True

    def apply(self):
        self.result = {"name": self.name.get().strip(), "trigger": self.trigger}

    def destroy(self):
        self._stop_capture()
        super().destroy()


class SectorDetails(EditorDialog):
    def __init__(self, parent, sector, part, split):
        self.sector = sector
        self.part = part
        self.initial_split = "outer" in sector if split is None else split
        super().__init__(parent, "Фразы сектора")

    def body(self, parent):
        super().body(parent)
        ttk.Label(parent, text="Основная фраза (внутренняя часть при делении)").pack(anchor="w")
        self.inner = ttk.Entry(parent, width=48)
        self.inner.insert(0, self.sector.get("text", ""))
        self.inner.pack(fill="x", pady=(0, 8))
        self.split = tk.BooleanVar(self, self.initial_split)
        ttk.Checkbutton(parent, text="Разделить сектор и добавить внешнюю фразу",
                        variable=self.split, command=self._toggle).pack(anchor="w")
        self.outer = ttk.Entry(parent, width=48)
        self.outer.insert(0, self.sector.get("outer", ""))
        self.outer.pack(fill="x", pady=(4, 0))
        self._toggle()
        return self.outer if self.initial_split and (self.part == "outer" or "outer" not in self.sector) else self.inner

    def _toggle(self):
        self.outer.configure(state="normal" if self.split.get() else "disabled")

    def apply(self):
        self.result = {"text": self.inner.get().strip()}
        if self.split.get():
            self.result["outer"] = self.outer.get().strip()


class WheelView(tk.Canvas):
    def __init__(self, parent, art, overlay=False):
        super().__init__(parent, bg=TRANSPARENT if overlay else FIELD, highlightthickness=0, takefocus=not overlay,
                         width=1, height=1)
        self.overlay = overlay
        self.art = art
        self.background = None
        self.texture = None
        self.background_item = None
        self.label_font = font.Font(self, family=UI_FONT, size=11 if overlay else 9, weight="bold")
        self.sectors = []
        self.cells = {}
        self.labels = {}
        self.bands = {}
        self.polygons = {}
        self.icons = {}
        self.captions = {}
        self.positions = []
        self.targets = []
        self.animation = None
        self.on_settled = None
        self.selection = self.dragging = None
        self.center = (0, 0)
        self.radius = 1
        if not overlay:
            self.bind("<Configure>", self._on_resize)

    def _on_resize(self, event):
        self.render(event.width, event.height)

    def show(self, sectors, background=None, size=None):
        if self.animation is not None:
            self.after_cancel(self.animation)
            self.animation = None
        self.on_settled = None
        self.sectors = list(sectors)
        self.background = background
        self.positions = list(range(len(sectors)))
        self.targets = self.positions.copy()
        self.selection = self.dragging = None
        width, height = size if size is not None else (self.winfo_width(), self.winfo_height())
        self.render(width, height)

    def pick(self, x, y):
        return sector_at(x - self.center[0], y - self.center[1], self.sectors, self.radius)

    def visible_pick(self, x, y):
        selection = self.pick(x, y)
        if selection is None:
            return None
        index, _ = selection
        count = len(self.sectors)
        if count > 1 and abs(cyclic_delta(index, self.phase(x, y), count)) * self.step > self.half_arc:
            return None
        cx, cy = self.center
        if "outer" in self.sectors[index] and .61 < math.hypot(x - cx, y - cy) / self.radius < .63:
            return None
        return selection

    def phase(self, x, y):
        cx, cy = self.center
        return (math.atan2(y - cy, x - cx) + math.pi / 2) / self.step

    def _fit(self, text, width):
        if self.label_font.measure(text) <= width:
            return text
        low, high = 0, len(text)
        while low < high:
            middle = (low + high + 1) // 2
            if self.label_font.measure(text[:middle] + "…") <= width:
                low = middle
            else:
                high = middle - 1
        return text[:low] + "…"

    def _sector_label(self, text, width, thickness):
        fitted = self._fit(text, width)
        if fitted == text or thickness < self.label_font.metrics("linespace") * 2 or width < 40:
            return fitted
        break_at = fitted.rfind(" ")
        if break_at > 0:
            return text[:break_at] + "\n" + self._fit(text[break_at + 1:], width)
        return fitted

    def render(self, width, height):
        self.delete("all")
        self.cells.clear()
        self.labels.clear()
        self.bands.clear()
        self.polygons.clear()
        self.icons.clear()
        self.captions.clear()
        self.texture = self.background_item = None
        footer = 34 if self.overlay else 0
        cx, cy = self.center = (width / 2, (height - footer) / 2)
        self.radius = max(1, min(width - 18, height - footer - 16) / 2)
        if min(width, height) < 50:
            return
        if not self.sectors:
            ring = min(self.radius * .6, 75)
            self.create_oval(cx - ring, cy - ring, cx + ring, cy + ring, outline=LINE, dash=(4, 5), width=2)
            self.create_text(cx, cy, text="Добавь сектор", fill=MUTED, font=(UI_FONT, 10))
            return
        if self.background:
            self.texture = self.art.texture(self.background, self.center, self.radius, self)
        self.step = math.tau / len(self.sectors)
        self.half_arc = self.step / 2 - min(.023, self.step * .12)
        samples = max(3, math.ceil(self.half_arc * 48))
        self.arc = [-self.half_arc + 2 * self.half_arc * point / samples for point in range(samples + 1)]
        for index, sector in enumerate(self.sectors):
            bands = [("text", .22, .61), ("outer", .63, 1)] if "outer" in sector else [("text", .22, 1)]
            for part, inner, outer in bands:
                inner, outer = inner * self.radius, outer * self.radius
                middle = (outer + inner) / 2
                if len(self.sectors) == 1:
                    item = self.create_oval(0, 0, 0, 0, width=outer - inner)
                else:
                    item = self.create_polygon(0, 0, 0, 0, 0, 0, outline="")
                key = index, part
                self.cells[key] = item
                self.bands[key] = inner, outer
                available = min((outer - inner) * 1.4, max(12, middle * min(self.step, 2) - 9))
                phrase = sector[part] or ("" if self.overlay else EMPTY_SECTOR)
                icon_name = sector.get("icons", {}).get(part)
                if icon_name:
                    edge = max(6, int(min(44 if self.overlay else 33, available * (.4 if sector[part] else .8),
                                          (outer - inner) * .55)))
                    icon = self.art.icon(icon_name, edge, self)
                    if icon is not None:
                        self.icons[key] = (self.create_image(0, 0, image=icon, tags="wheel-content"), icon)
                        if sector[part]:
                            available = max(12, available - icon.width() - 6)
                        else:
                            phrase = ""
                if self.texture and (phrase or key in self.icons):
                    self.captions[key] = self.create_rectangle(0, 0, 0, 0, fill=FIELD, outline="", tags="wheel-content")
                    if key in self.icons:
                        self.tag_lower(self.captions[key], self.icons[key][0])
                self.labels[key] = self.create_text(0, 0,
                                                   text=self._sector_label(phrase, available, outer - inner),
                                                   font=self.label_font, justify="center", tags="wheel-content")
            self._place_sector(index)
        if self.texture:
            self.background_item = self.create_image(self.texture.left, self.texture.top, anchor="nw", image=self.texture.photo)
            self._update_texture()
            self.tag_raise("wheel-content")
        if self.overlay:
            self.create_text(cx, cy, text="×", font=(UI_FONT, 23), fill=MUTED)
            self.preview = self.create_text(cx, height - footer / 2, font=self.label_font, fill=TEXT)
        self._paint(self.cells)
        self._raise_dragged()

    def _place_sector(self, index):
        cx, cy = self.center
        angle = -math.pi / 2 + self.positions[index] * self.step
        points = [(math.cos(angle + offset), math.sin(angle + offset)) for offset in self.arc]
        for part in ("text", "outer"):
            key = index, part
            if key not in self.bands:
                continue
            inner, outer = self.bands[key]
            middle = (outer + inner) / 2
            if len(self.sectors) == 1:
                self.coords(self.cells[key], cx - middle, cy - middle, cx + middle, cy + middle)
            else:
                outside = [(cx + outer * x, cy + outer * y) for x, y in points]
                inside = [(cx + inner * x, cy + inner * y) for x, y in reversed(points)]
                polygon = outside + inside
                self.coords(self.cells[key], *(coordinate for point in polygon for coordinate in point))
                if self.texture:
                    self.polygons[key] = polygon
            self._place_content(key, cx + middle * math.cos(angle), cy + middle * math.sin(angle))

    def _place_content(self, key, x, y):
        label = self.labels[key]
        icon_width = 0
        if key in self.icons:
            item, picture = self.icons[key]
            if self.itemcget(label, "text"):
                left, _, right, _ = self.bbox(label)
                icon_width = picture.width() + 5
                self.coords(item, x - (right - left + 5) / 2, y)
            else:
                self.coords(item, x, y)
        self.coords(label, x + icon_width / 2, y)
        if key in self.captions:
            items = (label, self.icons[key][0]) if key in self.icons else (label,)
            left, top, right, bottom = self.bbox(*items)
            self.coords(self.captions[key], left - 3, top - 1, right + 3, bottom + 1)

    def _update_texture(self):
        if self.texture:
            rings = self.bands.values() if len(self.sectors) == 1 else ()
            self.texture.paint(self.polygons.values(), rings)

    def _raise_dragged(self):
        dragged = [(self.dragging, part) for part in ("text", "outer")]
        for key in dragged:
            if key not in self.cells:
                continue
            if self.background_item:
                self.tag_lower(self.cells[key], self.background_item)
                if key in self.captions:
                    self.tag_raise(self.captions[key])
            else:
                self.tag_raise(self.cells[key])
            if key in self.icons:
                self.tag_raise(self.icons[key][0])
            self.tag_raise(self.labels[key])

    def arrange(self, order, drag=None, on_settled=None):
        count = len(order)
        for slot, index in enumerate(order):
            target = drag.position if drag is not None and index == drag.source else slot
            current = self.positions[index]
            self.targets[index] = current + cyclic_delta(current, target, count)
        self.on_settled = on_settled
        if self.animation is None:
            self.animation = self.after(0, self._animate)

    def _animate(self):
        self.animation = None
        moving = False
        changed = False
        for index, target in enumerate(self.targets):
            distance = target - self.positions[index]
            if abs(distance) > .008:
                moving = True
                self.positions[index] += distance * (.5 if index == self.dragging else .31)
            else:
                self.positions[index] = target
            if distance and (index, "text") in self.cells:
                self._place_sector(index)
                changed = True
        if changed:
            self._update_texture()
        if moving:
            self.animation = self.after(16, self._animate)
        elif self.on_settled is not None:
            finish = self.on_settled
            self.on_settled = None
            finish()

    def _paint(self, keys):
        color_attr = "outline" if len(self.sectors) == 1 else "fill"
        for key in keys:
            if key not in self.cells:
                continue
            index, part = key
            phrase = self.sectors[index][part]
            selected = key == self.selection
            color = WHEEL_CELL if part == "text" else WHEEL_OUTER
            if self.overlay and not phrase:
                color = HOVER if selected else WHEEL_EMPTY
            elif selected:
                color = ACCENT
            elif index == self.dragging:
                color = WHEEL_DRAG
            self.itemconfigure(self.cells[key], **{color_attr: color})
            ink = TEXT if phrase else MUTED
            if key in self.captions:
                self.itemconfigure(self.captions[key], fill=DARK_INK if selected else FIELD,
                                   outline=ACCENT if selected else "")
            elif selected:
                ink = DARK_INK
            self.itemconfigure(self.labels[key], fill=ink)
        if self.overlay and self.cells:
            label = self.sectors[self.selection[0]][self.selection[1]] if self.selection else ""
            self.itemconfigure(self.preview, text=self._fit(label, self.winfo_width() * .9))

    def mark(self, selection=None, dragging=None):
        if (selection, dragging) == (self.selection, self.dragging):
            return
        changed = {self.selection, selection}
        for index in (self.dragging, dragging):
            changed.update(((index, "text"), (index, "outer")))
        self.selection, self.dragging = selection, dragging
        self._paint(changed)
        self._raise_dragged()


class WheelEditor:
    def __init__(self, page, save, wheel_input, art):
        self.page = page
        self.save = save
        self.wheel_input = wheel_input
        self.art = art
        self.wheels = []
        self.selected = None
        self.drag_origin = None
        self.drag = None
        self.pending_selection = None
        self.row_press = None
        self.row_dragging = False
        header = ttk.Frame(page)
        header.pack(fill="x", pady=(0, 12))
        ttk.Label(header, text="Колёса фраз", style="Title.TLabel").pack(side="left")
        self.language = ttk.Label(header, style="Muted.TLabel")
        self.language.pack(side="right")

        body = ttk.Frame(page)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        sidebar = ttk.Frame(body, style="Card.TFrame", padding=10)
        sidebar.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        ttk.Button(sidebar, text="Новое колесо", style="Compact.TButton", command=lambda: self._edit_wheel(True)).pack(fill="x")
        choices = ttk.Frame(sidebar, style="Card.TFrame")
        choices.pack(fill="both", expand=True, pady=8)
        choices.columnconfigure(0, weight=1)
        choices.rowconfigure(0, weight=1)
        self.wheel_list = ttk.Treeview(choices, columns=("active",), show=("tree", "headings"), selectmode="browse", height=4)
        self.wheel_list.heading("#0", text="Колесо", anchor="w")
        self.wheel_list.heading("active", text="Вкл")
        self.wheel_list.column("#0", width=132, minwidth=110, stretch=True)
        self.wheel_list.column("active", width=37, minwidth=37, stretch=False, anchor="center")
        self.wheel_list.tag_configure("inactive", foreground=MUTED)
        self.group_swatches = []
        self.group_tags = {}
        for index, (background, accent) in enumerate(GROUP_COLORS):
            self.wheel_list.tag_configure(f"group{index}", background=background)
            swatch = tk.PhotoImage(master=self.wheel_list, width=8, height=14)
            swatch.put(accent, to=(1, 2, 5, 12))
            self.group_swatches.append(swatch)
        scroll = ttk.Scrollbar(choices, orient="vertical", command=self.wheel_list.yview)
        self.wheel_list.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        attach_scrollbar(self.wheel_list, scroll)
        self.wheel_menu = tk.Menu(self.wheel_list, tearoff=False, bg=CARD, fg=TEXT,
                                  activebackground=HOVER, activeforeground=TEXT)
        self.wheel_menu.add_command(label="Настроить колесо…", command=self._edit_wheel)
        self.wheel_menu.add_command(label="Дублировать колесо", command=self._duplicate_wheel)
        self.wheel_menu.add_separator()
        self.wheel_menu.add_command(label="Удалить колесо…", command=self._delete_wheel)
        self.wheel_list.bind("<<TreeviewSelect>>", self._wheel_selected)
        self.wheel_list.bind("<ButtonPress-1>", self._press_wheel_row)
        self.wheel_list.bind("<B1-Motion>", self._drag_wheel_row)
        self.wheel_list.bind("<ButtonRelease-1>", self._drop_wheel_row)
        self.wheel_list.bind("<Escape>", self._cancel_wheel_drag)
        self.wheel_list.bind("<Unmap>", self._cancel_wheel_drag)
        self.wheel_list.bind("<Button-3>", self._show_wheel_menu)
        self.wheel_list.bind("<Shift-F10>", self._keyboard_wheel_menu)
        self.wheel_list.bind("<space>", self._toggle_selected_wheel)
        self.wheel_list.bind("<Double-1>", self._open_wheel_row)

        panel = ttk.Frame(body, style="Card.TFrame", padding=10)
        panel.grid(row=0, column=1, sticky="nsew")
        info = ttk.Frame(panel, style="Card.TFrame")
        info.pack(fill="x", pady=(0, 7))
        self.name = ttk.Label(info, style="CardTitle.TLabel", width=24)
        self.name.pack(side="left", fill="x", expand=True)
        self.trigger = ttk.Label(info, style="CardMuted.TLabel")
        self.trigger.pack(side="right")
        self.view = WheelView(panel, art)
        self.view.pack(fill="both", expand=True)
        self.view.bind("<Motion>", self._hover)
        self.view.bind("<Leave>", self._leave)
        self.view.bind("<ButtonPress-1>", self._begin_drag)
        self.view.bind("<B1-Motion>", self._drag)
        self.view.bind("<ButtonRelease-1>", self._drop)
        self.view.bind("<Escape>", self._cancel_drag)
        self.view.bind("<Unmap>", self._hide_preview)
        self.view.bind("<Button-3>", self._show_menu)
        self.view.bind("<Return>", self._edit_selected)
        for key, direction in (("Left", -1), ("Right", 1)):
            self.view.bind(f"<{key}>", lambda event, step=direction: self._step_sector(step))
            self.view.bind(f"<Alt-{key}>", lambda event, step=direction: self._step_sector(step, swap=True))
        self.view.bind("<Shift-F10>", self._show_keyboard_menu)
        self.context_menu = tk.Menu(self.view, tearoff=False, bg=CARD, fg=TEXT,
                                    activebackground=HOVER, activeforeground=TEXT)

        details = ttk.Frame(panel, style="Card.TFrame")
        details.pack(fill="x", pady=(7, 0))
        self.add_sector_button = ttk.Button(details, text="Добавить сектор", style="Accent.TButton", command=self._add_sector)
        self.add_sector_button.pack(side="right", padx=(7, 0))
        self.phrase = tk.Label(details, bg=CARD, fg=MUTED, width=1, height=2, anchor="w", justify="left",
                               font=(UI_FONT, 10))
        self.phrase.pack(side="left", fill="x", expand=True)
        self.phrase.bind("<Configure>", lambda event: self.phrase.configure(wraplength=max(1, event.width)))
        ttk.Label(page, text="ПКМ по сектору — правка и иконка · ПКМ вне секторов — фон · ЛКМ — перетаскивание",
                  style="Muted.TLabel", wraplength=610).pack(anchor="w", pady=(9, 0))

    def set_language(self, name, wheels):
        self.language.config(text=name)
        self.wheels = wheels
        active = set()
        changed = False
        for wheel in reversed(wheels):
            if wheel.get("enabled", True):
                trigger = wheel["trigger"]
                if trigger in active:
                    wheel["enabled"] = False
                    changed = True
                active.add(trigger)
        self._refresh_list(0)
        return changed

    def _index(self):
        selection = self.wheel_list.selection()
        return int(selection[0]) if selection else None

    def _wheel(self):
        index = self._index()
        return self.wheels[index] if index is not None else None

    def _refresh_list(self, index):
        counts = Counter(wheel["trigger"] for wheel in self.wheels)
        groups = sorted(trigger for trigger, count in counts.items() if count > 1)
        self.group_tags = {trigger: position % len(GROUP_COLORS) for position, trigger in enumerate(groups)}
        if self.wheel_list.get_children():
            self.wheel_list.delete(*self.wheel_list.get_children())
        for position, wheel in enumerate(self.wheels):
            self.wheel_list.insert("", "end", iid=str(position), text=wheel["name"])
            self._show_wheel_state(position)
        if self.wheels:
            item = str(min(index, len(self.wheels) - 1))
            self.wheel_list.selection_set(item)
            self.wheel_list.see(item)
        self._wheel_selected()

    def _wheel_selected(self, event=None):
        wheel = self._wheel()
        self.name.config(text=wheel["name"] if wheel else "Предпросмотр")
        self._show_trigger_label(wheel)
        self.add_sector_button.config(state="normal" if wheel else "disabled")
        self._show_sectors()

    def _show_trigger_label(self, wheel):
        label = TRIGGER_NAMES.get(wheel["trigger"], "") if wheel else ""
        if wheel and not wheel.get("enabled", True):
            label = f"{label} · выкл"
        self.trigger.config(text=label)

    def _show_wheel_state(self, index):
        wheel = self.wheels[index]
        enabled = wheel.get("enabled", True)
        group = self.group_tags.get(wheel["trigger"])
        tags = [] if enabled else ["inactive"]
        if group is not None:
            tags.append(f"group{group}")
        self.wheel_list.item(str(index), values=("☑" if enabled else "☐",), tags=tags,
                             image=self.group_swatches[group] if group is not None else "")

    def _activate_exclusively(self, wheel):
        for other in self.wheels:
            if other["trigger"] == wheel["trigger"]:
                other["enabled"] = other is wheel

    def _toggle_active(self, index):
        wheel = self.wheels[index]
        if wheel.get("enabled", True):
            wheel["enabled"] = False
        else:
            self._activate_exclusively(wheel)
        self.save()
        for position, other in enumerate(self.wheels):
            if other["trigger"] == wheel["trigger"]:
                self._show_wheel_state(position)
        self._show_trigger_label(self._wheel())

    def _click_wheel_state(self, event):
        if self.wheel_list.identify_region(event.x, event.y) == "cell" and self.wheel_list.identify_column(event.x) == "#1":
            row = self.wheel_list.identify_row(event.y)
            if row:
                self._toggle_active(int(row))
                return "break"

    def _press_wheel_row(self, event):
        self.row_press = None
        if self.wheel_list.identify_column(event.x) == "#1":
            return self._click_wheel_state(event)
        row = self.wheel_list.identify_row(event.y)
        if row:
            self.row_press = row, event.y, self.wheel_list.index(row)

    def _drag_wheel_row(self, event):
        if self.row_press is None:
            return
        row, initial_y, _ = self.row_press
        if not self.row_dragging:
            if abs(event.y - initial_y) < 5:
                return "break"
            self.row_dragging = True
            self.wheel_list.config(cursor="fleur")
        target = self.wheel_list.identify_row(event.y)
        if not target and (event.y < 0 or event.y >= self.wheel_list.winfo_height()):
            direction = -1 if event.y < 0 else 1
            self.wheel_list.yview_scroll(direction, "units")
            visible = [item for item in self.wheel_list.get_children() if self.wheel_list.bbox(item)]
            if visible:
                self.wheel_list.move(row, "", self.wheel_list.index(visible[0 if direction < 0 else -1]))
        elif target and target != row:
            new = self.wheel_list.index(target)
            _, top, _, height = self.wheel_list.bbox(target)
            offset = event.y - (top + height / 2)
            if (new - self.wheel_list.index(row)) * offset >= 0:
                self.wheel_list.move(row, "", new)
        return "break"

    def _drop_wheel_row(self, event):
        if self.row_press is None:
            return
        row, _, initial_index = self.row_press
        dragging = self.row_dragging
        new_index = self.wheel_list.index(row)
        self._end_wheel_drag()
        if new_index != initial_index:
            self.wheels[:] = [self.wheels[int(item)] for item in self.wheel_list.get_children()]
            self.save()
            self._refresh_list(new_index)
        if dragging:
            return "break"

    def _cancel_wheel_drag(self, event):
        if self.row_press is not None:
            row, _, initial_index = self.row_press
            if self.row_dragging:
                self.wheel_list.move(row, "", initial_index)
            self._end_wheel_drag()
            return "break"

    def _end_wheel_drag(self):
        self.row_press = None
        self.row_dragging = False
        self.wheel_list.config(cursor="")

    def _show_wheel_menu(self, event):
        row = self.wheel_list.identify_row(event.y)
        if row and not self.row_dragging:
            self.wheel_list.selection_set(row)
            self.wheel_list.focus(row)
            self._post_wheel_menu(event.x_root, event.y_root)
        return "break"

    def _keyboard_wheel_menu(self, event):
        if self._index() is not None and not self.row_dragging:
            self._post_wheel_menu(self.wheel_list.winfo_rootx(), self.wheel_list.winfo_rooty())
        return "break"

    def _post_wheel_menu(self, x, y):
        try:
            self.wheel_menu.tk_popup(x, y)
        finally:
            self.wheel_menu.grab_release()

    def _toggle_selected_wheel(self, event):
        index = self._index()
        if index is not None:
            self._toggle_active(index)
        return "break"

    def _show_sectors(self, selection=None):
        wheel = self._wheel()
        self.drag_origin = self.drag = self.pending_selection = None
        self.selected = selection
        sectors = wheel["sectors"] if wheel else []
        background = wheel.get("background") if wheel else None
        self.view.show(sectors, background)
        self._mark(selection)

    def _mark(self, selection, dragging=None):
        self.view.mark(selection, dragging)
        if selection:
            index, part = selection
            sector = self.view.sectors[index]
            empty = "Пустая часть сектора" if "outer" in sector else "Пустой сектор"
            self.phrase.config(text=sector[part] or f"{empty} · ПКМ, чтобы добавить фразу")
        elif self._wheel() is None:
            self.phrase.config(text="Создай колесо")
        else:
            self.phrase.config(text="")

    def _open_wheel_row(self, event):
        if self.wheel_list.identify_column(event.x) == "#1":
            return self._click_wheel_state(event)
        if self.wheel_list.identify_row(event.y):
            self._edit_wheel()

    def _edit_wheel(self, create=False):
        index = None if create else self._index()
        if not create and index is None:
            return
        wheel = self.wheels[index] if index is not None else {}
        result = WheelDetails(self.page.winfo_toplevel(), wheel, self.wheel_input).result
        if result is None:
            return
        if index is None:
            index = len(self.wheels)
            wheel["sectors"] = []
            self.wheels.append(wheel)
        reassigned = result["trigger"] != wheel.get("trigger")
        wheel.update(result)
        if reassigned:
            self._activate_exclusively(wheel)
        self.save()
        self._refresh_list(index)

    def _delete_wheel(self):
        index = self._index()
        if index is not None and messagebox.askyesno("Удаление колеса", "Удалить колесо и все его фразы?", parent=self.page):
            del self.wheels[index]
            self.save()
            self._refresh_list(index)

    def _duplicate_wheel(self):
        index = self._index()
        if index is None:
            return
        wheel = deepcopy(self.wheels[index])
        base_name = wheel["name"]
        names = {other["name"].casefold() for other in self.wheels}
        suffix = 2
        while f"{base_name}{suffix}".casefold() in names:
            suffix += 1
        wheel["name"] = f"{base_name}{suffix}"
        self.wheels.insert(index + 1, wheel)
        self._activate_exclusively(wheel)
        self.save()
        self._refresh_list(index + 1)

    def _add_sector(self):
        wheel = self._wheel()
        if wheel is not None:
            sectors = wheel["sectors"]
            sectors.append({"text": ""})
            self.save()
            self._show_sectors((len(sectors) - 1, "text"))

    def _edit_selected(self, event):
        self._settle_drop()
        if self.selected is not None:
            self._edit_sector(*self.selected)
        return "break"

    def _edit_sector(self, index, part="text", split=None):
        wheel = self._wheel()
        if wheel is None:
            return
        sectors = wheel["sectors"]
        result = SectorDetails(self.page.winfo_toplevel(), sectors[index], part, split).result
        if result is None:
            return
        icons = {key: value for key, value in sectors[index].get("icons", {}).items() if key in result}
        if icons:
            result["icons"] = icons
        sectors[index] = result
        self.save()
        self._show_sectors((index, "outer" if (split or part == "outer") and "outer" in result else "text"))

    def _delete_sector(self, index):
        if messagebox.askyesno("Удаление сектора", "Удалить сектор и его фразы?", parent=self.page):
            del self._wheel()["sectors"][index]
            self.save()
            self._show_sectors()

    def _hover(self, event):
        if self.drag_origin is None and self.pending_selection is None:
            self._mark(self.view.pick(event.x, event.y) or self.selected)

    def _leave(self, event):
        if self.drag_origin is None and self.pending_selection is None:
            self._mark(self.selected)

    def _begin_drag(self, event):
        self._settle_drop()
        self.view.focus_set()
        self.selected = self.view.pick(event.x, event.y)
        self.drag_origin = (event.x, event.y) if self.selected and len(self.view.sectors) > 1 else None
        self._mark(self.selected)

    def _drag(self, event):
        if self.drag_origin is None:
            return
        x, y = self.drag_origin
        if self.drag is None:
            if math.hypot(event.x - x, event.y - y) < 5:
                return
            self.drag = SectorDrag(self.selected[0], self.view.phase(x, y), len(self.view.sectors))
            self._mark(self.selected, self.drag.source)
        if self.view.pick(event.x, event.y):
            self.drag.move(self.view.phase(event.x, event.y))
            self.view.arrange(self.drag.order, self.drag)

    def _drop(self, event):
        target = self.view.pick(event.x, event.y)
        if target is not None:
            self._drag(event)
        self._end_drag(commit=target is not None)

    def _end_drag(self, commit):
        drag = self.drag
        self.drag_origin = self.drag = None
        if drag is None:
            return
        original_order = list(range(len(self.view.sectors)))
        order = drag.order if commit else original_order
        if order != original_order:
            sectors = self._wheel()["sectors"]
            sectors[:] = [self.view.sectors[index] for index in order]
            self.save()
        self.pending_selection = (order.index(drag.source), self.selected[1])
        self.view.arrange(order, on_settled=self._settle_drop)

    def _settle_drop(self):
        if self.pending_selection is not None:
            self._show_sectors(self.pending_selection)

    def _cancel_drag(self, event):
        if self.drag_origin is not None:
            self._end_drag(commit=False)
            return "break"

    def _hide_preview(self, event):
        if self.drag_origin is not None:
            self._show_sectors(self.selected)
        else:
            self._settle_drop()

    def _swap(self, first, second):
        sectors = self._wheel()["sectors"]
        sectors[first], sectors[second] = sectors[second], sectors[first]
        self.save()
        self._show_sectors((second, "text"))

    def _step_sector(self, offset, swap=False):
        self._settle_drop()
        if self.drag_origin is not None:
            return "break"
        if self.view.sectors:
            current = self.selected[0] if self.selected else 0
            target = (current + offset) % len(self.view.sectors)
            if swap and current != target:
                self._swap(current, target)
            else:
                self.selected = (target, "text")
                self._mark(self.selected)
        return "break"

    def _show_menu(self, event):
        if self.drag_origin is not None:
            return "break"
        self._settle_drop()
        return self._menu(self.view.visible_pick(event.x, event.y), event.x_root, event.y_root)

    def _show_keyboard_menu(self, event):
        self._settle_drop()
        if self.drag_origin is not None:
            return "break"
        x, y = self.view.center
        return self._menu(self.selected, self.view.winfo_rootx() + int(x), self.view.winfo_rooty() + int(y))

    def _choose_image(self, title, max_edge):
        parent = self.page.winfo_toplevel()
        source = filedialog.askopenfilename(title=title, filetypes=IMAGE_FILETYPES, parent=parent)
        if not source:
            return None
        try:
            return self.art.import_image(source, max_edge)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Изображение", f"Не удалось загрузить изображение.\n{exc}", parent=parent)
            return None

    def _edit_icon(self, index, part, remove=False):
        sector = self._wheel()["sectors"][index]
        icons = sector.get("icons", {}).copy()
        if remove:
            icons.pop(part, None)
        else:
            filename = self._choose_image("Выбрать иконку сектора", 256)
            if filename is None:
                return
            icons[part] = filename
        if icons:
            sector["icons"] = icons
        else:
            sector.pop("icons", None)
        self.save()
        self._show_sectors((index, part))

    def _edit_background(self, remove=False):
        wheel = self._wheel()
        if remove:
            wheel.pop("background", None)
        else:
            filename = self._choose_image("Выбрать общий фон колеса", 1280)
            if filename is None:
                return
            wheel["background"] = filename
        self.save()
        self._show_sectors(self.selected)

    def _menu(self, selection, x, y):
        wheel = self._wheel()
        if wheel is None:
            return "break"
        menu = self.context_menu
        menu.delete(0, "end")
        if selection is None:
            menu.add_command(label="Выбрать фон колеса…", command=self._edit_background)
            if wheel.get("background"):
                menu.add_command(label="Убрать фон", command=lambda: self._edit_background(remove=True))
        else:
            self.selected = selection
            self._mark(selection)
            index, part = selection
            sector = wheel["sectors"][index]
            split = "outer" in sector
            menu.add_command(label="Изменить текст…", command=lambda: self._edit_sector(index, part))
            menu.add_command(label="Объединить сектор…" if split else "Разделить сектор…",
                             command=lambda: self._edit_sector(index, part, split=not split))
            menu.add_command(label="Выбрать иконку…", command=lambda: self._edit_icon(index, part))
            if part in sector.get("icons", {}):
                menu.add_command(label="Убрать иконку", command=lambda: self._edit_icon(index, part, remove=True))
            menu.add_separator()
            menu.add_command(label="Удалить сектор…", command=lambda: self._delete_sector(index))
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()
        return "break"



class GameMode:
    def __init__(self, app):
        self.app = app
        self.root = app.root
        self.events = SimpleQueue()
        self.input = WheelInput(self.events)
        self.wheels = {}
        self.wheel_designs = {}
        self.rendered = OrderedDict()
        self.warm_jobs = []
        self.warm_timer = None
        self.wheel = self.chat = None
        self.art = WheelArt(Path(__file__).resolve().parent / "wheel_assets")
        self.editor = WheelEditor(app.page_wheels, self._save_wheels, self.input, self.art)
        normalized = self.editor.set_language(app.language_var.get(), self._language_wheels())
        self.wheel_session = None
        self.active_window = None
        self.previous_window = None
        self.focus_deadline = 0
        self.timer = self.root.after(16, self._poll)
        self.refresh()
        if normalized:
            self.app._save_settings()

    @property
    def enabled(self):
        return self.app.settings.get("game_mode", False)

    @property
    def chat_open(self):
        return self.chat is not None and self.active_window is self.chat

    def track_text_editor(self, widget):
        def focus_in(event=None):
            self.input.focus_text_editor(window_handle(widget), widget)

        def focus_out(event):
            self.input.blur_text_editor(widget)

        widget.bind("<FocusIn>", focus_in, add=True)
        widget.bind("<FocusOut>", focus_out, add=True)
        widget.bind("<Destroy>", focus_out, add=True)
        if widget.focus_get() is widget:
            focus_in()

    def _apply_text_shortcut(self, target, action):
        hwnd, widget = target
        if self.input.text_editor is not target or win32gui.GetForegroundWindow() != hwnd:
            return
        if widget.focus_get() is not widget:
            return
        if action == "select_all":
            widget.tag_add("sel", "1.0", "end-1c")
        else:
            widget.event_generate(action)

    def _language_wheels(self):
        by_language = self.app.settings.setdefault("phrase_wheels", {})
        return by_language.setdefault(self.app.language_var.get(), [])

    def refresh(self):
        self.wheels = {wheel["trigger"]: wheel for wheel in self._language_wheels()
                       if wheel.get("enabled", True) and wheel["trigger"] in TRIGGER_NAMES and wheel["sectors"]}
        self.wheel_designs = {trigger: json.dumps((wheel.get("background"), wheel["sectors"]),
                                                  sort_keys=True, ensure_ascii=False)
                              for trigger, wheel in self.wheels.items()}
        self.input.configure(self.enabled, self.wheels)
        self._queue_preload()
        state = self.enabled
        self.app.game_button.config(text=f"Игровой режим · {'вкл' if state else 'выкл'}",
                                    style="Accent.TButton" if state else "TButton")
        action = "чат поверх игры" if state else "открыть окно"
        self.app.quick_hint.config(text=f"Ctrl+Enter — {action}  ·  Enter — озвучить  ·  Esc — закрыть")

    def toggle(self):
        self.app.settings["game_mode"] = not self.enabled
        self.refresh()
        if not self.enabled:
            self._dismiss()
        self.app._save_settings()

    def _save_wheels(self):
        self.refresh()
        self.app._save_settings()

    def language_changed(self):
        normalized = self.editor.set_language(self.app.language_var.get(), self._language_wheels())
        if self.wheel_session is not None:
            self._dismiss()
        self.refresh()
        if normalized:
            self.app._save_settings()

    def _queue_preload(self):
        if self.warm_timer is not None:
            self.root.after_cancel(self.warm_timer)
            self.warm_timer = None
        self.warm_jobs = []
        if not self.enabled or not self.wheels:
            return
        try:
            foreground_area = frame_for_window(win32gui.GetForegroundWindow(), "Monitor")
            areas = [foreground_area, *(area for _, _, area in win32api.EnumDisplayMonitors())]
        except win32gui.error:
            return
        sizes = dict.fromkeys(wheel_size(area) for area in areas)
        jobs = list(dict.fromkeys((design, size) for size in sizes for design in self.wheel_designs.values()))
        self.warm_jobs = [key for key in jobs[:WHEEL_CACHE_LIMIT] if key not in self.rendered]
        if self.warm_jobs:
            self.warm_timer = self.root.after(1, self._preload_next)

    def _preload_next(self):
        self.warm_timer = None
        if self.active_window is not None:
            self.warm_timer = self.root.after(80, self._preload_next)
            return
        design, size = self.warm_jobs.pop(0)
        self._rendered_wheel(design, size)
        if self.warm_jobs:
            self.warm_timer = self.root.after(1, self._preload_next)

    def _rendered_wheel(self, design, size):
        key = design, size
        if key in self.rendered:
            self.rendered.move_to_end(key)
            return self.rendered[key]
        background, sectors = json.loads(design)
        window = self._overlay(TRANSPARENT, 0.84)
        try:
            window.attributes("-transparentcolor", TRANSPARENT)
            window.geometry(f"{size}x{size}")
            canvas = WheelView(window, self.art, overlay=True)
            canvas.configure(width=size, height=size)
            canvas.pack(fill="both", expand=True)
            canvas.show(sectors, background, (size, size))
            window.update_idletasks()
        except Exception:
            window.destroy()
            raise
        self.rendered[key] = window, canvas
        if len(self.rendered) > WHEEL_CACHE_LIMIT:
            _, (previous, _) = self.rendered.popitem(last=False)
            previous.destroy()
        return window, canvas

    def _overlay(self, bg, alpha):
        window = tk.Toplevel(self.root, bg=bg)
        window.withdraw()
        window.overrideredirect(True)
        window.attributes("-alpha", alpha, "-topmost", True)
        return window

    def _show(self, window, previous, x, y, width, height, focus, cursor=None):
        window.geometry(f"{width}x{height}")
        if cursor is not None:
            win32gui.SetWindowPos(window_handle(window), win32con.HWND_TOPMOST, x, y, width, height,
                                  win32con.SWP_NOACTIVATE)
        window.deiconify()
        window.update_idletasks()
        hwnd = window_handle(window)
        win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, x, y, width, height, win32con.SWP_SHOWWINDOW)
        self.previous_window = previous
        self.active_window = window
        self.focus_deadline = time.monotonic() + 0.25
        try:
            self.app._force_foreground(hwnd)
        except win32gui.error:
            pass
        focus.focus_force()
        if cursor is not None:
            self.screen_origin = win32gui.ClientToScreen(hwnd, (0, 0))
            left, top = self.screen_origin
            win32api.SetCursorPos((left + cursor[0], top + cursor[1]))
        window.update_idletasks()

    def _dismiss(self, restore=True):
        window = self.active_window
        if window is None:
            return
        foreground = win32gui.GetForegroundWindow()
        had_focus = foreground == window_handle(window)
        if window is self.wheel and restore and (had_focus or foreground == self.previous_window):
            win32api.SetCursorPos(self.original_cursor)
        if self.wheel_session is not None:
            self.input.cancel(self.wheel_session)
        window.withdraw()
        previous = self.previous_window
        self.active_window = self.previous_window = self.wheel_session = None
        if restore and had_focus and previous and win32gui.IsWindow(previous):
            try:
                self.app._force_foreground(previous)
            except win32gui.error:
                pass

    def open_chat(self):
        if self.chat_open:
            return
        self._dismiss()
        previous = win32gui.GetForegroundWindow()
        left, top, right, bottom = frame_for_window(previous)
        if self.chat is None:
            self.chat = self._overlay(PANEL, 0.86)
            self.chat_text = tk.Text(self.chat, height=3, wrap="word", bg=PANEL, fg=TEXT, insertbackground=TEXT,
                                     relief="flat", font=(UI_FONT, 14), padx=12, pady=8)
            self.chat_text.pack(fill="both", expand=True, padx=4, pady=(4, 0))
            self.chat_text.bind("<Return>", self._submit_chat)
            self.track_text_editor(self.chat_text)
            self.chat.bind("<Escape>", self._escape_chat)
            self.chat_status = tk.Label(self.chat, bg=PANEL, fg=MUTED, anchor="w", padx=16)
            self.chat_status.pack(fill="x", pady=(0, 8))
        width = min(720, right - left - 32)
        self.chat_status.config(text="Enter — озвучить   ·   Esc — закрыть")
        self._show(self.chat, previous, (left + right - width) // 2, bottom - 168, width, 126, self.chat_text)

    def _escape_chat(self, event):
        self._dismiss()
        return "break"

    def _submit_chat(self, event):
        if event.state & 0x4:
            return "break"
        if event.state & 0x1:
            return None
        text = self.chat_text.get("1.0", "end-1c").strip()
        if text:
            error = self.app._request_speech(text, interrupt=True)
            if error:
                self.chat_status.config(text=error)
            else:
                self.chat_text.delete("1.0", "end")
                self._dismiss()
        return "break"

    def _start_wheel(self, session, foreground):
        if self.active_window is not None or not self.enabled or session.trigger not in self.wheels:
            return
        if foreground != win32gui.GetForegroundWindow() or self.input.active is not session:
            return
        area = frame_for_window(foreground, "Monitor")
        size = wheel_size(area)
        window, canvas = self._rendered_wheel(self.wheel_designs[session.trigger], size)
        if foreground != win32gui.GetForegroundWindow() or self.input.active is not session:
            return
        self.wheel, self.canvas = window, canvas
        canvas.mark()
        left, top, right, bottom = area
        self.original_cursor = win32api.GetCursorPos()
        x, y = (left + right - size) // 2, (top + bottom - size) // 2
        cx, cy = canvas.center
        self._show(window, foreground, x, y, size, size, canvas, cursor=(int(cx), int(cy)))
        self.wheel_session = session

    def _pick(self, cursor):
        x, y = self.screen_origin
        return self.canvas.pick(cursor[0] - x, cursor[1] - y)

    def _update_wheel(self):
        self.canvas.mark(self._pick(win32api.GetCursorPos()))

    def _poll(self):
        try:
            while True:
                action, session, value = self.events.get_nowait()
                if action == "press":
                    self._start_wheel(session, value)
                elif action == "text_shortcut":
                    self._apply_text_shortcut(session, value)
                elif action == "capture":
                    session.receive(session, value)
                elif action == "chat" and self.enabled:
                    self.open_chat()
                elif action == "error":
                    self.app.status_label.config(text=f"Колёса фраз недоступны: {value}")
                elif session is not None and session is self.wheel_session:
                    has_focus = win32gui.GetForegroundWindow() == window_handle(self.wheel)
                    selection = self._pick(value) if action == "release" and value is not None and has_focus else None
                    self._dismiss()
                    if selection is not None:
                        index, part = selection
                        phrase = self.canvas.sectors[index][part].strip()
                        if phrase:
                            error = self.app._request_speech(phrase, enqueue=True)
                            if error:
                                self.app.status_label.config(text=error)
        except Empty:
            pass
        except win32gui.error as exc:
            self._dismiss(restore=False)
            self.app.status_label.config(text=f"Ошибка игрового режима: {exc}")
        finally:
            self.timer = self.root.after(16, self._poll)
        if self.active_window is not None:
            if time.monotonic() > self.focus_deadline and win32gui.GetForegroundWindow() != window_handle(self.active_window):
                self._dismiss(restore=False)
            elif self.wheel_session is not None:
                try:
                    self._update_wheel()
                except win32gui.error:
                    self._dismiss(restore=False)

    def close(self):
        self.root.after_cancel(self.timer)
        if self.warm_timer is not None:
            self.root.after_cancel(self.warm_timer)
        self._dismiss()
        self.input.close()
