import threading
import tkinter as tk
from tkinter import ttk, messagebox
import sounddevice as sd
import torch
import re
import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import keyboard
import win32gui
import win32con
import ctypes
import ctypes.wintypes
import time
from game_mode import GameMode
from ui_theme import (
    ACCENT, BG, CARD, DANGER, FIELD, HEADER, HOVER, LINE, MUTED, TEXT, UI_FONT, WARNING,
    attach_scrollbar, setup_theme, style_caption,
)
from speech_playback import SpeechPlayback, SpeechRequest

RUSSIAN_MODEL = "v5_6_ru"
UKRAINIAN_MODEL = "v5_cis_base"

# ============ ФУНКЦИЯ ДЛЯ ПРЕОБРАЗОВАНИЯ ЧИСЕЛ В ТЕКСТ ============
def number_to_words(text):
    """Преобразует цифры в слова для озвучивания (поддержка тысяч, миллионов, '10к', '2кк')"""
    
    units_male = {
        0: '', 1: 'один', 2: 'два', 3: 'три', 4: 'четыре',
        5: 'пять', 6: 'шесть', 7: 'семь', 8: 'восемь', 9: 'девять'
    }
    
    units_female = {
        0: '', 1: 'одна', 2: 'две', 3: 'три', 4: 'четыре',
        5: 'пять', 6: 'шесть', 7: 'семь', 8: 'восемь', 9: 'девять'
    }
    
    tens = {
        0: '', 1: 'десять', 2: 'двадцать', 3: 'тридцать', 4: 'сорок',
        5: 'пятьдесят', 6: 'шестьдесят', 7: 'семьдесят',
        8: 'восемьдесят', 9: 'девяносто'
    }
    
    hundreds = {
        0: '', 1: 'сто', 2: 'двести', 3: 'триста', 4: 'четыреста',
        5: 'пятьсот', 6: 'шестьсот', 7: 'семьсот',
        8: 'восемьсот', 9: 'девятьсот'
    }
    
    teens = {
        10: 'десять', 11: 'одиннадцать', 12: 'двенадцать',
        13: 'тринадцать', 14: 'четырнадцать', 15: 'пятнадцать',
        16: 'шестнадцать', 17: 'семнадцать', 18: 'восемнадцать',
        19: 'девятнадцать'
    }
    
    def plural_form(n, form1, form2, form5):
        n_abs = abs(n) % 100
        n1 = n_abs % 10
        if 11 <= n_abs <= 19:
            return form5
        if n1 == 1:
            return form1
        if 2 <= n1 <= 4:
            return form2
        return form5
    
    def triplet_to_words(n, female=False):
        if n == 0:
            return ''
        result = []
        h = n // 100
        if h > 0:
            result.append(hundreds[h])
        remainder = n % 100
        if 10 <= remainder <= 19:
            result.append(teens[remainder])
        else:
            t = remainder // 10
            u = remainder % 10
            if t > 0:
                result.append(tens[t])
            if u > 0:
                result.append(units_female[u] if female else units_male[u])
        return ' '.join(result)
    
    def convert_number(num):
        if num == 0:
            return 'ноль'
        if num < 0:
            return 'минус ' + convert_number(abs(num))
        result = []
        billions = num // 1_000_000_000
        if billions > 0:
            result.append(triplet_to_words(billions))
            result.append(plural_form(billions, 'миллиард', 'миллиарда', 'миллиардов'))
        millions = (num // 1_000_000) % 1000
        if millions > 0:
            result.append(triplet_to_words(millions))
            result.append(plural_form(millions, 'миллион', 'миллиона', 'миллионов'))
        thousands = (num // 1_000) % 1000
        if thousands > 0:
            result.append(triplet_to_words(thousands, female=True))
            result.append(plural_form(thousands, 'тысяча', 'тысячи', 'тысяч'))
        remainder = num % 1000
        if remainder > 0:
            result.append(triplet_to_words(remainder))
        return ' '.join(filter(None, result))
    
    def replace_k_suffix(match):
        number_str = match.group(1)
        suffix = match.group(2).lower()
        try:
            number = float(number_str)
        except ValueError:
            return match.group(0)
        k_count = len(suffix)
        if k_count == 1:
            result_num = int(number * 1_000)
        elif k_count == 2:
            result_num = int(number * 1_000_000)
        elif k_count >= 3:
            result_num = int(number * 1_000_000_000)
        else:
            return match.group(0)
        return convert_number(result_num)
    
    text = re.sub(r'(\d+(?:[.,]\d+)?)\s*([кkКK]+)\b', replace_k_suffix, text)
    
    def replace_number(match):
        num_str = match.group(0)
        decimal_match = re.match(r'^(\d+)[.,](\d{1,2})$', num_str)
        if decimal_match and len(num_str) <= 6:
            whole = int(decimal_match.group(1))
            frac = decimal_match.group(2)
            result = convert_number(whole)
            result += ' целых ' if frac else ''
            frac_num = int(frac)
            result += convert_number(frac_num)
            return result
        clean = num_str.replace(' ', '').replace(',', '').replace('.', '')
        try:
            num = int(clean)
            if num > 999_999_999_999:
                return num_str
            return convert_number(num)
        except ValueError:
            return num_str
    
    pattern = r'\b\d{1,3}(?:[ ,.]\d{3})+(?:\d+)?\b|\b\d+\b'
    result = re.sub(pattern, replace_number, text)
    return result


# ============ ЗАГРУЗЧИК ПРАВИЛ ЗАМЕНЫ ============
class ReplacementsLoader:
    """Загружает правила замены из текстового файла"""
    
    def __init__(self, filename="replacements.txt"):
        self.filename = filename
        self.rules = []
        self.load()
    
    def load(self):
        self.rules = []
        if not os.path.exists(self.filename):
            print(f"⚠️ Файл {self.filename} не найден, создаю шаблон...")
            self._create_default_file()
            return
        try:
            with open(self.filename, 'r', encoding='utf-8') as f:
                for line_num, line in enumerate(f, 1):
                    line = line.strip()
                    if not line or line.startswith('#'):
                        continue
                    if '=' not in line:
                        continue
                    parts = line.split('=', 1)
                    if len(parts) != 2:
                        continue
                    search = parts[0].strip()
                    replace = parts[1].strip()
                    if not search:
                        continue
                    pattern = re.compile(
                        r'\b' + re.escape(search) + r'\b',
                        re.IGNORECASE
                    )
                    self.rules.append((pattern, replace))
            print(f"✅ Загружено {len(self.rules)} правил из {self.filename}")
        except Exception as e:
            print(f"❌ Ошибка загрузки {self.filename}: {e}")
    
    def apply(self, text):
        for pattern, replacement in self.rules:
            text = pattern.sub(replacement, text)
        return text
    
    def _create_default_file(self):
        default_content = """# ============================================
# ПРАВИЛА ЗАМЕНЫ ДЛЯ TTS
# ============================================
# Формат: что_искать = на_что_заменить
# - Замена только для целых слов (\\b с обеих сторон)
# - Регистр не важен
# - Строки с # игнорируются
# ============================================

# ===== СОКРАЩЕНИЯ =====
хз = хэзэ
мб = может быть
плз = пожалуйста
спс = спасибо
"""
        try:
            with open(self.filename, 'w', encoding='utf-8') as f:
                f.write(default_content)
            print(f"✅ Создан файл {self.filename} с примерами")
        except Exception as e:
            print(f"❌ Не удалось создать {self.filename}: {e}")


# ============ ФУНКЦИЯ ДЛЯ ДОБАВЛЕНИЯ ЭМОЦИОНАЛЬНЫХ ПОДСКАЗОК ============
def add_emotion_tags(text, replacements=None, language="ru"):
    """Заменяет сокращения и знаки эмоций на слова-подсказки для TTS модели"""
    
    # ===== 1. ЗАМЕНЫ ИЗ ФАЙЛА =====
    if replacements is not None:
        if language == "ru":
            parts = re.split(r"([?!]+)", text)
            parts[::2] = [replacements.apply(part) for part in parts[::2]]
            text = "".join(parts)
        else:
            text = replacements.apply(text)
    
    # ===== 2. ЗНАКИ ЭМОЦИЙ (только для русского) =====
    if language == "ru":
        text = re.sub(r'\)+', ' хе ', text)
        text = re.sub(r'\(+', ' расстройство ', text)
        text = re.sub(r'\(%', ' процент ', text)
        text = re.sub(r'\bВС\b', ' вэ эс ', text)
        text = re.sub(r'\bН\b', ' эн ', text)
        text = re.sub(r'\bНЕ\b', ' эн е ', text)
        text = re.sub(r'\bСЕ\b', ' эс е ', text)
        text = re.sub(r'\bВС\b', ' вэ эс ', text)
        text = re.sub(r'\bВН\b', ' вэ эн ', text)
    
    # ===== 3. ЭМОТИКОНЫ (универсальные) =====
    text = re.sub(r'\b:P\b', ' бее ', text, flags=re.IGNORECASE)
    
    # ===== 4. ОЧИСТКА ПРОБЕЛОВ =====
    text = re.sub(r'\s+', ' ', text).strip()
    
    # ===== 5. ТОЧКА В КОНЦЕ =====
    if text and text[-1] not in '.!?…':
        text += '.'
    
    return text


# ============ КЛАСС ДЛЯ РАБОТЫ С НАСТРОЙКАМИ ============
class SettingsManager:
    def __init__(self, filename="tts_settings.json"):
        self.filename = filename
        self.default_settings = {
            "language": "Русский",
            "voice": "",
            "device": "",
            "window_geometry": "700x620",
            "monitor_enabled": False,
            "monitor_device": "",
            "monitor_volume": 80,
            "current_tab": "main",
            # Бинды для каждого языка: {"Русский": [...], "English": [...]}
            "bindings": {},
            "game_mode": False,
            "phrase_wheels": {}
        }
    
    def load(self):
        try:
            if os.path.exists(self.filename):
                with open(self.filename, 'r', encoding='utf-8') as f:
                    settings = json.load(f)
                    old_model = settings.pop("russian_model", None)
                    if old_model in (None, "v3_1_ru") and settings.get("language") == "Русский" and settings.get("voice") == "kseniya (женский)":
                        settings["voice"] = "xenia (женский)"
                    for key, value in self.default_settings.items():
                        if key not in settings:
                            settings[key] = value
                    return settings
        except Exception as e:
            print(f"Ошибка загрузки настроек: {e}")
        return self.default_settings.copy()
    
    def save(self, settings):
        try:
            with open(self.filename, 'w', encoding='utf-8') as f:
                json.dump(settings, f, ensure_ascii=False, indent=2)
            return True
        except Exception as e:
            print(f"Ошибка сохранения настроек: {e}")
            return False


# ============ КЛАСС TTS ДВИЖКА (мультиязычный) ============
class TTS_Engine:
    """Движок Silero TTS с поддержкой нескольких языков"""
    
    # Доступные языки и их параметры
    LANGUAGES = {
        "Русский": {
            "code": "ru",
            "speaker_model": RUSSIAN_MODEL,
            "voices": {
                "kseniya (женский)": "kseniya",
                "xenia (женский)": "xenia",
                "baya (женский)": "baya",
                "aidar (мужской)": "aidar",
                "eugene (мужской)": "eugene",
            }
        },
        "English": {
            "code": "en",
            "speaker_model": "v3_en",
            "voices": {
                "en_0 (женский)": "en_0",
                "en_1 (женский)": "en_1",
                "en_2 (мужской)": "en_2",
                "en_3 (мужской)": "en_3",
                "en_4 (женский)": "en_4",
                "en_5 (мужской)": "en_5",
                "en_6 (женский)": "en_6",
                "en_7 (мужской)": "en_7",
                "en_8 (женский)": "en_8",
                "en_9 (мужской)": "en_9",
            }
        },
        "Deutsch": {
            "code": "de",
            "speaker_model": "v3_de",
            "voices": {
                "eva_k (женский)": "eva_k",
                "bernd (мужской)": "bernd",
                "karlsson (мужской)": "karlsson",
            }
        },
        "Español": {
            "code": "es",
            "speaker_model": "v3_es",
            "voices": {
                "es_0 (женский)": "es_0",
                "es_1 (мужской)": "es_1",
                "es_2 (мужской)": "es_2",
            }
        },
        "Français": {
            "code": "fr",
            "speaker_model": "v3_fr",
            "voices": {
                "fr_0 (женский)": "fr_0",
                "fr_1 (мужской)": "fr_1",
                "fr_2 (женский)": "fr_2",
                "fr_3 (мужской)": "fr_3",
                "fr_4 (женский)": "fr_4",
                "fr_5 (мужской)": "fr_5",
            }
        },
        "Українська": {
            "code": "ua",
            "speaker_model": UKRAINIAN_MODEL,
            "voices": {
                "Ігор": "ukr_igor",
                "Роман": "ukr_roman",
            }
        },
    }
    
    def __init__(self):
        self.models = {}              # кэш по идентификатору модели
        self.sample_rate = 48000
        self.current_language_display = "Русский"
        self.current_speaker = "xenia"
    
    def get_language_code(self, display_name):
        """Возвращает код языка по отображаемому имени"""
        return self.LANGUAGES.get(display_name, {}).get("code", "ru")
    
    def get_model_id(self, display_name):
        return self.LANGUAGES[display_name]["speaker_model"]

    def get_voices(self, display_name):
        """Возвращает словарь голосов для языка"""
        return self.LANGUAGES.get(display_name, {}).get("voices", {})
    
    def is_loaded(self, model_id):
        return model_id in self.models
    
    def load_model(self, language_display="Русский", *, model_id=None):
        """Загружает модель для указанного языка (с кэшированием)"""
        lang_info = self.LANGUAGES.get(language_display)
        if not lang_info:
            raise ValueError(f"Неизвестный язык: {language_display}")
        
        model_id = model_id or lang_info["speaker_model"]
        if self.is_loaded(model_id):
            return
        if model_id in (RUSSIAN_MODEL, UKRAINIAN_MODEL):
            package = Path(__file__).resolve().with_name(f"{model_id}.pt")
            model = torch.package.PackageImporter(package).load_pickle("tts_models", "model")
        else:
            model, _ = torch.hub.load(
                repo_or_dir='snakers4/silero-models',
                model='silero_tts',
                language=lang_info["code"],
                speaker=model_id
            )
        model.to(torch.device('cpu'))
        self.models[model_id] = model
    
    def synthesize(self, text, speaker=None, language_display=None, *, model_id=None):
        """Синтез речи на указанном языке"""
        if language_display is None:
            language_display = self.current_language_display
        
        model_id = model_id or self.get_model_id(language_display)
        
        if not self.is_loaded(model_id):
            raise RuntimeError(f"Модель {model_id} не загружена")
        
        model = self.models[model_id]
        
        if speaker is None:
            speaker = self.current_speaker
        
        # Проверка доступности голоса
        available = list(self.get_voices(language_display).values())
        if available and speaker not in available:
            fallback = available[0]
            print(f"Голос {speaker} недоступен, используем {fallback}")
            speaker = fallback
        
        with torch.no_grad():
            options = {"lang": "ukr"} if model_id == UKRAINIAN_MODEL else {}
            audio = model.apply_tts(
                text=text,
                speaker=speaker,
                sample_rate=self.sample_rate,
                **options,
            )
        return audio.numpy()


# ============ ГЛАВНОЕ ПРИЛОЖЕНИЕ ============
class TTS_App:
    
    def __init__(self, root):
        self.root = root
        self.root.title("Silero TTS")
        self.root.geometry("740x620")
        self.root.minsize(630, 470)
        self.root.configure(bg=BG)
        
        self.previous_window = None
        self.opened_by_hotkey = False
        self.lang_loading = False  # флаг, что сейчас идёт загрузка модели
        self._model_results = SimpleQueue()
        
        self.settings_manager = SettingsManager()
        self.settings = self.settings_manager.load()
        if "window_geometry" in self.settings:
            self.root.geometry(self.settings["window_geometry"])
        
        self.engine = TTS_Engine()
        self._speech_requests = set()
        self._binding_hotkeys = []
        self.audio_devices = self._get_audio_devices()
        
        # Загрузка правил замены (для русского)
        self.replacements = ReplacementsLoader("replacements.txt")
        # Загрузка английских правил, если есть файл
        self.replacements_en = ReplacementsLoader("replacements_en.txt")
        
        
        self._build_ui()
        self._apply_saved_settings()
        
        self.playback = SpeechPlayback(self._synthesize_speech, self.engine.sample_rate)
        self._playback_timer = self.root.after(25, self._poll_playback)
        self._setup_global_hotkey()
        self.game_mode = GameMode(self)
        self.game_mode.track_text_editor(self.text_entry)
        
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)
        
        self._load_selected_model()
    
    def _setup_global_hotkey(self):
        try:
            keyboard.add_hotkey('ctrl+enter', lambda: self.root.after(0, self._open_quick_input))
        except Exception as exc:
            print(f"Не удалось установить глобальную горячую клавишу: {exc}")

    def _open_quick_input(self):
        if self.game_mode.enabled:
            if not self.game_mode.input.available:
                self.game_mode.open_chat()
        else:
            self._show_and_focus()

    def _force_foreground(self, hwnd):
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        
        user32.GetWindowThreadProcessId.restype = ctypes.wintypes.DWORD
        user32.GetWindowThreadProcessId.argtypes = [ctypes.wintypes.HWND, ctypes.POINTER(ctypes.wintypes.DWORD)]
        kernel32.GetCurrentThreadId.restype = ctypes.wintypes.DWORD
        kernel32.GetCurrentThreadId.argtypes = []
        user32.AttachThreadInput.restype = ctypes.wintypes.BOOL
        user32.AttachThreadInput.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.DWORD, ctypes.wintypes.BOOL]
        
        foreground_hwnd = user32.GetForegroundWindow()
        foreground_thread = user32.GetWindowThreadProcessId(foreground_hwnd, None)
        current_thread = kernel32.GetCurrentThreadId()
        
        if foreground_thread != current_thread:
            user32.AttachThreadInput(current_thread, foreground_thread, True)
            user32.BringWindowToTop(hwnd)
            user32.SetActiveWindow(hwnd)
            user32.SetForegroundWindow(hwnd)
            user32.SetFocus(hwnd)
            user32.AttachThreadInput(current_thread, foreground_thread, False)
        else:
            user32.SetForegroundWindow(hwnd)
            user32.SetFocus(hwnd)
    
    def _show_and_focus(self):
        if self.settings.get("current_tab") != "main":
            self._switch_tab("main")
        self.previous_window = win32gui.GetForegroundWindow()
        self.opened_by_hotkey = True
        self.root.update_idletasks()
        
        try:
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            if not hwnd:
                hwnd = self.root.winfo_id()
        except:
            hwnd = None
        
        self.root.deiconify()
        self.root.lift()
        self.root.attributes('-topmost', True)
        self.root.update()
        time.sleep(0.05)
        
        if hwnd:
            try:
                self._force_foreground(hwnd)
            except Exception as e:
                print(f"Ошибка захвата фокуса: {e}")
        
        self.root.after(150, lambda: self.root.attributes('-topmost', False))
        self.root.after(100, lambda: self.text_entry.focus_force())
    
    def _get_audio_devices(self):
        devices = sd.query_devices()
        return [(i, d['name']) for i, d in enumerate(devices) if d['max_output_channels'] > 0]
    
    
    def _build_ui(self):
        setup_theme(self.root)
        self.root.after_idle(lambda: style_caption(self.root))
        header = tk.Frame(self.root, bg=HEADER, padx=22, pady=11)
        header.pack(fill=tk.X)
        tk.Label(header, text="Silero TTS", bg=HEADER, fg=ACCENT,
                 font=(UI_FONT, 14, "bold")).pack(side=tk.LEFT, padx=(0, 22))
        self.tabs = {}
        for key, title in (("main", "Основная"), ("bindings", "Бинды"),
                           ("wheels", "Колёса"), ("settings", "Настройки")):
            button = tk.Button(header, text=title, bg=HEADER, fg=MUTED, bd=0, relief="flat",
                               activebackground=HOVER, activeforeground=TEXT, highlightthickness=1,
                               highlightbackground=HEADER, highlightcolor=ACCENT, padx=12, pady=6,
                               cursor="hand2", font=(UI_FONT, 10), command=lambda name=key: self._switch_tab(name))
            button.pack(side=tk.LEFT, padx=(0, 3))
            self.tabs[key] = button
        tk.Frame(self.root, bg=LINE, height=1).pack(fill=tk.X)

        footer = tk.Frame(self.root, bg=HEADER, padx=22, pady=7)
        footer.pack(side=tk.BOTTOM, fill=tk.X)
        self.status_label = tk.Label(footer, text="Загрузка модели…", bg=HEADER, fg=WARNING, anchor="w", font=(UI_FONT, 10))
        self.status_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.progress = ttk.Progressbar(footer, mode="indeterminate", length=105)
        self.progress.pack(side=tk.RIGHT, padx=(12, 0))
        self.progress.start()

        self.content = ttk.Frame(self.root, padding=(22, 16))
        self.content.pack(fill=tk.BOTH, expand=True)
        self.pages = {name: ttk.Frame(self.content) for name in self.tabs}
        self.page_main = self.pages["main"]
        self.page_bindings = self.pages["bindings"]
        self.page_wheels = self.pages["wheels"]
        self.page_settings = self.pages["settings"]
        self._build_main_page()
        self._build_settings_page()
        self._build_bindings_page()
        self._switch_tab(self.settings.get("current_tab", "main"))
        self._toggle_monitor_fields()
        self.root.bind('<Escape>', self._on_escape)

    def _build_main_page(self):
        page = self.page_main
        top = ttk.Frame(page)
        top.pack(fill=tk.X, pady=(0, 12))
        ttk.Label(top, text="Озвучивание", style="Title.TLabel").pack(side=tk.LEFT)
        self.game_button = ttk.Button(top, text="Игровой режим", command=lambda: self.game_mode.toggle())
        self.game_button.pack(side=tk.RIGHT)

        card = ttk.Frame(page, style="Card.TFrame", padding=13)
        card.pack(fill=tk.BOTH, expand=True)
        ttk.Label(card, text="Текст", style="CardTitle.TLabel").pack(anchor="w", pady=(0, 7))
        self.text_entry = tk.Text(card, height=6, bg=FIELD, fg=TEXT, insertbackground=ACCENT,
                                  selectbackground=HOVER, selectforeground=TEXT, font=(UI_FONT, 13),
                                  relief="flat", padx=12, pady=10, wrap="word", highlightthickness=1,
                                  highlightbackground=LINE, highlightcolor=ACCENT, undo=True)
        self.text_entry.pack(fill=tk.BOTH, expand=True)
        self.text_entry.bind('<Return>', self._on_enter)

        actions = ttk.Frame(page)
        actions.pack(fill=tk.X, pady=(12, 10))
        self.speak_btn = ttk.Button(actions, text="Озвучить", style="Accent.TButton", command=self._speak)
        self.speak_btn.pack(side=tk.LEFT)
        self.stop_btn = ttk.Button(actions, text="Остановить", command=self._stop)
        self.stop_btn.pack(side=tk.LEFT, padx=7)
        self.bindings_toggle_btn = ttk.Button(actions, command=self._toggle_bindings)
        self.bindings_toggle_btn.pack(side=tk.RIGHT)

        self.quick_hint = ttk.Label(page, style="Muted.TLabel")
        self.quick_hint.pack(anchor="w")

    def _build_settings_page(self):
        page = self.page_settings
        toolbar = ttk.Frame(page)
        toolbar.pack(fill=tk.X, pady=(0, 12))
        ttk.Label(toolbar, text="Настройки", style="Title.TLabel").pack(side=tk.LEFT)
        ttk.Button(toolbar, text="Обновить правила", command=self._reload_replacements).pack(side=tk.RIGHT)
        ttk.Button(toolbar, text="Открыть файл правил", command=self._open_replacements).pack(side=tk.RIGHT, padx=7)
        voice = ttk.Frame(page, style="Card.TFrame", padding=(13, 10))
        voice.pack(fill=tk.X, pady=(0, 10))
        voice.columnconfigure((0, 1, 2), weight=1, uniform="voice")
        ttk.Label(voice, text="Синтез речи", style="CardTitle.TLabel").grid(row=0, columnspan=3, sticky="w", pady=(0, 7))
        self.language_var = tk.StringVar()
        self.voice_var = tk.StringVar()
        self.language_combo = self._setting_combo(voice, "Язык", self.language_var, list(self.engine.LANGUAGES),
                                                   self._on_language_change, 1, 0, (0, 6))
        self.model_var = tk.StringVar()
        ttk.Label(voice, text="Модель Silero", style="CardMuted.TLabel").grid(row=1, column=1, sticky="w", padx=6)
        ttk.Label(voice, textvariable=self.model_var, style="Card.TLabel").grid(row=2, column=1, sticky="w", padx=6)
        self.voice_combo = self._setting_combo(voice, "Голос", self.voice_var, [], self._on_voice_change, 1, 2, (6, 0))

        audio = ttk.Frame(page, style="Card.TFrame", padding=(13, 10))
        audio.pack(fill=tk.X)
        audio.columnconfigure(0, weight=1)
        ttk.Label(audio, text="Маршрутизация звука", style="CardTitle.TLabel").grid(row=0, sticky="w", pady=(0, 7))
        self.device_var = tk.StringVar()
        names = [f"{index}: {name}" for index, name in self.audio_devices]
        self.device_combo = self._setting_combo(audio, "Основной выход", self.device_var, names, self._on_device_change, 1, 0)
        for position, (_, name) in enumerate(self.audio_devices):
            if 'cable' in name.lower() or 'vb' in name.lower():
                self.device_combo.current(position)
                break
        else:
            if names:
                self.device_combo.current(0)

        self.monitor_enabled_var = tk.BooleanVar(value=self.settings.get("monitor_enabled", False))
        self.monitor_checkbox = ttk.Checkbutton(audio, text="Слышать озвучивание в наушниках или динамиках",
                                                 style="Card.TCheckbutton", variable=self.monitor_enabled_var,
                                                 command=self._on_monitor_toggle)
        self.monitor_checkbox.grid(row=3, sticky="w", pady=(9, 0))
        self.monitor_details = ttk.Frame(audio, style="Card.TFrame")
        self.monitor_details.grid(row=4, sticky="ew", pady=(7, 0))
        self.monitor_details.columnconfigure(0, weight=1)
        self.monitor_details.columnconfigure(1, weight=1)
        self.monitor_device_var = tk.StringVar()
        self.monitor_device_combo = self._setting_combo(self.monitor_details, "Выход для прослушивания",
                                                         self.monitor_device_var, names,
                                                         self._on_monitor_device_change, 0, 0, (0, 12))
        monitor_volume = self.settings.get("monitor_volume", 80)
        self.monitor_volume_var = tk.IntVar(value=monitor_volume)
        self.monitor_volume_value_label = ttk.Label(self.monitor_details, text=f"Громкость · {monitor_volume}%",
                                                     style="CardMuted.TLabel")
        self.monitor_volume_value_label.grid(row=0, column=1, sticky="w", pady=(0, 4))
        self.monitor_volume_slider = ttk.Scale(self.monitor_details, from_=0, to=100, variable=self.monitor_volume_var,
                                               orient=tk.HORIZONTAL, command=self._on_monitor_volume_change)
        self.monitor_volume_slider.grid(row=1, column=1, sticky="ew")
        ttk.Label(page, text="Для Discord выбери виртуальный кабель как устройство ввода.",
                  style="Muted.TLabel", wraplength=580).pack(anchor="w", pady=(10, 0))

    @staticmethod
    def _setting_combo(parent, label, variable, values, on_change, row, column, padding=0):
        ttk.Label(parent, text=label, style="CardMuted.TLabel").grid(row=row, column=column, sticky="w",
                                                                    padx=padding, pady=(0, 4))
        combo = ttk.Combobox(parent, textvariable=variable, values=values, state="readonly", width=1)
        combo.grid(row=row + 1, column=column, sticky="ew", padx=padding)
        combo.bind('<<ComboboxSelected>>', on_change)
        return combo

    def _build_bindings_page(self):
        page = self.page_bindings
        top = ttk.Frame(page)
        top.pack(fill=tk.X, pady=(0, 12))
        ttk.Label(top, text="Бинды на фразы", style="Title.TLabel").pack(side=tk.LEFT)
        self.bindings_lang_label = ttk.Label(top, style="Muted.TLabel")
        self.bindings_lang_label.pack(side=tk.RIGHT)

        outer = ttk.Frame(page, style="Card.TFrame", padding=10)
        outer.pack(fill=tk.BOTH, expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(0, weight=1)
        self.bindings_canvas = tk.Canvas(outer, bg=CARD, highlightthickness=0, bd=0)
        scrollbar = ttk.Scrollbar(outer, orient="vertical", command=self.bindings_canvas.yview)
        self.bindings_container = ttk.Frame(self.bindings_canvas, style="Card.TFrame")
        self.bindings_canvas_window = self.bindings_canvas.create_window((0, 0), window=self.bindings_container, anchor="nw")
        self.bindings_container.bind("<Configure>", lambda event: self.bindings_canvas.configure(
            scrollregion=self.bindings_canvas.bbox("all")))
        self.bindings_canvas.bind("<Configure>", lambda event: self.bindings_canvas.itemconfigure(
            self.bindings_canvas_window, width=event.width))
        self.bindings_canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        attach_scrollbar(self.bindings_canvas, scrollbar)
        self.root.bind("<MouseWheel>", self._scroll_bindings, add=True)
        ttk.Button(page, text="Добавить бинд", style="Accent.TButton", command=self._add_binding_inline).pack(anchor="w", pady=(12, 0))

    def _scroll_bindings(self, event):
        if self.settings.get("current_tab") == "bindings":
            self.bindings_canvas.yview_scroll(int(-event.delta / 120), "units")
            return "break"


    def _open_replacements(self):
        is_english = self.engine.get_language_code(self.language_var.get()) == "en"
        rules = self.replacements_en if is_english else self.replacements
        try:
            os.startfile(os.path.abspath(rules.filename))
        except OSError as exc:
            messagebox.showerror("Правила замен", f"Не удалось открыть {rules.filename}.\n{exc}", parent=self.root)

    def _reload_replacements(self):
        """Перезагружает правила замены"""
        self.replacements.load()
        self.replacements_en.load()
        messagebox.showinfo("Готово",
            f"Правила перезагружены\n"
            f"Русские: {len(self.replacements.rules)}\n"
            f"Английские: {len(self.replacements_en.rules)}")
            
        # ===== РАБОТА С БИНДАМИ =====
    def _get_current_bindings(self):
        """Возвращает список биндов для текущего языка"""
        lang = self.language_var.get()
        all_bindings = self.settings.get("bindings", {})
        if lang not in all_bindings:
            all_bindings[lang] = []
            self.settings["bindings"] = all_bindings
        return all_bindings[lang]
    
    def _save_bindings(self, bindings_list):
        """Сохраняет бинды для текущего языка"""
        lang = self.language_var.get()
        all_bindings = self.settings.get("bindings", {})
        all_bindings[lang] = bindings_list
        self.settings["bindings"] = all_bindings
        self.settings_manager.save(self.settings)
    
    def _register_bindings(self):
        for hotkey in self._binding_hotkeys:
            keyboard.remove_hotkey(hotkey)
        self._binding_hotkeys.clear()
        if not self.settings.get("bindings_enabled", True):
            return

        numpad = {f"num {number}": scan for number, scan in enumerate((82, 79, 80, 81, 75, 76, 77, 71, 72, 73))}
        for binding in self._get_current_bindings():
            key = binding.get("key", "").strip()
            text = binding.get("text", "").strip()
            if not key or not text or key.replace(" ", "").lower() in {"ctrl+enter", "enter+ctrl"}:
                continue
            try:
                hotkey = keyboard.add_hotkey(numpad.get(key, key),
                                             lambda phrase=text: self.root.after(0, self._play_binding, phrase))
                self._binding_hotkeys.append(hotkey)
            except Exception as exc:
                print(f"Ошибка бинда {key}: {exc}")

    def _toggle_bindings(self):
        self.settings["bindings_enabled"] = not self.settings.get("bindings_enabled", True)
        self.settings_manager.save(self.settings)
        self._update_bindings_button()
        self._register_bindings()

    def _update_bindings_button(self):
        enabled = self.settings.get("bindings_enabled", True)
        self.bindings_toggle_btn.config(text=f"Бинды · {'вкл' if enabled else 'выкл'}",
                                        style="Accent.TButton" if enabled else "TButton")

    def _play_binding(self, text):
        if self.game_mode.chat_open:
            return
        error = self._request_speech(text)
        if error and not self._speech_requests:
            self.status_label.config(text=error)

    def _refresh_bindings_list(self):
        """Обновляет список биндов в интерфейсе (inline + автосохранение)"""
        # Очищаем список
        for widget in self.bindings_container.winfo_children():
            widget.destroy()
        
        bindings = self._get_current_bindings()
        
        # Заголовок таблицы
        header_row = tk.Frame(self.bindings_container, bg=CARD)
        header_row.pack(fill=tk.X, pady=(0, 5))
        
        tk.Label(header_row, text="Клавиша", bg=CARD, fg=ACCENT,
                 font=(UI_FONT, 9, 'bold'), width=14, anchor='w').pack(side=tk.LEFT, padx=5)
        tk.Label(header_row, text="Фраза", bg=CARD, fg=ACCENT,
                 font=(UI_FONT, 9, 'bold'), anchor='w').pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
        tk.Label(header_row, text="", bg=CARD, width=4).pack(side=tk.RIGHT, padx=5)
        
        # Разделитель
        tk.Frame(self.bindings_container, bg=LINE, height=1).pack(fill=tk.X, pady=(0, 5))
        
        # Если биндов нет — показываем подсказку
        if not bindings:
            tk.Label(
                self.bindings_container,
                text="Пока нет биндов. Нажмите «+ Добавить бинд» ниже.",
                bg=CARD, fg=MUTED,
                font=(UI_FONT, 10), pady=20
            ).pack()
            return
        
        # Строки биндов с полями ввода
        for i, binding in enumerate(bindings):
            row = tk.Frame(self.bindings_container, bg=CARD)
            row.pack(fill=tk.X, pady=3)
            
            # ===== ПЕРЕМЕННЫЕ ДЛЯ ПОЛЕЙ =====
            key_var = tk.StringVar(value=binding.get("key", ""))
            text_var = tk.StringVar(value=binding.get("text", ""))
            
            # ===== ФУНКЦИЯ АВТОСОХРАНЕНИЯ =====
            def make_save_handler(idx, kv, tv):
                def save_binding(*args):
                    new_key = kv.get().strip()
                    new_text = tv.get().strip()
                    
                    current = self._get_current_bindings()
                    if idx >= len(current):
                        return
                    
                    # Проверяем, изменилось ли что-то
                    old_key = current[idx].get("key", "")
                    old_text = current[idx].get("text", "")
                    if old_key == new_key and old_text == new_text:
                        return
                    
                    # Проверка конфликта клавиш (если новая клавиша не пустая)
                    if new_key:
                        for j, b in enumerate(current):
                            if j != idx and b.get("key", "").lower() == new_key.lower():
                                messagebox.showwarning("Конфликт",
                                    f"Клавиша {new_key} уже используется для:\n«{b.get('text')}»")
                                kv.set(old_key)
                                return
                    
                    # Сохраняем
                    current[idx] = {"key": new_key, "text": new_text}
                    self._save_bindings(current)
                    self._register_bindings()
                    print(f"💾 Сохранён бинд #{idx}: {new_key or '(пусто)'} → {new_text[:30] or '(пусто)'}")
                return save_binding
            
            save_handler = make_save_handler(i, key_var, text_var)
            
            # ===== ПОЛЕ КЛАВИШИ =====
            key_entry = tk.Entry(
                row, textvariable=key_var,
                font=('Consolas', 10),
                bg=FIELD, fg=ACCENT,
                insertbackground=ACCENT, selectbackground=HOVER, selectforeground=TEXT,
                highlightthickness=1, highlightbackground=LINE, highlightcolor=ACCENT,
                relief=tk.FLAT, width=14
            )
            key_entry.pack(side=tk.LEFT, padx=5, ipady=4)
            
            # Таблица keycode -> английское имя (для независимости от раскладки)
            keycode_to_name = {
                # Буквы A-Z (keycode 65-90)
                65: 'a', 66: 'b', 67: 'c', 68: 'd', 69: 'e', 70: 'f', 71: 'g',
                72: 'h', 73: 'i', 74: 'j', 75: 'k', 76: 'l', 77: 'm', 78: 'n',
                79: 'o', 80: 'p', 81: 'q', 82: 'r', 83: 's', 84: 't', 85: 'u',
                86: 'v', 87: 'w', 88: 'x', 89: 'y', 90: 'z',
                # Цифры верхнего ряда (keycode 48-57)
                48: '0', 49: '1', 50: '2', 51: '3', 52: '4',
                53: '5', 54: '6', 55: '7', 56: '8', 57: '9',
                # Функциональные клавиши (112-123)
                112: 'f1', 113: 'f2', 114: 'f3', 115: 'f4',
                116: 'f5', 117: 'f6', 118: 'f7', 119: 'f8',
                120: 'f9', 121: 'f10', 122: 'f11', 123: 'f12',
            }
            
            # Ловим нажатие клавиши в поле клавиши
            def make_key_handler(var, save_cb):
                def on_key_press(event):
                    keysym = event.keysym.lower()
                    keycode = event.keycode
                    
                    # Игнорируем модификаторы и служебные клавиши
                    if keysym in ('control_l', 'control_r', 'shift_l', 'shift_r',
                                  'alt_l', 'alt_r', 'super_l', 'super_r',
                                  'caps_lock', 'num_lock', 'escape', 'return', 'tab',
                                  'backspace', 'delete', 'insert', 'home', 'end',
                                  'prior', 'next', 'up', 'down', 'left', 'right'):
                        return "break"
                    
                    # ===== NUMPAD (keycode 96-105) =====
                    if 96 <= keycode <= 105:
                        num = keycode - 96
                        var.set(f"num {num}")
                        save_cb()
                        return "break"
                    
                    # ===== ВСЕ ОСТАЛЬНЫЕ КЛАВИШИ =====
                    # Используем keycode для независимости от раскладки
                    if keycode in keycode_to_name:
                        var.set(keycode_to_name[keycode])
                    else:
                        # Fallback — keysym (для экзотических клавиш)
                        var.set(keysym)
                    
                    # Автосохранение
                    save_cb()
                    return "break"
                return on_key_press
            
            key_entry.bind('<KeyPress>', make_key_handler(key_var, save_handler))
            
            # ===== ПОЛЕ ТЕКСТА =====
            text_entry = tk.Entry(
                row, textvariable=text_var,
                font=(UI_FONT, 10),
                bg=FIELD, fg=TEXT,
                insertbackground=ACCENT, selectbackground=HOVER, selectforeground=TEXT,
                highlightthickness=1, highlightbackground=LINE, highlightcolor=ACCENT,
                relief=tk.FLAT
            )
            text_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5, ipady=4)
            
            # ===== ЖИВОЕ АВТОСОХРАНЕНИЕ =====
            # Сохраняем на каждое изменение текста (посимвольно)
            text_var.trace_add('write', lambda *args, cb=save_handler: cb())
            
            # Дополнительно: сохранение по Enter
            text_entry.bind('<Return>', lambda e, cb=save_handler: (cb(), "break")[1])
            
            # ===== КНОПКА УДАЛИТЬ =====
            def make_delete_handler(idx):
                def delete_binding():
                    current = self._get_current_bindings()
                    if 0 <= idx < len(current):
                        removed = current.pop(idx)
                        self._save_bindings(current)
                        self._register_bindings()
                        self._refresh_bindings_list()
                        print(f"🗑 Удалён бинд: {removed.get('key')}")
                return delete_binding
            
            ttk.Button(row, text="Удалить", style="Danger.TButton",
                       command=make_delete_handler(i)).pack(side=tk.RIGHT, padx=2)
    
    
    def _add_binding_inline(self):
        """Добавляет пустой бинд в список (inline)"""
        bindings = self._get_current_bindings()
        bindings.append({"key": "", "text": ""})
        self._save_bindings(bindings)
        self._refresh_bindings_list()
        print("➕ Добавлена пустая строка для бинда")
    
    # ===== Обработчики =====
    def _switch_tab(self, tab_name):
        if tab_name not in self.pages:
            tab_name = "main"
        for name, page in self.pages.items():
            active = name == tab_name
            self.tabs[name].config(bg=CARD if active else HEADER, fg=ACCENT if active else MUTED,
                                   highlightbackground=LINE if active else HEADER)
            if not active:
                page.pack_forget()
        self.pages[tab_name].pack(fill=tk.BOTH, expand=True)
        if tab_name == "bindings":
            self._refresh_bindings_list()
            self.bindings_lang_label.config(text=self.language_var.get())
        self.settings["current_tab"] = tab_name
        self.settings_manager.save(self.settings)

    def _toggle_monitor_fields(self):
        if self.monitor_enabled_var.get():
            self.monitor_details.grid()
        else:
            self.monitor_details.grid_remove()

    def _on_monitor_toggle(self):
        self._toggle_monitor_fields()
        self._save_settings()
    
    def _on_monitor_device_change(self, event=None):
        self._save_settings()
    
    def _on_monitor_volume_change(self, value):
        # Обновляем число рядом со слайдером
        self.monitor_volume_value_label.config(text=f"Громкость · {int(float(value))}%")
        self._save_settings()
    
    def _apply_saved_settings(self):
        """Восстановление настроек"""
        # Язык
        saved_lang = self.settings.get("language", "Русский")
        self.language_var.set(saved_lang if saved_lang in self.engine.LANGUAGES else "Русский")
        self.model_var.set(self.engine.get_model_id(self.language_var.get()))
        self._update_voices(preferred_name=self.settings.get("voice", ""))
        
        # Основное устройство
        saved_device = self.settings.get("device", "")
        if saved_device:
            device_names = self.device_combo['values']
            for i, name in enumerate(device_names):
                if saved_device in name:
                    self.device_combo.current(i)
                    break
        
        # Устройство прослушивания
        saved_monitor_device = self.settings.get("monitor_device", "")
        if saved_monitor_device:
            device_names = self.monitor_device_combo['values']
            for i, name in enumerate(device_names):
                if saved_monitor_device in name:
                    self.monitor_device_combo.current(i)
                    break
        else:
            if self.monitor_device_combo['values']:
                self.monitor_device_combo.current(0)
        
        # Обновляем состояние кнопки биндов
        if hasattr(self, 'bindings_toggle_btn'):
            self._update_bindings_button()
        # Регистрируем бинды после восстановления языка
        self._register_bindings()
        self._refresh_bindings_list()
        self.bindings_lang_label.config(text=self.language_var.get())
    
    def _save_settings(self):
        self.settings["language"] = self.language_var.get()
        self.settings["voice"] = self.voice_var.get()
        self.settings["device"] = self.device_var.get()
        self.settings["window_geometry"] = self.root.geometry()
        self.settings["monitor_enabled"] = self.monitor_enabled_var.get()
        self.settings["monitor_device"] = self.monitor_device_var.get()
        self.settings["monitor_volume"] = self.monitor_volume_var.get()
        self.settings_manager.save(self.settings)
    
    def _on_language_change(self, event=None):
        """Смена языка — обновляем голоса и загружаем модель"""
        if self.lang_loading:
            messagebox.showwarning("Подождите", "Модель ещё загружается...")
            return
        
        lang_display = self.language_var.get()
        self.model_var.set(self.engine.get_model_id(lang_display))
        self._update_voices()
        
        self._save_settings()
        
        # ===== ПЕРЕРЕГИСТРИРУЕМ БИНДЫ ДЛЯ НОВОГО ЯЗЫКА =====
        # Это делается ВСЕГДА, независимо от того, загружена модель или нет
        self.engine.current_language_display = lang_display
        self._register_bindings()
        self.game_mode.language_changed()
        
        if hasattr(self, 'bindings_lang_label'):
            self.bindings_lang_label.config(text=lang_display)
        if self.settings.get("current_tab") == "bindings":
            self._refresh_bindings_list()
        
        self._load_selected_model()

    def _update_voices(self, preferred_name=None):
        voices = self.engine.get_voices(self.language_var.get())
        self.voice_combo.config(values=list(voices))
        if preferred_name not in voices:
            preferred_name = next(iter(voices))
        self.voice_var.set(preferred_name)
        self.engine.current_speaker = voices[preferred_name]

    def _load_selected_model(self):
        language, model_id = self.language_var.get(), self.model_var.get()
        self.engine.current_language_display = language
        if self.engine.is_loaded(model_id):
            self._finish_model_load(model_id, None)
            return
        self.lang_loading = True
        for combo in (self.language_combo, self.voice_combo):
            combo.config(state="disabled")
        self.status_label.config(text=f"Загрузка {model_id}…", foreground=WARNING)
        self.progress.pack(side=tk.RIGHT, padx=(12, 0))
        self.progress.start()
        threading.Thread(target=self._load_model_async, args=(language, model_id), daemon=True).start()

    def _on_voice_change(self, event=None):
        voices = self.engine.get_voices(self.language_var.get())
        voice_name = self.voice_var.get()
        if voice_name in voices:
            self.engine.current_speaker = voices[voice_name]
        self._save_settings()
    
    def _on_device_change(self, event=None):
        self._save_settings()
    
    def _get_selected_device_id(self):
        sel = self.device_var.get()
        if not sel:
            return None
        try:
            return int(sel.split(':')[0])
        except:
            return None
    
    def _get_monitor_device_id(self):
        sel = self.monitor_device_var.get()
        if not sel:
            return None
        try:
            return int(sel.split(':')[0])
        except:
            return None
    
    def _load_model_async(self, language_display, model_id):
        error = None
        try:
            self.engine.load_model(language_display, model_id=model_id)
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        self._model_results.put((model_id, error))

    def _finish_model_load(self, model_id, error):
        self.lang_loading = False
        self.progress.stop()
        self.progress.pack_forget()
        self.language_combo.config(state="readonly")
        self.voice_combo.config(state="readonly")
        if error is None:
            self.status_label.config(text=f"✓ {model_id} готова", foreground=ACCENT)
        else:
            self.status_label.config(text=f"Ошибка загрузки {model_id}", foreground=DANGER)
            self.root.after(0, lambda: messagebox.showerror(
                "Модель Silero", f"Не удалось загрузить {model_id}.\n\n{error}", parent=self.root))
    
    def _on_enter(self, event):
        if event.state & 0x4:
            return "break"
        if event.state & 0x1:
            return
        self._speak()
        if self.opened_by_hotkey and self.previous_window:
            try:
                win32gui.SetForegroundWindow(self.previous_window)
            except Exception as e:
                print(f"Не удалось вернуть фокус: {e}")
            self.opened_by_hotkey = False
        return "break"
    
    def _on_escape(self, event):
        prev = self.previous_window
        self.opened_by_hotkey = False
        self.root.withdraw()
        if prev:
            try:
                win32gui.SetForegroundWindow(prev)
            except Exception as e:
                print(f"Не удалось вернуть фокус по Escape: {e}")
        return "break"
    
    def _speak(self):
        if self._speech_requests:
            return
        text = self.text_entry.get("1.0", tk.END).strip()
        if not text:
            return
        error = self._request_speech(text)
        if error:
            messagebox.showwarning("Озвучивание", error)
        else:
            self.text_entry.delete("1.0", tk.END)

    def _request_speech(self, text, interrupt=False, *, enqueue=False):
        device = self._get_selected_device_id()
        if device is None:
            return "Выберите аудиоустройство"
        language = self.language_var.get()
        model_id = self.model_var.get()
        if not self.engine.is_loaded(model_id):
            return f"Модель {model_id} ещё не загружена"
        monitor = self._get_monitor_device_id() if self.monitor_enabled_var.get() else None
        request = SpeechRequest(text, language, self.engine.current_speaker, device, monitor,
                                self.monitor_volume_var.get() / 100, model_id=model_id)
        if not self.playback.submit(request, interrupt, enqueue=enqueue):
            return "Озвучивание уже идёт"
        if interrupt:
            self._speech_requests.clear()
        if not self._speech_requests:
            self.status_label.config(text="🔄 Генерация речи…", foreground=WARNING)
        self._speech_requests.add(request)
        self.speak_btn.config(state=tk.DISABLED)
        return None

    def _synthesize_speech(self, request):
        language_code = self.engine.get_language_code(request.language)
        if language_code == "ru":
            text = add_emotion_tags(number_to_words(request.text), self.replacements, language="ru")
        else:
            replacements = self.replacements_en if language_code == "en" else None
            text = add_emotion_tags(request.text, replacements, language=language_code)
        return self.engine.synthesize(text, speaker=request.speaker, language_display=request.language,
                                      model_id=request.model_id)

    def _poll_playback(self):
        try:
            model_result = self._model_results.get_nowait()
        except Empty:
            pass
        else:
            self._finish_model_load(*model_result)
        for request, status, error in self.playback.drain():
            if request not in self._speech_requests:
                continue
            if status == "generating":
                self.status_label.config(text="🔄 Генерация речи…", foreground=WARNING)
                continue
            if status == "playing":
                self.status_label.config(text="🔊 Воспроизведение…")
                continue
            self._speech_requests.remove(request)
            if self._speech_requests:
                continue
            self.speak_btn.config(state=tk.NORMAL)
            if error:
                self.status_label.config(text=f"Ошибка: {error}", foreground=DANGER)
            else:
                self.status_label.config(text="✓ Готово", foreground=ACCENT)
        self._playback_timer = self.root.after(25, self._poll_playback)

    def _stop(self):
        self.playback.stop()
        self._speech_requests.clear()
        self.speak_btn.config(state=tk.NORMAL)
        self.status_label.config(text="⏹ Остановлено", foreground=WARNING)

    def _on_closing(self):
        self._save_settings()
        self.game_mode.close()
        self.root.after_cancel(self._playback_timer)
        self.playback.close()
        keyboard.unhook_all_hotkeys()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = TTS_App(root)
    root.mainloop()
