"""SecureVoice desktop app (CustomTkinter): one window, two roles.

    python -m securevoice.gui            # opens the role picker
    python -m securevoice.gui --endpoint # Laptop 1 / Laptop 3
    python -m securevoice.gui --mitm     # Laptop 2

Packaged as SecureVoice.exe / SecureVoice.app / SecureVoice (see packaging/).
"""
    
from __future__ import annotations

import json
import queue
import shutil
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

if sys.platform.startswith("linux"):          # CustomTkinter installs its font into ~/.fonts
    try:
        (Path.home() / ".fonts").mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
import customtkinter as ctk  # noqa: E402
from PIL import Image

from . import audio, icons
from .crypto_layers import (fingerprint, generate_rsa_keypair, load_private_key,
                            load_public_key, save_private_key, save_public_key)
from .node import AES_ONLY, FULL, Node
from .paths import (captures_dir, data_dir, inbox_dir, keys_dir, open_folder,
                    settings_file)

APP = "SecureVoice"
SEC_FULL = "Full (3 layers)"
SEC_AES = "AES only (1 layer)"

# ------------------------------------------------------------------ palette (light, dark)
# Cobalt on cool slate, with a coral record button.
BG = ("#e6ebf3", "#080d18")
BAR = ("#ffffff", "#0d1424")
CARD = ("#ffffff", "#111a2e")
FIELD = ("#eef2f8", "#182238")
BORDER = ("#d3dbe8", "#26324d")
TEXT = ("#0e1626", "#e8edf8")
MUTED = ("#586580", "#8c9ab8")
ACCENT = ("#1f4fd8", "#6d9bff")
ACCENT_HOVER = ("#1a41b3", "#8fb3ff")
ON_ACCENT = ("#ffffff", "#07122e")
ACCENT_SOFT = ("#dbe5ff", "#1a2a52")
SEL = ("#c5d4ff", "#2a437f")                  # selected segment / tile
SEL_HOVER = ("#b3c7ff", "#345097")
OK, OK_BG = ("#15803d", "#4ade80"), ("#dcfce7", "#10261a")
BAD, BAD_BG = ("#dc2626", "#f87171"), ("#fee2e2", "#2b1417")
WARN, WARN_BG = ("#b45309", "#fbbf24"), ("#fef3c7", "#2a2010")
REC = ("#e0412f", "#ff7a66")
REC_HOVER = ("#bf3223", "#ff9684")
HERO = ("#16358f", "#0a1224")                 # role picker side panel
HERO_TILE = ("#ffffff", "#182238")
HERO_TEXT = ("#ffffff", "#e8edf8")
HERO_MUTED = ("#b9c9f5", "#8c9ab8")
HERO_CHIP = ("#2a4cb0", "#182238")
KIND = {"ok": (OK, OK_BG), "bad": (BAD, BAD_BG), "warn": (WARN, WARN_BG), "info": (MUTED, FIELD)}


def pick(family_options: list[str]) -> str:
    import tkinter.font as tkfont
    try:
        available = set(tkfont.families())
    except Exception:
        return family_options[-1]
    return next((f for f in family_options if f in available), family_options[-1])


class Fonts:
    def __init__(self):
        sans = pick(["Bahnschrift", "Avenir Next", "Trebuchet MS", "Ubuntu", "Cantarell", "DejaVu Sans"])
        mono = pick(["JetBrains Mono", "Cascadia Code", "Consolas", "Menlo", "DejaVu Sans Mono"])
        self.hero = ctk.CTkFont(sans, 34, "bold")
        self.h1 = ctk.CTkFont(sans, 19, "bold")
        self.h2 = ctk.CTkFont(sans, 14, "bold")
        self.body = ctk.CTkFont(sans, 13)
        self.small = ctk.CTkFont(sans, 12)
        self.tiny = ctk.CTkFont(sans, 11)
        self.label = ctk.CTkFont(sans, 11, "bold")
        self.mono = ctk.CTkFont(mono, 12)
        self.mono_small = ctk.CTkFont(mono, 11)
        self.button = ctk.CTkFont(sans, 13, "bold")
        self.big_button = ctk.CTkFont(sans, 16, "bold")


# ------------------------------------------------------------------ settings
def load_settings() -> dict:
    try:
        return json.loads(settings_file().read_text())
    except (OSError, ValueError):
        return {}


def save_settings(data: dict) -> None:
    try:
        settings_file().write_text(json.dumps({**load_settings(), **data}, indent=2))
    except OSError:
        pass


def short_fp(fp: str) -> str:
    """95-char fingerprint as 4 lines of 8 pairs, easy to read aloud."""
    parts = fp.split(":")
    return "\n".join(":".join(parts[i:i + 8]) for i in range(0, len(parts), 8))


# ------------------------------------------------------------------ small widgets
class Card(ctk.CTkFrame):
    """Panel with a title and an optional hint beside it. Put content in `.body`,
    extra header controls (switches, buttons) in `.head` column 3."""

    def __init__(self, master, f: Fonts, title: str | None = None, hint: str | None = None, **kw):
        super().__init__(master, fg_color=CARD, corner_radius=12, border_width=1, border_color=BORDER, **kw)
        self.columnconfigure(0, weight=1)
        self.head = ctk.CTkFrame(self, fg_color="transparent")
        if title:
            self.head.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 0))
            self.head.columnconfigure(2, weight=1)
            ctk.CTkLabel(self.head, text=title, font=f.h2, text_color=TEXT, anchor="w").grid(
                row=0, column=0, sticky="w")
            if hint:
                ctk.CTkLabel(self.head, text=hint, font=f.small, text_color=MUTED, anchor="w").grid(
                    row=0, column=1, sticky="w", padx=(10, 0))
        self.body = ctk.CTkFrame(self, fg_color="transparent")
        self.body.grid(row=1, column=0, sticky="nsew", padx=16, pady=(10, 16))
        self.rowconfigure(1, weight=1)


def badge(master, f: Fonts, text: str, kind: str = "info") -> ctk.CTkLabel:
    fg, bg = KIND[kind]
    return ctk.CTkLabel(master, text=f"  {text}  ", font=f.label, text_color=fg, fg_color=bg,
                        corner_radius=6, height=24)


def entry(master, f: Fonts, placeholder: str = "", value: str = "", width: int = 160) -> ctk.CTkEntry:
    e = ctk.CTkEntry(master, placeholder_text=placeholder, font=f.body, width=width, height=34,
                     fg_color=FIELD, border_color=BORDER, border_width=1, corner_radius=8, text_color=TEXT)
    if value:
        e.insert(0, value)
    return e


def button(master, f: Fonts, text: str, command, primary: bool = False, **kw) -> ctk.CTkButton:
    if primary:
        style = dict(fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color=ON_ACCENT)
    else:
        style = dict(fg_color=FIELD, hover_color=BORDER, text_color=TEXT, border_width=1, border_color=BORDER)
    style.update(kw)
    style.setdefault("height", 34)
    return ctk.CTkButton(master, text=text, command=command, font=f.button, corner_radius=8, **style)


def segmented(master, f: Fonts, values: list[str], command=None, **kw) -> ctk.CTkSegmentedButton:
    font = kw.pop("font", f.small)
    kw.setdefault("height", 32)
    return ctk.CTkSegmentedButton(master, values=values, font=font, command=command, corner_radius=8,
                                  selected_color=SEL, selected_hover_color=SEL_HOVER,
                                  unselected_color=FIELD, unselected_hover_color=BORDER,
                                  fg_color=FIELD, text_color=TEXT, **kw)


def field_label(master, f: Fonts, text: str) -> ctk.CTkLabel:
    return ctk.CTkLabel(master, text=text, font=f.label, text_color=MUTED, anchor="w")


class Log(ctk.CTkTextbox):
    def __init__(self, master, f: Fonts, **kw):
        super().__init__(master, font=f.mono_small, fg_color=FIELD, text_color=TEXT, corner_radius=8,
                         border_width=0, wrap="word", activate_scrollbars=True, **kw)
        self.recolor()
        self.configure(state="disabled")

    def recolor(self):
        dark = ctk.get_appearance_mode() == "Dark"
        for tag, col in (("ok", OK), ("bad", BAD), ("warn", WARN), ("muted", MUTED)):
            self.tag_config(tag, foreground=col[1] if dark else col[0])

    def add(self, line: str) -> None:
        low = line.lower()
        tag = ("bad" if any(w in low for w in ("rejected", "failed", "error", "cannot")) else
               "ok" if any(w in low for w in ("received", "sent ", "handshake ok", "listening")) else
               "warn" if any(w in low for w in ("tamper", "replay", "inject", "keyswap", "drop:", "resend")) else
               "muted")
        stamp = "" if line.startswith("[") else time.strftime("[%H:%M:%S] ")
        self.configure(state="normal")
        self.insert("end", stamp + line + "\n", tag)
        self.see("end")
        self.configure(state="disabled")


class ModePicker(ctk.CTkFrame):
    """Grid of selectable tiles (replaces a segmented button). Same get()/set() as one."""

    def __init__(self, master, f: Fonts, modes, command):
        super().__init__(master, fg_color="transparent")
        self.command, self.value, self.btns = command, modes[0][1], {}
        for i, (_key, label, _kind, _text) in enumerate(modes):
            self.columnconfigure(i % 3, weight=1, uniform="mode")
            b = ctk.CTkButton(self, text=label, font=f.button, height=44, corner_radius=8, border_width=1,
                              command=lambda lab=label: self.set(lab, notify=True))
            b.grid(row=i // 3, column=i % 3, sticky="ew", padx=4, pady=4)
            self.btns[label] = b
        self.set(self.value)

    def get(self) -> str:
        return self.value

    def set(self, label: str, notify: bool = False) -> None:
        self.value = label
        for lab, b in self.btns.items():
            on = lab == label
            b.configure(fg_color=SEL if on else FIELD, hover_color=SEL_HOVER if on else BORDER,
                        border_color=ACCENT if on else BORDER, text_color=TEXT)
        if notify:
            self.command(label)


# ------------------------------------------------------------------ shell (top bar + two columns)
class View(ctk.CTkFrame):
    role_title = ""

    def __init__(self, master, app: "App"):
        super().__init__(master, fg_color=BG, corner_radius=0)
        self.app, self.f = app, app.fonts
        self.q: queue.Queue = queue.Queue()
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        self._topbar()
        ctk.CTkFrame(self, height=1, fg_color=BORDER, corner_radius=0).grid(row=1, column=0, sticky="ew")
        self.main = ctk.CTkFrame(self, fg_color="transparent")
        self.main.grid(row=2, column=0, sticky="nsew", padx=18, pady=16)
        self.main.columnconfigure(1, weight=1)
        self.main.rowconfigure(0, weight=1)
        self.after(120, self._drain)

    def _topbar(self):
        f = self.f
        bar = ctk.CTkFrame(self, fg_color=BAR, corner_radius=0, height=60)
        bar.grid(row=0, column=0, sticky="ew")
        bar.grid_propagate(False)
        bar.columnconfigure(3, weight=1)
        logo = ctk.CTkImage(icons.app_icon(96), size=(32, 32))
        ctk.CTkLabel(bar, image=logo, text="").grid(row=0, column=0, padx=(18, 10), pady=14)
        ctk.CTkLabel(bar, text=APP, font=f.h1, text_color=TEXT).grid(row=0, column=1)
        ctk.CTkLabel(bar, text=f"  {self.role_title}  ", font=f.label, text_color=ACCENT, fg_color=ACCENT_SOFT,
                     corner_radius=6, height=26).grid(row=0, column=2, padx=14)
        self.status = ctk.CTkLabel(bar, text="  ●  Not running  ", font=f.label, text_color=MUTED,
                                   fg_color=FIELD, corner_radius=6, height=28)
        self.status.grid(row=0, column=4, padx=(0, 16))
        button(bar, f, "Data folder", lambda: open_folder(data_dir()), height=30, width=96).grid(
            row=0, column=5, padx=(0, 8))
        button(bar, f, "Switch role", self.app.show_picker, height=30, width=96).grid(row=0, column=6, padx=(0, 12))
        theme = segmented(bar, f, ["Light", "Dark"], command=self.app.set_theme, height=30, width=130)
        theme.set(ctk.get_appearance_mode())
        theme.grid(row=0, column=7, padx=(0, 18))

    def set_status(self, text: str, kind: str):
        fg, bg = KIND[kind]
        self.status.configure(text=f"  ●  {text}  ", text_color=fg, fg_color=bg)

    def columns(self, left_width: int = 430):
        """Fixed-width setup column on the left, flexible work column on the right."""
        left = ctk.CTkFrame(self.main, fg_color="transparent", width=left_width)
        left.grid(row=0, column=0, sticky="ns", padx=(0, 16))
        left.grid_propagate(False)
        left.columnconfigure(0, weight=1)
        right = ctk.CTkFrame(self.main, fg_color="transparent")
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        return left, right

    def _drain(self):
        try:
            while True:
                self.handle(self.q.get_nowait())
        except queue.Empty:
            pass
        self.tick()
        self.after(120, self._drain)

    def handle(self, item):          # overridden
        pass

    def tick(self):                  # overridden
        pass

    def shutdown(self):              # overridden
        pass

    def recolor(self):
        for w in getattr(self, "logs", []):
            w.recolor()


# ------------------------------------------------------------------ endpoint view
class EndpointView(View):
    role_title = "Voice endpoint, Laptop 1 or 3"
    STEPS = ["1  Identity", "2  Security", "3  Connection"]

    def __init__(self, master, app):
        super().__init__(master, app)
        self.node = None
        self.received: dict[int, bytes] = {}
        self.inbox_rows: list[ctk.CTkFrame] = []
        self.rec_until = 0.0
        self.rec_total = 0
        cfg = load_settings()
        left, right = self.columns()
        self._build_setup(left, cfg)
        self._activity(left)
        self._send(right, cfg)
        self._inbox(right, cfg)
        self.logs = [self.log]
        self.log.add(f"data folder: {data_dir()}")

    # ---- layout: left column (setup + activity)
    def _build_setup(self, parent, cfg):
        f = self.f
        card = Card(parent, f, "Setup", "Work through the three steps")
        card.grid(row=0, column=0, sticky="ew")
        b = card.body
        b.columnconfigure(0, weight=1)
        self.steps = segmented(b, f, self.STEPS, command=self._show_step, height=34, font=f.button)
        self.steps.set(self.STEPS[0])
        self.steps.grid(row=0, column=0, sticky="ew")
        host = ctk.CTkFrame(b, fg_color="transparent")
        host.grid(row=1, column=0, sticky="nsew", pady=(14, 14))
        host.columnconfigure(0, weight=1)
        host.rowconfigure(0, weight=1)
        self.pages: dict[str, ctk.CTkFrame] = {}
        for name in self.STEPS:
            pg = ctk.CTkFrame(host, fg_color="transparent")
            pg.grid(row=0, column=0, sticky="nsew")
            pg.columnconfigure(0, weight=1)
            self.pages[name] = pg

        # step 1: identity and fingerprints
        p = self.pages[self.STEPS[0]]
        p.columnconfigure((0, 1), weight=1, uniform="fp")
        field_label(p, f, "This laptop's name").grid(row=0, column=0, columnspan=2, sticky="w")
        self.e_name = entry(p, f, "laptop1", cfg.get("name", ""))
        self.e_name.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 8))
        self.b_keys = button(p, f, "Generate keys", self._gen_keys, height=32)
        self.b_keys.grid(row=2, column=0, sticky="ew", padx=(0, 4))
        button(p, f, "Export public key", self._export_pub, height=32).grid(row=2, column=1, sticky="ew", padx=(4, 0))
        field_label(p, f, "My fingerprint").grid(row=3, column=0, sticky="w", pady=(14, 0))
        field_label(p, f, "Peer fingerprint").grid(row=3, column=1, sticky="w", padx=(4, 0), pady=(14, 0))
        self.l_fp_me = ctk.CTkLabel(p, text="—", font=f.mono_small, text_color=TEXT, justify="left",
                                    anchor="w", fg_color=FIELD, corner_radius=8)
        self.l_fp_me.grid(row=4, column=0, sticky="ew", padx=(0, 4), pady=(4, 6), ipady=6, ipadx=4)
        self.l_fp_peer = ctk.CTkLabel(p, text="—", font=f.mono_small, text_color=TEXT, justify="left",
                                      anchor="w", fg_color=FIELD, corner_radius=8)
        self.l_fp_peer.grid(row=4, column=1, sticky="ew", padx=(4, 0), pady=(4, 6), ipady=6, ipadx=4)
        ctk.CTkLabel(p, text="Read both aloud with the other laptop. They must match before you send.",
                     font=f.tiny, text_color=MUTED, justify="left", anchor="w", wraplength=380).grid(
            row=5, column=0, columnspan=2, sticky="w")
        self._show_my_fp()

        # step 2: security mode
        p = self.pages[self.STEPS[1]]
        ctk.CTkLabel(p, text="Both laptops must choose the same option.", font=f.small, text_color=MUTED,
                     anchor="w").grid(row=0, column=0, sticky="w", pady=(0, 6))
        self.sec = segmented(p, f, [SEC_FULL, SEC_AES], command=lambda _: self._on_mode(), height=34,
                             font=f.button)
        self.sec.set(SEC_AES if cfg.get("mode", FULL) == AES_ONLY else SEC_FULL)
        self.sec.grid(row=1, column=0, sticky="ew")
        self.pass_wrap = ctk.CTkFrame(p, fg_color="transparent")
        self.pass_wrap.grid(row=2, column=0, sticky="ew", pady=(14, 0))
        self.pass_wrap.columnconfigure(0, weight=1)
        field_label(self.pass_wrap, f, "Passphrase").grid(row=0, column=0, sticky="w")
        self.e_pass = entry(self.pass_wrap, f, "same words on both laptops", cfg.get("passphrase", ""), width=280)
        self.e_pass.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        self.sec_note = ctk.CTkLabel(p, text="", font=f.small, text_color=MUTED, anchor="w", justify="left",
                                     wraplength=380)
        self.sec_note.grid(row=3, column=0, sticky="w", pady=(12, 0))

        # step 3: connection
        p = self.pages[self.STEPS[2]]
        p.columnconfigure(0, weight=1)
        field_label(p, f, "Peer public key").grid(row=0, column=0, columnspan=3, sticky="w")
        pk = ctk.CTkFrame(p, fg_color="transparent")
        pk.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(4, 12))
        pk.columnconfigure(0, weight=1)
        self.e_peer = entry(pk, f, "keys/laptop3_public.pem", cfg.get("peer_pub", ""))
        self.e_peer.grid(row=0, column=0, sticky="ew")
        self.b_import = button(pk, f, "Import…", self._import_peer, width=84)
        self.b_import.grid(row=0, column=1, padx=(8, 0))
        field_label(p, f, "Send to (IP)").grid(row=2, column=0, sticky="w")
        field_label(p, f, "Port").grid(row=2, column=1, sticky="w", padx=(10, 0))
        field_label(p, f, "Listen").grid(row=2, column=2, sticky="w", padx=(10, 0))
        self.e_host = entry(p, f, "192.168.43.20", cfg.get("peer_host", ""))
        self.e_host.grid(row=3, column=0, sticky="ew", pady=(4, 0))
        self.e_port = entry(p, f, "12347", str(cfg.get("peer_port", 12347)), width=76)
        self.e_port.grid(row=3, column=1, padx=(10, 0), pady=(4, 0))
        self.e_listen = entry(p, f, "12347", str(cfg.get("listen_port", 12347)), width=76)
        self.e_listen.grid(row=3, column=2, padx=(10, 0), pady=(4, 0))

        self.b_start = button(b, f, "Start listening", self._start, primary=True, height=44)
        self.b_start.grid(row=2, column=0, sticky="ew")
        self._show_step(self.STEPS[0])
        self._on_mode()

    def _show_step(self, name: str):
        self.pages[name].tkraise()

    def _activity(self, parent):
        act = Card(parent, self.f, "Activity")
        act.grid(row=1, column=0, sticky="nsew", pady=(14, 0))
        parent.rowconfigure(1, weight=1)
        self.log = Log(act.body, self.f, height=110)
        self.log.pack(fill="both", expand=True)

    # ---- layout: right column (send + inbox)
    def _send(self, parent, cfg):
        f = self.f
        send = Card(parent, f, "Send", "Start listening first")
        send.grid(row=0, column=0, sticky="ew")
        sb = send.body
        sb.columnconfigure(0, weight=3)
        sb.columnconfigure(1, weight=2)
        self.mic_img = ctk.CTkImage(light_image=icons.mic(64, "#ffffff"), dark_image=icons.mic(64, "#ffffff"),
                                    size=(22, 22))
        self.b_rec = ctk.CTkButton(sb, text="Record & send", image=self.mic_img, compound="left",
                                   command=self._record, font=f.big_button, height=56, corner_radius=10,
                                   fg_color=REC, hover_color=REC_HOVER, text_color="#ffffff", state="disabled")
        self.b_rec.grid(row=0, column=0, sticky="ew")
        self.rec_label = ctk.CTkLabel(sb, text="Start listening to enable sending", font=f.small,
                                      text_color=MUTED, anchor="w")
        self.rec_label.grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.rec_bar = ctk.CTkProgressBar(sb, height=6, corner_radius=3, progress_color=REC, fg_color=FIELD)
        self.rec_bar.set(0)
        self.rec_bar.grid(row=2, column=0, sticky="ew", pady=(6, 0))

        r = ctk.CTkFrame(sb, fg_color="transparent")
        r.grid(row=0, column=1, rowspan=3, sticky="nsew", padx=(16, 0))
        r.columnconfigure((0, 1), weight=1)
        field_label(r, f, "Recording length").grid(row=0, column=0, columnspan=2, sticky="w")
        self.dur = segmented(r, f, ["10 s", "30 s", "60 s", "120 s"], height=32)
        self.dur.set(f"{cfg.get('seconds', 60)} s" if f"{cfg.get('seconds', 60)} s" in
                     ("10 s", "30 s", "60 s", "120 s") else "60 s")
        self.dur.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 10))
        self.b_file = button(r, f, "Send WAV file", self._send_file, state="disabled")
        self.b_file.grid(row=2, column=0, sticky="ew", padx=(0, 4))
        self.b_tone = button(r, f, "Test tone", self._send_tone, state="disabled")
        self.b_tone.grid(row=2, column=1, sticky="ew", padx=(4, 0))

    def _inbox(self, parent, cfg):
        f = self.f
        inbox = Card(parent, f, "Inbox", "Each message is verified before it is decrypted")
        inbox.grid(row=1, column=0, sticky="nsew", pady=(14, 0))
        parent.rowconfigure(1, weight=1)
        tools = ctk.CTkFrame(inbox.head, fg_color="transparent")
        tools.grid(row=0, column=3, sticky="e")
        self.autoplay = ctk.CTkSwitch(tools, text="Auto-play", font=f.small, text_color=TEXT,
                                      progress_color=ACCENT, button_color=("#ffffff", "#e8edf8"))
        if cfg.get("autoplay", True):
            self.autoplay.select()
        self.autoplay.pack(side="left", padx=(0, 10))
        button(tools, f, "Open folder", lambda: open_folder(inbox_dir()), width=96, height=30).pack(side="left")
        self.list = ctk.CTkScrollableFrame(inbox.body, fg_color="transparent", corner_radius=0)
        self.list.pack(fill="both", expand=True)
        self.list.columnconfigure(0, weight=1)
        self.empty = ctk.CTkLabel(self.list, text="No messages yet. Verified voice messages show up here.",
                                  font=f.body, text_color=MUTED)
        self.empty.grid(row=0, column=0, pady=40)

    # ---- security mode
    def _mode(self) -> str:
        return AES_ONLY if self.sec.get() == SEC_AES else FULL

    def _on_mode(self):
        aes = self._mode() == AES_ONLY
        for w in self.pass_wrap.winfo_children():
            try:
                w.configure(state="normal" if aes else "disabled")
            except Exception:
                pass
        if aes:
            self.sec_note.configure(text="One layer: AES-256-CBC only, key from the passphrase. "
                                         "No RSA, no HMAC — a tampered message is NOT detected (the demo contrast). "
                                         "Keys are not used.")
        else:
            self.sec_note.configure(text="Three layers: RSA-2048 key exchange, AES-256-CBC, HMAC-SHA256. "
                                         "Every attack is detected and rejected.")

    # ---- keys
    def _laptop_name(self) -> str:
        return self.e_name.get().strip()

    def _show_my_fp(self):
        try:
            key = load_private_key(keys_dir() / f"{self._laptop_name()}_private.pem")
            self.l_fp_me.configure(text=short_fp(fingerprint(key.public_key())))
        except Exception:
            self.l_fp_me.configure(text="—")

    def _gen_keys(self):
        name = self._laptop_name()
        if not name:
            return messagebox.showwarning(APP, "Type a name for this laptop first (for example laptop1).")
        priv = keys_dir() / f"{name}_private.pem"
        if priv.exists() and not messagebox.askyesno(APP, f"Keys for '{name}' already exist.\nReplace them?"):
            return
        key = generate_rsa_keypair()
        save_private_key(key, priv)
        save_public_key(key.public_key(), keys_dir() / f"{name}_public.pem")
        save_settings({"name": name})
        self._show_my_fp()
        self.log.add(f"created keys for {name} in {keys_dir()}")
        self.log.add("use 'Export public key' and give that file to the other laptop (never the private key)")

    def _export_pub(self):
        pub = keys_dir() / f"{self._laptop_name()}_public.pem"
        if not pub.exists():
            return messagebox.showwarning(APP, "Generate keys first.")
        dest = filedialog.asksaveasfilename(title="Save public key", initialfile=pub.name,
                                            defaultextension=".pem", filetypes=[("Public key", "*.pem")])
        if dest:
            shutil.copyfile(pub, dest)
            self.log.add(f"exported public key to {dest}")

    def _import_peer(self):
        p = filedialog.askopenfilename(title="Peer public key", filetypes=[("Public key", "*.pem")])
        if not p:
            return
        try:
            key = load_public_key(p)
        except Exception as exc:
            return messagebox.showerror(APP, f"That is not a valid public key:\n{exc}")
        dest = keys_dir() / Path(p).name
        if Path(p).resolve() != dest.resolve():
            shutil.copyfile(p, dest)
        self.e_peer.delete(0, "end")
        self.e_peer.insert(0, str(dest))
        self.l_fp_peer.configure(text=short_fp(fingerprint(key)))
        self.log.add(f"peer key imported: {dest.name}")

    def _peer_path(self) -> Path:
        p = Path(self.e_peer.get().strip())
        return p if p.is_absolute() or p.exists() else keys_dir() / p.name

    # ---- start
    def _start(self):
        mode = self._mode()
        passphrase = self.e_pass.get()
        me = peer = None
        try:
            listen, port = int(self.e_listen.get()), int(self.e_port.get())
            host = self.e_host.get().strip()
            if not host:
                raise ValueError("Enter the IP address to send to.")
            if mode == AES_ONLY:
                if not passphrase:
                    raise ValueError("Enter a passphrase for AES-only mode (the same on both laptops).")
                try:                                  # keys are optional in AES-only mode
                    me = load_private_key(keys_dir() / f"{self._laptop_name()}_private.pem")
                    peer = load_public_key(self._peer_path())
                except Exception:
                    me = peer = None
            else:
                me = load_private_key(keys_dir() / f"{self._laptop_name()}_private.pem")
                peer = load_public_key(self._peer_path())
        except FileNotFoundError as exc:
            return messagebox.showerror(APP, f"Key file not found:\n{exc.filename}\n\nGenerate keys for this laptop "
                                             "and import the peer's public key (not needed in AES-only mode).")
        except Exception as exc:
            return messagebox.showerror(APP, str(exc))
        try:
            self.node = Node(me, peer, listen_port=listen, inbox=inbox_dir(),
                             on_message=lambda p, d: self.q.put(("msg", p, d)),
                             on_event=lambda t: self.q.put(("event", t)),
                             mode=mode, passphrase=passphrase)
            self.node.start()
        except OSError as exc:
            self.node = None
            return messagebox.showerror(APP, f"Cannot listen on port {listen}:\n{exc}")
        save_settings({"name": self._laptop_name(), "peer_pub": str(self._peer_path()), "peer_host": host,
                       "peer_port": port, "listen_port": listen, "mode": mode, "passphrase": passphrase})
        if me is not None:
            self.l_fp_me.configure(text=short_fp(fingerprint(me.public_key())))
            self.l_fp_peer.configure(text=short_fp(fingerprint(peer)))
        label = "Listening (AES-only, 1 layer)" if mode == AES_ONLY else "Listening (3 layers)"
        self.set_status(f"{label} :{self.node.port}", "ok" if mode == FULL else "warn")
        self.log.add(f"listening on port {self.node.port}; sending to {host}:{port}; "
                     f"mode = {'AES-only (1 layer)' if mode == AES_ONLY else 'full (3 layers)'}")
        for w in (self.b_start, self.b_keys, self.b_import, self.e_name, self.e_peer, self.e_listen,
                  self.sec, self.e_pass):
            w.configure(state="disabled")
        self.b_start.configure(text="Listening")
        self._busy(False)

    # ---- sending
    def _busy(self, busy: bool):
        for w in (self.b_rec, self.b_file, self.b_tone):
            w.configure(state="disabled" if busy else "normal")
        if not busy:
            self.rec_label.configure(text="Ready", text_color=MUTED)
            self.rec_bar.set(0)

    def _send_async(self, make_data, label):
        try:
            host, port = self.e_host.get().strip(), int(self.e_port.get())
        except ValueError:
            return messagebox.showerror(APP, "Port must be a number.")
        self._busy(True)

        def work():
            try:
                data = make_data()
                self.q.put(("phase", "Encrypting and sending…"))
                self.q.put(("event", f"sending {label} ({len(data):,} bytes) to {host}:{port}"))
                self.node.send(host, port, data)
                self.q.put(("event", f"sent {label} to {host}:{port}"))
            except Exception as exc:
                self.q.put(("event", f"send failed: {exc}"))
            finally:
                self.q.put(("idle",))
        threading.Thread(target=work, daemon=True).start()

    def _record(self):
        secs = int(self.dur.get().split()[0])
        save_settings({"seconds": secs})
        self.rec_total, self.rec_until = secs, time.time() + secs
        self._send_async(lambda: audio.record_wav(secs), f"{secs} s recording")

    def _send_file(self):
        p = filedialog.askopenfilename(title="Voice message", filetypes=[("WAV audio", "*.wav")])
        if p:
            self._send_async(lambda: Path(p).read_bytes(), Path(p).name)

    def _send_tone(self):
        self._send_async(lambda: audio.make_test_wav(2.0), "2 s test tone")

    def tick(self):
        if self.rec_until:
            left = self.rec_until - time.time()
            if left > 0:
                self.rec_label.configure(text=f"Recording…  {int(left) // 60}:{int(left) % 60:02d} left",
                                         text_color=REC)
                self.rec_bar.set(1 - left / self.rec_total)
            else:
                self.rec_until = 0

    # ---- receiving
    def _row(self, kind: str, title: str, detail: str, data: bytes | None):
        self.empty.grid_forget()
        row = ctk.CTkFrame(self.list, fg_color=FIELD, corner_radius=10)
        row.columnconfigure(1, weight=1)
        if data is not None:
            img = ctk.CTkImage(light_image=icons.play(48, "#1f4fd8"), dark_image=icons.play(48, "#6d9bff"),
                               size=(14, 14))
            ctk.CTkButton(row, text="", image=img, width=38, height=38, corner_radius=19, fg_color=ACCENT_SOFT,
                          hover_color=BORDER, command=lambda d=data: self._play(d)).grid(
                row=0, column=0, rowspan=2, padx=(12, 0), pady=10)
        ctk.CTkLabel(row, text=title, font=self.f.h2 if kind == "ok" else self.f.body, text_color=TEXT,
                     anchor="w").grid(row=0, column=1, sticky="w", padx=(12, 0), pady=(8, 0))
        ctk.CTkLabel(row, text=detail, font=self.f.small, text_color=MUTED, anchor="w", justify="left",
                     wraplength=420).grid(row=1, column=1, sticky="w", padx=(12, 0), pady=(0, 8))
        badge(row, self.f, "Verified" if kind == "ok" else "Blocked", kind).grid(
            row=0, column=2, rowspan=2, padx=12)
        for i, r in enumerate([row] + self.inbox_rows):
            r.grid(row=i, column=0, sticky="ew", pady=(0, 8))
        self.inbox_rows.insert(0, row)
        for old in self.inbox_rows[40:]:
            old.destroy()
        del self.inbox_rows[40:]

    def _play(self, data: bytes):
        def work():
            try:
                audio.play_wav(data)
            except Exception as exc:
                self.q.put(("event", f"playback failed: {exc}"))
        threading.Thread(target=work, daemon=True).start()

    def handle(self, item):
        kind = item[0]
        if kind == "event":
            text = item[1]
            self.log.add(text)
            if "REJECTED" in text:
                reason = text.split(": ", 1)[1] if ": " in text else text
                what = "Handshake rejected" if "handshake" in text.lower() else "Packet rejected"
                self._row("bad", what, f"{time.strftime('%H:%M:%S')}, {reason}", None)
        elif kind == "msg":
            _, path, data = item
            try:
                length = f"{audio.wav_duration(data):.1f} s voice message"
            except Exception:
                length = f"{len(data):,} bytes"
            self._row("ok", length, f"{time.strftime('%H:%M:%S')}, decrypted, {Path(path).name}", data)
            if self.autoplay.get():
                self._play(data)
        elif kind == "phase":
            self.rec_until = 0
            self.rec_bar.set(1)
            self.rec_label.configure(text=item[1], text_color=ACCENT)
        elif kind == "idle":
            self.rec_until = 0
            self._busy(False)

    def shutdown(self):
        save_settings({"autoplay": bool(self.autoplay.get())})
        if self.node:
            self.node.stop()


# ------------------------------------------------------------------ MITM view
MODES = [("pass", "Pass", "passive", "Relay unchanged and capture everything"),
         ("tamper", "Tamper", "active", "Flip one bit inside the encrypted voice"),
         ("replay", "Replay", "active", "Deliver the packet, then send the same packet again"),
         ("inject", "Inject", "active", "Deliver the packet, then add a forged packet"),
         ("keyswap", "Key swap", "active", "Replace the handshake with the attacker's own RSA keys"),
         ("drop", "Drop", "active", "Swallow voice packets (denial of service)")]


class MitmView(View):
    role_title = "Man in the middle, Laptop 2"

    def __init__(self, master, app):
        super().__init__(master, app)
        self.mitm = None
        self._seen = 0
        self.session_rows: list[ctk.CTkFrame] = []
        cfg = load_settings()
        left, right = self.columns()
        self._relay(left, cfg)
        self._activity(left)
        self._attacks(right)
        self._sessions(right)
        self.logs = [self.log]
        self.log.add(f"captures folder: {captures_dir()}")

    # ---- layout: left column (relay + activity)
    def _relay(self, parent, cfg):
        f = self.f
        card = Card(parent, f, "Relay targets", "Where traffic is forwarded")
        card.grid(row=0, column=0, sticky="ew")
        b = card.body
        b.columnconfigure((0, 1), weight=1, uniform="relay")
        self.entries = {}
        defaults = {"mitm_port": "12347", "mitm_back_port": "12348"}
        fields = (("mitm_l1", "Laptop 1 IP"), ("mitm_l3", "Laptop 3 IP"),
                  ("mitm_port", "Port, L1 to L3"), ("mitm_back_port", "Port, L3 to L1"))
        for i, (key, label) in enumerate(fields):
            r, c = (i // 2) * 2, i % 2
            px = (0, 6) if c == 0 else (6, 0)
            field_label(b, f, label).grid(row=r, column=c, sticky="w", padx=px, pady=(0 if r == 0 else 12, 0))
            e = entry(b, f, "", str(cfg.get(key, defaults.get(key, ""))), width=100)
            e.grid(row=r + 1, column=c, sticky="ew", padx=px, pady=(4, 0))
            self.entries[key] = e
        self.b_start = button(b, f, "Start relay", self._start, primary=True, height=44)
        self.b_start.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(18, 0))
        ctk.CTkLabel(b, text="Enter the two laptops' IP addresses manually. "
                             "Both endpoints send to this laptop's IP.",
                     font=f.tiny, text_color=MUTED, justify="left", anchor="w", wraplength=380).grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(10, 0))

    def _activity(self, parent):
        act = Card(parent, self.f, "Activity")
        act.grid(row=1, column=0, sticky="nsew", pady=(14, 0))
        parent.rowconfigure(1, weight=1)
        self.log = Log(act.body, self.f, height=110)
        self.log.pack(fill="both", expand=True)

    # ---- layout: right column (attack mode + captured sessions)
    def _attacks(self, parent):
        f = self.f
        mode = Card(parent, f, "Attack mode", "Applies to the next connection")
        mode.grid(row=0, column=0, sticky="ew")
        self.seg = ModePicker(mode.body, f, MODES, self._set_mode)
        self.seg.pack(fill="x")
        line = ctk.CTkFrame(mode.body, fg_color="transparent")
        line.pack(fill="x", pady=(8, 0), padx=4)
        self.mode_badge = badge(line, f, "passive", "ok")
        self.mode_badge.pack(side="left")
        self.mode_text = ctk.CTkLabel(line, text=MODES[0][3], font=f.body, text_color=MUTED)
        self.mode_text.pack(side="left", padx=10)

    def _sessions(self, parent):
        f = self.f
        ses = Card(parent, f, "Captured sessions", "Newest first")
        ses.grid(row=1, column=0, sticky="nsew", pady=(14, 0))
        parent.rowconfigure(1, weight=1)
        tools = ctk.CTkFrame(ses.head, fg_color="transparent")
        tools.grid(row=0, column=3, sticky="e")
        self.b_rs = button(tools, f, "Replay session", self._resend, state="disabled", width=120, height=30)
        self.b_rs.pack(side="left", padx=(0, 8))
        button(tools, f, "Open captures", lambda: open_folder(captures_dir()), width=110, height=30).pack(side="left")
        self.list = ctk.CTkScrollableFrame(ses.body, fg_color="transparent", corner_radius=0)
        self.list.pack(fill="both", expand=True)
        self.list.columnconfigure(0, weight=1)
        self.empty = ctk.CTkLabel(self.list, text="Nothing captured yet. Start the relay, then send a message.",
                                  font=f.body, text_color=MUTED)
        self.empty.grid(row=0, column=0, pady=40)

    # ---- actions
    def _set_mode(self, label: str):
        key, _, kind, text = next(m for m in MODES if m[1] == label)
        fg, bg = KIND["ok" if kind == "passive" else "warn"]
        self.mode_badge.configure(text=f"  {kind}  ", text_color=fg, fg_color=bg)
        self.mode_text.configure(text=text)
        if self.mitm:
            self.mitm.mode = key
            self.log.add(f"mode = {key}")

    def _start(self):
        from .mitm import MITM, build_routes
        try:
            l1, l3 = self.entries["mitm_l1"].get().strip(), self.entries["mitm_l3"].get().strip()
            if not l1 or not l3:
                raise ValueError("Enter both IP addresses.")
            port, back = int(self.entries["mitm_port"].get()), int(self.entries["mitm_back_port"].get())
            mode = next(m[0] for m in MODES if m[1] == self.seg.get())
            self.mitm = MITM(build_routes(l1, l3, port, back), mode, capture_dir=captures_dir(),
                             on_event=lambda t: self.q.put(("log", t)))
            self.mitm.start()
        except Exception as exc:
            self.mitm = None
            return messagebox.showerror(APP, str(exc))
        save_settings({"mitm_l1": l1, "mitm_l3": l3, "mitm_port": port, "mitm_back_port": back})
        self.set_status(f"Relaying :{port} and :{back}", "warn")
        self.b_start.configure(state="disabled", text="Relay running")
        for e in self.entries.values():
            e.configure(state="disabled")
        self.b_rs.configure(state="normal")

    def _bg(self, fn, done=None):
        def work():
            try:
                fn()
            except Exception as exc:
                self.q.put(("log", f"error: {exc}"))
            finally:
                if done:
                    self.q.put((done,))
        threading.Thread(target=work, daemon=True).start()

    def _resend(self):
        self._bg(self.mitm.resend_last_session)

    # ---- updates
    def _add_session(self, s):
        self.empty.grid_forget()
        size = sum(len(m) for m in s.messages())
        action = next((a for a in reversed(s.actions) if not a.startswith("forwarded")), "handshake only")
        kind = "ok" if action.startswith("pass") else "warn" if size else "info"
        row = ctk.CTkFrame(self.list, fg_color=FIELD, corner_radius=10)
        row.columnconfigure(0, weight=1)
        ctk.CTkLabel(row, text=f"{size:,} bytes at {time.strftime('%H:%M:%S', time.localtime(s.started))}",
                     font=self.f.h2, text_color=TEXT, anchor="w").grid(row=0, column=0, sticky="w", padx=14,
                                                                       pady=(8, 0))
        ctk.CTkLabel(row, text=action, font=self.f.small, text_color=MUTED, anchor="w", justify="left",
                     wraplength=460).grid(row=1, column=0, sticky="w", padx=14, pady=(0, 8))
        badge(row, self.f, s.route, kind).grid(row=0, column=1, rowspan=2, padx=12)
        for i, r in enumerate([row] + self.session_rows):
            r.grid(row=i, column=0, sticky="ew", pady=(0, 8))
        self.session_rows.insert(0, row)
        for old in self.session_rows[40:]:
            old.destroy()
        del self.session_rows[40:]

    def handle(self, item):
        if item[0] == "log":
            self.log.add(item[1])

    def tick(self):
        if self.mitm and len(self.mitm.sessions) > self._seen:
            for s in self.mitm.sessions[self._seen:]:
                self._add_session(s)
            self._seen = len(self.mitm.sessions)

    def shutdown(self):
        if self.mitm:
            self.mitm.stop()


# ------------------------------------------------------------------ app + role picker
class App(ctk.CTk):
    def __init__(self, role: str | None = None):
        cfg = load_settings()
        ctk.set_appearance_mode(cfg.get("theme", "Dark"))
        super().__init__(fg_color=BG)
        self.title(APP)
        self._fit_to_screen()
        from PIL import ImageTk
        self._icon = ImageTk.PhotoImage(icons.app_icon(64))
        self.iconphoto(True, self._icon)
        self.fonts = Fonts()
        self.view: View | None = None
        self.picker: ctk.CTkFrame | None = None
        self.protocol("WM_DELETE_WINDOW", self._close)
        if role == "mitm":
            self.open_role(MitmView)
        elif role == "endpoint":
            self.open_role(EndpointView)
        else:
            self.show_picker()

    def _fit_to_screen(self):
        """Shrink the whole UI on small or high-DPI screens so nothing is cut off."""
        want_w, want_h = 1240, 800
        try:
            dpi = self._get_window_scaling()
        except Exception:
            dpi = 1.0
        avail_w = self.winfo_screenwidth() / dpi - 40
        avail_h = self.winfo_screenheight() / dpi - 90          # taskbar + title bar
        factor = min(1.0, avail_w / want_w, avail_h / want_h)
        if factor < 1.0:
            factor = max(0.65, factor)
            ctk.set_widget_scaling(factor)
            ctk.set_window_scaling(factor)
        self.geometry(f"{want_w}x{want_h}")
        self.minsize(int(1100 * min(factor, 1.0)), int(700 * min(factor, 1.0)))

    def set_theme(self, mode: str):
        ctk.set_appearance_mode(mode)
        save_settings({"theme": mode})
        if self.view:
            self.view.recolor()

    def _clear(self):
        if self.view:
            self.view.shutdown()
            self.view.destroy()
            self.view = None
        if self.picker:
            self.picker.destroy()
            self.picker = None

    def open_role(self, cls):
        self._clear()
        self.view = cls(self, self)
        self.view.pack(fill="both", expand=True)

    def show_picker(self):
        if self.view and not messagebox.askyesno(APP, "Close this view? Running connections will stop."):
            return
        self._clear()
        f = self.fonts
        self.picker = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        self.picker.pack(fill="both", expand=True)
        self.picker.columnconfigure(1, weight=1)
        self.picker.rowconfigure(0, weight=1)

        # left: brand panel
        hero = ctk.CTkFrame(self.picker, fg_color=HERO, corner_radius=0, width=440)
        hero.grid(row=0, column=0, sticky="ns")
        hero.grid_propagate(False)
        mid = ctk.CTkFrame(hero, fg_color="transparent")
        mid.place(relx=0.5, rely=0.44, anchor="center")
        logo = ctk.CTkImage(icons.app_icon(160), size=(60, 60))
        ctk.CTkLabel(mid, image=logo, text="", fg_color=HERO_TILE, corner_radius=20, width=96, height=96).pack(
            anchor="w")
        ctk.CTkLabel(mid, text=APP, font=f.hero, text_color=HERO_TEXT, anchor="w").pack(anchor="w", pady=(22, 6))
        ctk.CTkLabel(mid, text="Encrypted voice messages, and a man in the middle trying to break them.",
                     font=f.body, text_color=HERO_MUTED, anchor="w", justify="left", wraplength=330).pack(anchor="w")
        chips = ctk.CTkFrame(mid, fg_color="transparent")
        chips.pack(anchor="w", pady=(22, 0))
        for text in ("RSA-2048", "AES-256-CBC", "HMAC-SHA256"):
            ctk.CTkLabel(chips, text=f"  {text}  ", font=f.label, text_color=HERO_TEXT, fg_color=HERO_CHIP,
                         corner_radius=6, height=26).pack(side="left", padx=(0, 6))
        foot = ctk.CTkFrame(hero, fg_color="transparent")
        foot.place(relx=0.5, rely=1.0, y=-28, anchor="s")
        theme = segmented(foot, f, ["Light", "Dark"], command=self.set_theme, height=30, width=150)
        theme.set(ctk.get_appearance_mode())
        theme.pack(side="left")
        self.b_self = button(foot, f, "Run self-test", self._selftest, height=30, width=120)
        self.b_self.pack(side="left", padx=(10, 0))

        # right: role choice
        right = ctk.CTkFrame(self.picker, fg_color="transparent")
        right.grid(row=0, column=1, sticky="nsew")
        box = ctk.CTkFrame(right, fg_color="transparent")
        box.place(relx=0.5, rely=0.46, anchor="center")
        ctk.CTkLabel(box, text="Choose a role", font=ctk.CTkFont(f.h1.cget("family"), 26, "bold"),
                     text_color=TEXT, anchor="w").pack(anchor="w")
        ctk.CTkLabel(box, text="Each laptop runs one role. Pick the one for this machine.", font=f.body,
                     text_color=MUTED, anchor="w").pack(anchor="w", pady=(2, 18))
        cards = ctk.CTkFrame(box, fg_color="transparent")
        cards.pack()
        self._role_card(cards, 0, icons.mic, "Voice endpoint", "Laptop 1 or Laptop 3",
                        "Generate keys, record and send encrypted voice,\nand verify what arrives.",
                        lambda: self.open_role(EndpointView))
        self._role_card(cards, 1, icons.eye, "Man in the middle", "Laptop 2",
                        "Relay both directions, capture traffic\nand launch active attacks.",
                        lambda: self.open_role(MitmView))
        ctk.CTkLabel(right, text=f"Data folder:  {data_dir()}", font=f.small, text_color=MUTED).place(
            relx=0.5, rely=1.0, y=-30, anchor="s")

    def _selftest(self):
        """Runs the built-in 3-node test in the background and shows the result."""
        self.b_self.configure(state="disabled", text="Testing…")
        result: dict = {}

        def work():
            from .selftest import run
            result["ok"], result["lines"] = run()

        def poll():
            if "ok" not in result:
                return self.after(200, poll)
            if self.picker:
                self.b_self.configure(state="normal", text="Run self-test")
            text = "\n".join(result["lines"])
            (messagebox.showinfo if result["ok"] else messagebox.showerror)(
                APP, ("All checks passed.\n\n" if result["ok"] else "Some checks failed.\n\n") + text)
        threading.Thread(target=work, daemon=True).start()
        poll()

    def _role_card(self, master, row, icon_fn, title, sub, text, command):
        f = self.fonts
        card = ctk.CTkFrame(master, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER,
                            width=580, height=112)
        card.grid(row=row, column=0, pady=7)
        card.grid_propagate(False)
        card.columnconfigure(1, weight=1)
        card.rowconfigure(0, weight=1)
        img = ctk.CTkImage(light_image=icon_fn(96, "#1f4fd8"), dark_image=icon_fn(96, "#6d9bff"), size=(28, 28))
        ctk.CTkLabel(card, image=img, text="", fg_color=ACCENT_SOFT, corner_radius=14, width=56, height=56).grid(
            row=0, column=0, padx=(20, 16))
        info = ctk.CTkFrame(card, fg_color="transparent")
        info.grid(row=0, column=1, sticky="w")
        ctk.CTkLabel(info, text=title, font=f.h1, text_color=TEXT, anchor="w").pack(anchor="w")
        ctk.CTkLabel(info, text=sub, font=f.small, text_color=ACCENT, anchor="w").pack(anchor="w", pady=(0, 4))
        ctk.CTkLabel(info, text=text, font=f.small, text_color=MUTED, anchor="w", justify="left").pack(anchor="w")
        b = button(card, f, "Open", command, primary=True, width=84)
        b.grid(row=0, column=2, padx=20)

        def hover(on):
            card.configure(border_color=ACCENT if on else BORDER)

        def walk(w):
            yield w
            for c in w.winfo_children():
                yield from walk(c)
        for w in walk(card):
            w.bind("<Enter>", lambda e: hover(True), add="+")
            w.bind("<Leave>", lambda e: hover(False), add="+")
            if w is not b and w not in b.winfo_children():
                w.bind("<Button-1>", lambda e: command(), add="+")

    def _close(self):
        if self.view:
            self.view.shutdown()
        self.destroy()


def _png_bytes(img: Image.Image) -> bytes:
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def main() -> None:
    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    if "--selftest" in sys.argv:
        from .selftest import main as selftest
        sys.exit(selftest())
    role = "mitm" if "--mitm" in sys.argv else "endpoint" if "--endpoint" in sys.argv else None
    App(role).mainloop()


if __name__ == "__main__":
    main()