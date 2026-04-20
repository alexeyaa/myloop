#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import collections
import dataclasses
import json
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pystray
from PIL import Image, ImageDraw

CONFIG_PATH = Path(sys.argv[0]).with_suffix(".json")

# ─────────────────────────────────────────────────────────────
# Автоустановка customtkinter
# ─────────────────────────────────────────────────────────────
def _import_ctk():
    try:
        import customtkinter as ctk
        return ctk
    except ImportError:
        print("[setup] customtkinter не найден, устанавливаю...", flush=True)
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "customtkinter"],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        import customtkinter as ctk
        return ctk


# ─────────────────────────────────────────────────────────────
# Логирование
# ─────────────────────────────────────────────────────────────
_log_buf: collections.deque[str] = collections.deque(maxlen=500)
_log_lock = threading.Lock()
_log_listener_lock = threading.Lock()
_log_listener = None   # LogWindow | None


def log(msg: str, prefix: str = ""):
    tag = f"[{prefix}] " if prefix else ""
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {tag}{msg}"
    print(line, flush=True)
    with _log_lock:
        _log_buf.append(line)
    with _log_listener_lock:
        w = _log_listener
    if w is not None:
        try:
            w.notify()
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────
# Конфигурация
# ─────────────────────────────────────────────────────────────
@dataclasses.dataclass
class TunnelConfig:
    name: str
    host: str
    user: str = "root"
    ssh_port: int = 22
    socks_port: int = 5086
    restart_delay: int = 5
    enabled: bool = True

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "TunnelConfig":
        valid = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in valid})


def load_config() -> list[TunnelConfig]:
    if not CONFIG_PATH.exists():
        defaults = [TunnelConfig(name="myhost.example.com", host="myhost.example.com")]
        save_config(defaults)
        return defaults
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return [TunnelConfig.from_dict(d) for d in json.load(f)]
    except Exception as e:
        log(f"[warn] Ошибка чтения конфига: {e}")
        return [TunnelConfig(name="default", host="myhost.example.com")]


def save_config(tunnels: list[TunnelConfig]):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump([t.to_dict() for t in tunnels], f, ensure_ascii=False, indent=2)
    except Exception as e:
        log(f"[warn] Ошибка сохранения конфига: {e}")


# ─────────────────────────────────────────────────────────────
# SSH-туннель
# ─────────────────────────────────────────────────────────────
class TunnelRunner:
    def __init__(self, cfg: TunnelConfig):
        self.cfg = cfg
        self._exit    = threading.Event()
        self._restart = threading.Event()
        self._lock    = threading.Lock()
        self._connected = False
        self._since: float | None = None
        self._thread  = threading.Thread(target=self._loop, daemon=True, name=cfg.name)

    def start(self):
        if self.cfg.enabled:
            self._thread.start()

    def stop(self):
        self._exit.set()

    def restart(self):
        self._restart.set()

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._connected

    def uptime(self) -> str:
        with self._lock:
            since = self._since
        if since is None:
            return "—"
        s = int(time.time() - since)
        return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"

    def _set_connected(self, value: bool):
        with self._lock:
            self._connected = value
            self._since = time.time() if value else None
        _refresh_tray_icon()

    def _loop(self):
        name = self.cfg.name
        while not self._exit.is_set():
            self._set_connected(False)
            log(f"Подключение к {self.cfg.user}@{self.cfg.host}:{self.cfg.ssh_port}"
                f" (SOCKS :{self.cfg.socks_port}) ...", name)
            proc = self._start_proc()
            if proc is None:
                self._exit.set()
                break

            self._set_connected(True)

            while True:
                ret = proc.poll()
                if ret is not None:
                    try:
                        err = (proc.stderr.read() if proc.stderr else b"").decode(errors="replace").strip()
                        if err:
                            log(f"[ssh] {err}", name)
                    except Exception:
                        pass
                    log(f"SSH завершился с кодом {ret}", name)
                    break
                if self._exit.is_set() or self._restart.is_set():
                    why = "exit" if self._exit.is_set() else "restart"
                    log(f"{why} запрошен, завершаем SSH...", name)
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    try:
                        proc.wait(timeout=3)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    break
                time.sleep(0.2)

            self._set_connected(False)
            if self._exit.is_set():
                break
            if self._restart.is_set():
                self._restart.clear()
                log("Немедленный перезапуск", name)
                continue

            delay = max(0, self.cfg.restart_delay)
            log(f"Перезапуск через {delay} сек...", name)
            for _ in range(delay * 10):
                if self._exit.is_set() or self._restart.is_set():
                    break
                time.sleep(0.1)

    def _start_proc(self) -> subprocess.Popen | None:
        cmd = [
            "ssh",
            "-D", str(self.cfg.socks_port),
            "-p", str(self.cfg.ssh_port),
            "-N",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "StrictHostKeyChecking=accept-new",
            f"{self.cfg.user}@{self.cfg.host}",
        ]
        log(f"Старт: {' '.join(cmd)}", self.cfg.name)
        try:
            return subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=(
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) |
                    getattr(subprocess, "CREATE_NO_WINDOW", 0)
                ),
            )
        except FileNotFoundError:
            log("[error] ssh не найден в PATH", self.cfg.name)
            return None
        except Exception as e:
            log(f"[error] {e}", self.cfg.name)
            return None


# ─────────────────────────────────────────────────────────────
# Менеджер туннелей
# ─────────────────────────────────────────────────────────────
class TunnelManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._runners: list[TunnelRunner] = []

    @property
    def runners(self) -> list[TunnelRunner]:
        with self._lock:
            return list(self._runners)

    def load_and_start(self):
        configs = load_config()
        runners = [TunnelRunner(c) for c in configs]
        with self._lock:
            self._runners = runners
        for r in runners:
            r.start()

    def stop_all(self):
        for r in self.runners:
            r.stop()

    def apply_configs(self, configs: list[TunnelConfig]):
        """Сохранить конфиг, перезапустить все туннели с новыми настройками."""
        for r in self.runners:
            r.stop()
        save_config(configs)
        runners = [TunnelRunner(c) for c in configs]
        with self._lock:
            self._runners = runners
        for r in runners:
            r.start()
        _rebuild_tray_menu()


tunnel_manager = TunnelManager()


# ─────────────────────────────────────────────────────────────
# Трей
# ─────────────────────────────────────────────────────────────
icon: pystray.Icon | None = None
_app_exit = threading.Event()


def _overall_status() -> str:
    runners = [r for r in tunnel_manager.runners if r.cfg.enabled]
    if not runners:
        return "disabled"
    n = sum(1 for r in runners if r.connected)
    if n == len(runners):
        return "ok"
    return "partial" if n > 0 else "none"


def _make_tray_image() -> Image.Image:
    colors = {
        "ok":       ((30, 180, 60, 255),   (20, 130, 40, 255)),
        "partial":  ((210, 160, 20, 255),  (160, 120, 10, 255)),
        "none":     ((210, 50, 40, 255),   (160, 30, 20, 255)),
        "disabled": ((110, 110, 110, 255), (70, 70, 70, 255)),
    }
    fill, ring = colors.get(_overall_status(), colors["none"])
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((4, 4, 60, 60), fill=fill, outline=ring, width=3)
    d.rectangle((22, 26, 42, 32), fill=(255, 255, 255, 200))
    d.rectangle((22, 36, 42, 42), fill=(255, 255, 255, 200))
    return img


def _tray_tooltip() -> str:
    lines = ["MyLoop"]
    for r in tunnel_manager.runners:
        dot = "●" if r.connected else "○"
        up  = f"  uptime {r.uptime()}" if r.connected else ""
        lines.append(f"{dot} {r.cfg.name}  →  SOCKS :{r.cfg.socks_port}{up}")
    return "\n".join(lines)


def _refresh_tray_icon():
    if icon is None:
        return
    try:
        icon.icon  = _make_tray_image()
        icon.title = _tray_tooltip()
    except Exception:
        pass


def _restart_cb(runner: TunnelRunner):
    def cb(icon, item):
        runner.restart()
    return cb


def _make_tray_menu() -> pystray.Menu:
    items: list = [
        pystray.MenuItem("Настройки...", lambda *_: open_settings_window()),
        pystray.MenuItem("Открыть лог",  lambda *_: open_log_window()),
        pystray.Menu.SEPARATOR,
    ]
    for r in tunnel_manager.runners:
        runner = r
        dot = "●" if r.connected else "○"
        items.append(pystray.MenuItem(
            f"{dot}  {r.cfg.name}",
            pystray.Menu(
                pystray.MenuItem("Перезапустить", _restart_cb(runner)),
            ),
        ))
    items += [
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Выход", on_exit),
    ]
    return pystray.Menu(*items)


def _rebuild_tray_menu():
    if icon is None:
        return
    try:
        icon.menu = _make_tray_menu()
        icon.update_menu()
    except Exception:
        pass


def on_exit(_icon=None, _item=None):
    log("[ui] Выход")
    _app_exit.set()
    tunnel_manager.stop_all()
    _gui_call(lambda: _gui_root.quit() if _gui_root else None)
    if _icon:
        try:
            _icon.stop()
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────
# GUI-поток (единый, все окна — CTkToplevel)
# ─────────────────────────────────────────────────────────────
_gui_root = None
_gui_ready = threading.Event()
_gui_wins_lock = threading.Lock()
_gui_log_win      = None   # LogWindow | None
_gui_settings_win = None   # SettingsWindow | None


def _gui_call(fn):
    """Запланировать fn() в GUI-потоке. Безопасно из любого потока."""
    if _gui_root is not None:
        _gui_root.after(0, fn)


def _gui_thread_main():
    global _gui_root
    ctk = _import_ctk()
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")
    root = ctk.CTk()
    root.withdraw()   # скрытое корневое окно
    _gui_root = root
    _gui_ready.set()
    root.mainloop()


# ─────────────────────────────────────────────────────────────
# Окно лога
# ─────────────────────────────────────────────────────────────
class LogWindow:
    def __init__(self, root):
        import customtkinter as ctk
        self._win = ctk.CTkToplevel(root)
        self._win.title("MyLoop — лог")
        self._win.geometry("860x500")
        self._win.protocol("WM_DELETE_WINDOW", self._on_close)

        toolbar = ctk.CTkFrame(self._win, fg_color="transparent")
        toolbar.pack(fill="x", padx=8, pady=(8, 0))
        self._wrap_var = ctk.StringVar(value="none")
        wrap_btn = ctk.CTkCheckBox(
            toolbar, text="Перенос строк",
            variable=self._wrap_var, onvalue="word", offvalue="none",
            command=self._toggle_wrap,
        )
        wrap_btn.pack(side="left")

        tb = ctk.CTkTextbox(self._win, font=("Consolas", 11), wrap="none", activate_scrollbars=True)
        tb.pack(fill="both", expand=True, padx=8, pady=(4, 8))
        tb.configure(state="disabled")
        self._tb = tb

        self._text = tb._textbox
        self._text.tag_config("ok",    foreground="#4ec94e")
        self._text.tag_config("warn",  foreground="#e0c060")
        self._text.tag_config("error", foreground="#f04040")
        self._text.tag_config("dim",   foreground="#777777")

        self._pending  = threading.Event()
        self._last_len = 0
        self._flush_all()
        self._poll()

    def _toggle_wrap(self):
        self._tb.configure(wrap=self._wrap_var.get())

    def notify(self):
        self._pending.set()

    def lift(self):
        self._win.after(0, lambda: (self._win.lift(), self._win.focus_force()))

    def _poll(self):
        if self._pending.is_set():
            self._pending.clear()
            self._flush_new()
        self._win.after(200, self._poll)

    def _flush_all(self):
        with _log_lock:
            lines = list(_log_buf)
        self._last_len = len(lines)
        self._append_lines(lines)

    def _flush_new(self):
        with _log_lock:
            lines = list(_log_buf)
        new = lines[self._last_len:]
        self._last_len = len(lines)
        self._append_lines(new)

    def _append_lines(self, lines: list[str]):
        if not lines:
            return
        self._text.configure(state="normal")
        for line in lines:
            self._text.insert("end", line + "\n", self._classify(line))
        self._text.configure(state="disabled")
        self._text.see("end")

    @staticmethod
    def _classify(line: str) -> str:
        low = line.lower()
        if "[error]" in low:    return "error"
        if "[warn]" in low:     return "warn"
        if "подключен" in low:  return "ok"
        return ""

    def _on_close(self):
        global _gui_log_win
        with _gui_wins_lock:
            _gui_log_win = None
        with _log_listener_lock:
            global _log_listener
            _log_listener = None
        self._win.destroy()


def open_log_window(*_):
    def _open():
        global _gui_log_win, _log_listener
        with _gui_wins_lock:
            if _gui_log_win is not None:
                _gui_log_win.lift()
                return
            w = LogWindow(_gui_root)
            _gui_log_win = w
        with _log_listener_lock:
            _log_listener = w
    _gui_call(_open)


# ─────────────────────────────────────────────────────────────
# Окно настроек
# ─────────────────────────────────────────────────────────────
class SettingsWindow:
    def __init__(self, root):
        import customtkinter as ctk
        self._ctk = ctk
        self._win = ctk.CTkToplevel(root)
        self._win.title("MyLoop — настройки")
        self._win.geometry("760x480")
        self._win.resizable(False, False)
        self._win.protocol("WM_DELETE_WINDOW", self._on_close)

        self._selected: int | None = None
        self._rows: list = []

        self._build_ui(ctk)
        self._rebuild_list()
        self._poll_status()

    def lift(self):
        self._win.after(0, lambda: (self._win.lift(), self._win.focus_force()))

    # ── UI ──────────────────────────────────────────────────
    def _build_ui(self, ctk):
        # Левая панель
        left = ctk.CTkFrame(self._win, width=210)
        left.pack(side="left", fill="y", padx=(10, 0), pady=10)
        left.pack_propagate(False)

        ctk.CTkLabel(left, text="Туннели", font=("", 13, "bold")).pack(pady=(8, 4), padx=8, anchor="w")

        self._list_frame = ctk.CTkScrollableFrame(left)
        self._list_frame.pack(fill="both", expand=True, padx=6, pady=(0, 4))

        btn_row = ctk.CTkFrame(left, fg_color="transparent")
        btn_row.pack(fill="x", padx=6, pady=(0, 8))
        ctk.CTkButton(btn_row, text="＋ Добавить", width=95, command=self._add).pack(side="left", padx=(0, 4))
        ctk.CTkButton(btn_row, text="− Удалить", width=95,
                      fg_color="#7B2020", hover_color="#5B1010",
                      command=self._delete).pack(side="left")

        # Правая панель
        right = ctk.CTkFrame(self._win)
        right.pack(side="left", fill="both", expand=True, padx=10, pady=10)

        self._v = {
            "name":    ctk.StringVar(),
            "host":    ctk.StringVar(),
            "user":    ctk.StringVar(),
            "ssh_port":ctk.StringVar(),
            "socks":   ctk.StringVar(),
            "delay":   ctk.StringVar(),
            "enabled": ctk.BooleanVar(value=True),
        }

        fields = [
            ("Название:",       "name",    300),
            ("Хост:",           "host",    300),
            ("Пользователь:",   "user",    200),
            ("SSH порт:",       "ssh_port", 90),
            ("SOCKS порт:",     "socks",    90),
            ("Задержка (сек):", "delay",    90),
        ]
        for row, (label, key, w) in enumerate(fields):
            ctk.CTkLabel(right, text=label, anchor="w").grid(
                row=row, column=0, sticky="w", padx=12, pady=5)
            ctk.CTkEntry(right, textvariable=self._v[key], width=w).grid(
                row=row, column=1, sticky="w", padx=(0, 12), pady=5)

        ctk.CTkLabel(right, text="Включено:", anchor="w").grid(
            row=6, column=0, sticky="w", padx=12, pady=5)
        ctk.CTkSwitch(right, variable=self._v["enabled"], text="").grid(
            row=6, column=1, sticky="w", pady=5)

        self._status_lbl = ctk.CTkLabel(right, text="", anchor="w",
                                        font=("", 11), text_color="#888888")
        self._status_lbl.grid(row=7, column=0, columnspan=2, sticky="w", padx=12, pady=(14, 2))

        act = ctk.CTkFrame(right, fg_color="transparent")
        act.grid(row=8, column=0, columnspan=2, sticky="w", padx=8, pady=(4, 8))
        ctk.CTkButton(act, text="Сохранить", width=130, command=self._save).pack(side="left", padx=(0, 8))
        ctk.CTkButton(act, text="Перезапустить", width=130,
                      fg_color="#1A5E35", hover_color="#134527",
                      command=self._restart_selected).pack(side="left")

    # ── Список ──────────────────────────────────────────────
    def _rebuild_list(self):
        for w in self._list_frame.winfo_children():
            w.destroy()
        self._rows.clear()
        for i, r in enumerate(tunnel_manager.runners):
            self._add_row(i, r)
        if not self._rows:
            self._selected = None
        elif self._selected is None:
            self._select(0)
        elif self._selected >= len(self._rows):
            self._select(len(self._rows) - 1)
        else:
            self._select(self._selected)

    def _add_row(self, i: int, runner: TunnelRunner):
        ctk = self._ctk
        frame = ctk.CTkFrame(self._list_frame, fg_color="transparent", cursor="hand2")
        frame.pack(fill="x", pady=2, padx=2)
        self._rows.append(frame)

        dot = ctk.CTkLabel(frame, text="●",
                           text_color="#4ec94e" if runner.connected else "#555555", width=20)
        dot.pack(side="left", padx=(4, 2))
        lbl = ctk.CTkLabel(frame, text=runner.cfg.name, anchor="w")
        lbl.pack(side="left", fill="x", expand=True, padx=(0, 4))

        for w in (frame, dot, lbl):
            w.bind("<Button-1>", lambda _, idx=i: self._select(idx))

    def _select(self, idx: int):
        self._selected = idx
        runners = tunnel_manager.runners
        if idx >= len(runners):
            return
        c = runners[idx].cfg
        self._v["name"]    .set(c.name)
        self._v["host"]    .set(c.host)
        self._v["user"]    .set(c.user)
        self._v["ssh_port"].set(str(c.ssh_port))
        self._v["socks"]   .set(str(c.socks_port))
        self._v["delay"]   .set(str(c.restart_delay))
        self._v["enabled"] .set(c.enabled)
        self._highlight(idx)

    def _highlight(self, idx: int):
        for i, row in enumerate(self._rows):
            try:
                row.configure(fg_color=("#1e3d5c" if i == idx else "transparent"))
            except Exception:
                pass

    # ── Действия ────────────────────────────────────────────
    def _add(self):
        configs = [r.cfg for r in tunnel_manager.runners]
        configs.append(TunnelConfig(name=f"tunnel-{len(configs)+1}", host=""))
        tunnel_manager.apply_configs(configs)
        self._selected = len(configs) - 1
        self._rebuild_list()

    def _delete(self):
        if self._selected is None:
            return
        configs = [r.cfg for r in tunnel_manager.runners]
        if self._selected >= len(configs):
            return
        configs.pop(self._selected)
        self._selected = None
        tunnel_manager.apply_configs(configs)
        self._rebuild_list()

    def _save(self):
        if self._selected is None:
            return
        try:
            cfg = TunnelConfig(
                name          = self._v["name"]    .get().strip() or f"tunnel-{self._selected+1}",
                host          = self._v["host"]    .get().strip(),
                user          = self._v["user"]    .get().strip() or "root",
                ssh_port      = int(self._v["ssh_port"].get()),
                socks_port    = int(self._v["socks"]   .get()),
                restart_delay = int(self._v["delay"]   .get()),
                enabled       = self._v["enabled"] .get(),
            )
        except ValueError:
            return
        configs = [r.cfg for r in tunnel_manager.runners]
        configs[self._selected] = cfg
        tunnel_manager.apply_configs(configs)
        log(f"[ui] Конфигурация '{cfg.name}' сохранена")
        self._rebuild_list()

    def _restart_selected(self):
        if self._selected is None:
            return
        runners = tunnel_manager.runners
        if self._selected < len(runners):
            runners[self._selected].restart()

    # ── Живой статус ────────────────────────────────────────
    def _poll_status(self):
        runners = tunnel_manager.runners
        # обновить точки в списке
        for i, (row, r) in enumerate(zip(self._rows, runners)):
            try:
                dot = row.winfo_children()[0]
                dot.configure(text_color="#4ec94e" if r.connected else "#555555")
                row.configure(fg_color=("#1e3d5c" if i == self._selected else "transparent"))
            except Exception:
                pass
        # обновить статус выбранного
        if self._selected is not None and self._selected < len(runners):
            r = runners[self._selected]
            if r.connected:
                self._status_lbl.configure(
                    text=f"● Подключено  |  uptime {r.uptime()}",
                    text_color="#4ec94e")
            else:
                self._status_lbl.configure(
                    text="○ Reconnecting...",
                    text_color="#888888")
        self._win.after(1000, self._poll_status)

    def _on_close(self):
        global _gui_settings_win
        with _gui_wins_lock:
            _gui_settings_win = None
        self._win.destroy()


def open_settings_window(*_):
    def _open():
        global _gui_settings_win
        with _gui_wins_lock:
            if _gui_settings_win is not None:
                _gui_settings_win.lift()
                return
            w = SettingsWindow(_gui_root)
            _gui_settings_win = w
    _gui_call(_open)


# ─────────────────────────────────────────────────────────────
# Сигналы
# ─────────────────────────────────────────────────────────────
def _install_signal_handlers():
    def _handle(_signum, _frame):
        on_exit()
    try:
        signal.signal(signal.SIGINT,  _handle)
        signal.signal(signal.SIGTERM, _handle)
    except Exception:
        pass


# ─────────────────────────────────────────────────────────────
# main
# ─────────────────────────────────────────────────────────────
def main():
    global icon
    _install_signal_handlers()

    # Запуск GUI-потока
    gui_thread = threading.Thread(target=_gui_thread_main, daemon=True)
    gui_thread.start()
    _gui_ready.wait(timeout=10)

    # Запуск туннелей
    tunnel_manager.load_and_start()

    # Трей
    icon = pystray.Icon(
        "MyLoop",
        _make_tray_image(),
        _tray_tooltip(),
        menu=_make_tray_menu(),
    )
    try:
        icon.run()
    except Exception as e:
        log(f"[warn] Трей не запустился: {e}")

    _app_exit.set()
    tunnel_manager.stop_all()
    gui_thread.join(timeout=3.0)
    log("App exited.")


if __name__ == "__main__":
    main()
