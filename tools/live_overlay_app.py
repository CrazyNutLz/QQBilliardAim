#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
live_overlay_app.py (v16) — 桌Q(2D桌球) 实时球位 + 鼠标瞄向 + 当前力度 → 击球轨迹覆盖层

以只读方式从 PocketRPG.exe 的 PocketClient.dll 读取
  * Q.stateB / G        实时球位（引擎坐标：x 向右，y 向上）
  * base+0xD7F58 指针   游戏力度计对象：active(+4), value(+0x0C float), frozen(+0x20), span(+0x28)
                         force01 = (value+120)/103（active=1时）；初速 v0 ≈ 5.6*force01
  * base+0xD5CF8/CFC    游戏收到的原始鼠标坐标（调试记录）；实际方向用 GetCursorPos + 窗口标定
  * 当前鼠标屏幕位置 + 白球球台位置 → 鼠标方向向量
  * 实时球位 + 方向 + 力度 → 用已对拍还原的物理引擎逐步预测本次击球轨迹
F8 触发按目标力度出杆，通过游戏窗口消息操作，不修改游戏内存。

覆盖层：原生 WS_EX_LAYERED 逐像素透明、置顶、整窗鼠标穿透。
  青圈 = 实时球位；绿线 = 白球预测轨迹；橙线 = 第一颗被撞球轨迹；紫线 = 其他被撞球轨迹；
  粉圈 = 预测进袋。
热键：P 暂停刷新 · G 轮换来源(auto/Q/G) · O 覆盖层开关 · I 反向瞄准(仅调试) · Esc 退出
"""
from __future__ import annotations

import argparse
import os
import ctypes
import ctypes.wintypes as wt
import json
import math
import subprocess
import sys
import multiprocessing as mp
import time
import traceback
from pathlib import Path

from PIL import ImageFont
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
from native_layer import NativeLayer

# Must be set before Tk creates windows so geometry/cursor coordinates are physical pixels.
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

FROZEN = bool(getattr(sys, "frozen", False))
APP_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent.parent
RESEARCH_DIR = APP_DIR / "research"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

from aim_solver import R, G, POCKETS  # noqa: E402
from shot_tracking import Shot, input_point, aim_table_point, resolve_respots, ShotHold, TrajectoryWorker, AimFilter, Forecast  # noqa: E402
from instant_guide import guide
from shot_log import ShotLog
from enter_charge import PlannedCharge
from table_input import TableInput
import mem_reader  # noqa: E402

# 引擎索引→颜色（引擎 y 正向上；idx1 在下方=黄，idx2 在上方=绿）
COLOR_NAMES = {0: "白球", 1: "黄球", 2: "绿球", 3: "棕球", 4: "蓝球", 5: "粉球", 6: "黑球"}
BG = "#14181f"
PANEL = "#1c232d"
TEXT = "#e8eef5"
DIM = "#93a3b5"
ACCENT = "#50fa7b"
ORANGE = "#ffb347"

# ---- normalised table coords -> game-window pixel coords ------------------
# Calibrated on the default 1400x1050 game window with 21 measured centres
# (residual < 0.2 px).  x: right positive; y: engine UP positive, pixels down.
CAL_BASE_W = 1400.0
CAL_BASE_H = 1050.0
CAL_SX = 392.43207696
CAL_SY = 392.46804830
CAL_BX = 700.68875518
CAL_BY = 427.78177740


def ball_label(i: int) -> str:
    return COLOR_NAMES.get(i, "红球" if i >= 7 else f"球{i}")


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def elevate_self() -> bool:
    if FROZEN:
        exe, params = sys.executable, subprocess.list2cmdline(sys.argv[1:])
    else:
        exe = sys.executable
        params = subprocess.list2cmdline([str(Path(__file__).resolve())] + sys.argv[1:])
    try:
        r = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, str(APP_DIR), 1)
        return int(r) > 32
    except Exception:
        return False


# ---- Win32 window / cursor lookup ------------------------------------------
_u32 = ctypes.WinDLL("user32", use_last_error=True)
_EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
_u32.EnumWindows.argtypes = [_EnumProc, wt.LPARAM]
_u32.IsWindowVisible.argtypes = [wt.HWND]
_u32.IsIconic.argtypes = [wt.HWND]
_u32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
_u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]


class _POINT(ctypes.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG)]


_u32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(_POINT)]
_u32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
_u32.GetCursorPos.restype = wt.BOOL


def cursor_screen_pos():
    p = _POINT()
    if _u32.GetCursorPos(ctypes.byref(p)):
        return int(p.x), int(p.y)
    return None


def game_window_rect(hwnd, wanted):
    if not _u32.IsWindowVisible(hwnd) or _u32.IsIconic(hwnd):
        return None
    pid = wt.DWORD()
    _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value not in wanted:
        return None
    r, origin = wt.RECT(), _POINT()
    if not (_u32.GetClientRect(hwnd, ctypes.byref(r))
            and _u32.ClientToScreen(hwnd, ctypes.byref(origin))):
        return None
    if r.right >= 800 and r.bottom >= 600 and origin.x > -30000:
        return (int(hwnd), origin.x, origin.y, r.right, r.bottom)


def find_game_windows(pids):
    wanted = set(pids)
    found = []

    @_EnumProc
    def cb(hwnd, _lp):
        rect = game_window_rect(hwnd, wanted)
        if rect:
            found.append(rect)
        return True

    _u32.EnumWindows(cb, 0)
    found.sort(key=lambda t: -(t[3] * t[4]))
    return found


def playfield(rect):
    """Find the inset game surface, excluding the title bar and bottom strip."""
    hwnd, left, top, w, h = rect
    children = []

    @_EnumProc
    def collect(child, _):
        r, pt = wt.RECT(), _POINT()
        if (_u32.IsWindowVisible(child) and _u32.GetClientRect(child, ctypes.byref(r))
                and _u32.ClientToScreen(child, ctypes.byref(pt))
                and r.right >= w * .9 and r.bottom >= h * .75
                and abs(r.bottom / r.right - 536 / 800) < .01):
            children.append((pt.x, pt.y, r.right, r.bottom))
        return True

    _u32.EnumChildWindows(wt.HWND(hwnd), collect, 0)
    return max(children, key=lambda r: r[2]*r[3], default=None)


def aim_cursor(rect, surface, cursor, inp, previous=None):
    """Use client pixels directly. Only convert logical game input off surface."""
    left, top, width, height = surface or rect[1:]
    if cursor is not None:
        x, y = cursor
        if left <= x < left + width and top <= y < top + height:
            return cursor, "physical"
    # The game keeps its last cursor when the pointer leaves the playfield.
    # Its coordinates are local to the 800 x 536 child, not the parent window.
    x, y = inp.get("mouse_raw_x"), inp.get("mouse_raw_y")
    if previous and previous[:3] == (rect, x, y) and x is not None and y is not None:
        return previous[3], "last_physical"
    if (surface and isinstance(x, int) and isinstance(y, int)
            and 0 <= x < 800 and 0 <= y < 536):
        return (left + x * width / 800, top + y * height / 536), "scaled_game"
    return None, "outside"


class NativeOverlay:
    """Per-pixel-alpha native overlay (UpdateLayeredWindow) with PIL rendering."""
    FONTS = (r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\msyh.ttc",
             r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\simsun.ttc")

    def __init__(self):
        self.visible = True
        self.rect = None
        self.layer = None
        self._fonts = {}
        self._background = self._background_key = None

    def _font(self, size, bold=False):
        key = (int(size), bool(bold))
        if key not in self._fonts:
            f = ImageFont.load_default()
            for path in self.FONTS:
                try:
                    f = ImageFont.truetype(path, int(size))
                    break
                except Exception:
                    continue
            self._fonts[key] = f
        return self._fonts[key]

    def _ensure(self, w, h):
        if self.layer is None or (self.layer.sw, self.layer.sh) != (w, h):
            if self.layer is not None:
                self.layer.close()
            self.layer = NativeLayer(w, h)
            if not self.visible:
                self.layer.hide()

    def place(self, rect):
        _, x, y, w, h = rect
        self._ensure(w, h)
        self.rect = rect
        if self.visible and not self.layer.shown:
            self.layer.show()

    def hide(self):
        if self.layer is not None:
            self.layer.hide()

    def clear(self):
        if self.layer is not None and self.rect is not None and self.visible:
            _, x, y, w, h = self.rect
            self.layer.begin()
            self.layer.present(x, y)

    def toggle(self):
        self.visible = not self.visible
        if self.layer is not None:
            self.layer.show() if self.visible else self.layer.hide()

    def close(self):
        if self.layer is not None:
            self.layer.close()
            self.layer = None

    def size(self):
        return (self.rect[3], self.rect[4]) if self.rect else (0, 0)

    def map_xy(self, nx, ny, local_only=False):
        _, left, top, w, h = self.rect
        fx, fy = w / CAL_BASE_W, h / CAL_BASE_H
        px = CAL_BX * fx + CAL_SX * fx * nx
        py = CAL_BY * fy - CAL_SY * fy * ny
        if local_only:
            return px, py
        return left + px, top + py

    def screen_to_norm(self, sx, sy):
        _, left, top, w, h = self.rect
        fx, fy = w / CAL_BASE_W, h / CAL_BASE_H
        return ((sx - left - CAL_BX * fx) / (CAL_SX * fx),
                (CAL_BY * fy - (sy - top)) / (CAL_SY * fy))

    @staticmethod
    def _line(draw, pts, color, width, halo=True):
        if len(pts) < 2:
            return
        if halo:
            # All colours below are BGRA, matching the native bitmap.
            draw.line(pts, fill=(12, 20, 4, 255), width=width + 5, joint="curve")
        draw.line(pts, fill=color, width=width, joint="curve")

    def _badge(self, draw, text, x, y, border=(255, 229, 0, 255)):
        f = self._font(13, True)
        bb = draw.textbbox((0, 0), text, font=f)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        draw.rounded_rectangle([x, y, x + tw + 18, y + th + 12], radius=6,
                               fill=(18, 12, 8, 255), outline=border, width=1)
        draw.text((x + 9, y + 5), text, font=f, fill=(255, 255, 255, 255))
        return tw + 18, th + 12

    def draw(self, balls, traj=None, moving=False, badge="", dirvec=None, speed=0.0, shot=None):
        if not self.rect or not self.visible:
            return
        _, wx, wy, w, h = self.rect
        self._ensure(w, h)
        fx = w / CAL_BASE_W
        rx, ry = R * CAL_SX * fx, R * CAL_SY * h / CAL_BASE_H
        # While charging the meter label changes independently of the reference path.
        key = (w, h, shot, badge if moving else None, id(traj)) if moving or (shot and traj) else None
        if key is not None and self._background_key == key:
            d = self.layer.begin(self._background)
        else:
            d = self.layer.begin()
            positions = ({i: (x, y) for i, x, y in shot.positions} if shot else
                         {b.index: (b.x, b.y) for b in balls})
            self._draw_paths(d, positions, dirvec, speed, traj, rx, ry, w, h)
            if moving and badge:
                self._badge(d, "v16 · " + badge, 12, 61)
            self._background = self.layer.snapshot() if key else None
            self._background_key = key

        if badge and not moving:
            self._badge(d, "v16 · " + badge, 12, 61)

        # 1) live memory ball positions ------------------------------------
        for b in balls:
            px, py = self.map_xy(b.x, b.y, local_only=True)
            col = (255, 255, 255, 255) if b.index == 0 else (255, 229, 0, 255)
            d.ellipse([px - rx, py - ry, px + rx, py + ry], outline=col, width=2)

        self.layer.present(wx, wy)

    def _draw_paths(self, d, positions, dirvec, speed, traj, rx, ry, w, h):
        rr_ball = rx + 2.0
        cue = positions.get(0)
        if cue is not None and dirvec is not None and traj is None and speed > 0:
            incoming, outgoing = guide(positions, dirvec, speed)
            for segment, color in ((incoming, (123, 250, 80, 255)), (outgoing, (70, 190, 255, 255))):
                if segment:
                    self._line(d, [self.map_xy(*point, local_only=True) for point in segment], color, 3)
            if outgoing:
                hx, hy = self.map_xy(*incoming[1], local_only=True)
                d.ellipse([hx - rx, hy - ry, hx + rx, hy + ry],
                          outline=(255, 255, 255, 255), width=1)

        # When not charging (built-in meter inactive) still show a short thin
        # direction hint from cue towards the mouse, without inventing power.
        if cue is not None and dirvec is not None and traj is None and speed <= 0:
            cx, cy = self.map_xy(cue[0], cue[1], local_only=True)
            dx, dy = dirvec
            # 0.24 normalized units direction tick
            ex, ey = self.map_xy(cue[0] + dx * 0.24, cue[1] + dy * 0.24, local_only=True)
            self._line(d, [(cx, cy), (ex, ey)], (123, 250, 80, 255), 2)
            d.ellipse([ex - 5, ey - 5, ex + 5, ey + 5], outline=(123, 250, 80, 255), width=2)

        # 3) predicted paths from current ball positions + mouse dir + force
        if traj is not None:
            # cue trajectory (green)
            cue_pts = [self.map_xy(x, y, local_only=True) for x, y in traj.cue_path]
            self._line(d, cue_pts, (123, 250, 80, 255), 3)

            first_idx = traj.first_contact.get("ball") if traj.first_contact else None
            # first contacted object ball (amber), additional moving balls (lilac)
            for idx in sorted(traj.ball_paths.keys()):
                if idx == 0:
                    continue
                pts = [self.map_xy(x, y, local_only=True) for x, y in traj.ball_paths[idx]]
                if len(pts) < 2:
                    continue
                if idx == first_idx:
                    self._line(d, pts, (70, 190, 255, 255), 3)
                else:
                    self._line(d, pts, (255, 146, 196, 255), 2)

            # Filled dots mark predicted rests. Pockets have separate rings.
            sunk = {pk["ball"] for pk in traj.pocketed}
            if traj.events[-1].get("reason") == "all_stopped":
                for idx in traj.ball_paths.keys() - sunk:
                    x, y = self.map_xy(*traj.final_positions[idx], local_only=True)
                    color = ((123,250,80,255) if idx == 0 else
                             (70,190,255,255) if idx == first_idx else (255,146,196,255))
                    d.ellipse((x-5, y-5, x+5, y+5), fill=color, outline=(0,0,0,255), width=2)

            # first contact marker
            fc = traj.first_contact
            if fc:
                pos = fc.get("cue_point")
                if pos:
                    hx, hy = self.map_xy(pos[0], pos[1], local_only=True)
                    d.ellipse([hx - rx, hy - ry, hx + rx, hy + ry], outline=(255, 255, 255, 255), width=2)

            # predicted pockets (magenta rings)
            for pk in traj.pocketed:
                pos = pk.get("position")
                if not pos:
                    continue
                ix, iy = self.map_xy(pos[0], pos[1], local_only=True)
                rr_p = rr_ball + 4
                d.ellipse([ix - rr_p, iy - rr_p, ix + rr_p, iy + rr_p], outline=(160, 90, 255, 255), width=3)
                label = "进袋"
                f = self._font(13, True)
                bb = d.textbbox((0, 0), label, font=f)
                lx = min(max(6, ix + 24), w - (bb[2] - bb[0]) - 28)
                ly = min(max(6, iy - 28), h - 30)
                d.rounded_rectangle([lx - 5, ly - 3, lx + bb[2] - bb[0] + 7, ly + bb[3] - bb[1] + 6],
                                    radius=4, fill=(18, 8, 25, 255), outline=(160, 90, 255, 255), width=1)
                d.text((lx, ly), label, font=f, fill=(205, 170, 255, 255))




class App:
    def __init__(self, root, args):
        import tkinter as tk
        from tkinter import font as tkfont
        self.root = root
        self.args = args
        self.interval = max(40, int(args.interval))
        self.paused = False
        self.overlay_on = not args.no_overlay
        self.source_mode = args.source if args.source in ("auto", "q", "g") else "auto"
        self.source_cycle = ["auto", "q", "g"]
        self.pid_hint = args.pid
        self.flip_dir = bool(args.flip_dir)
        self.fixture = json.loads(Path(args.fixture).read_text(encoding="utf-8")) if args.fixture else None
        self.close_at = time.time() + args.auto_close / 1000.0 if args.auto_close else None
        self.worker = TrajectoryWorker()
        self.shots = ShotHold()
        self.record = None if self.fixture else ShotLog(APP_DIR/'work'/'shots_log')
        self.use_calibration = tk.BooleanVar(value=False)
        self._logger = ThreadPoolExecutor(max_workers=1)
        self._saving = None
        self.forecast = Forecast(self.worker)
        self.aim_filter = AimFilter()
        self._last_frame = None
        self._previous_cursor = None
        self._surface_rect = None
        self._surface = None
        self._next_panel = 0.
        self._last_error = None
        self._cached_pid = None
        root.title("桌Q 实时轨迹覆盖层 v16 ·  控制台")
        root.configure(bg=BG)
        root.geometry("450x700+18+55")
        root.resizable(False, False)
        title_font = tkfont.Font(family="Microsoft YaHei UI", size=13, weight="bold")
        ui_font = tkfont.Font(family="Microsoft YaHei UI", size=10)
        small_font = tkfont.Font(family="Microsoft YaHei UI", size=9)
        tk.Label(root, text="桌Q · 实时物理轨迹覆盖层", bg=BG, fg=TEXT, font=title_font, anchor="w").pack(fill="x", padx=14, pady=(12, 2))
        self.subtitle = tk.Label(root, text="初始化…", bg=BG, fg=ACCENT, font=ui_font, anchor="w", justify="left")
        self.subtitle.pack(fill="x", padx=14, pady=(0, 6))
        settings = tk.Frame(root, bg=BG)
        settings.pack(fill="x", padx=14, pady=(0, 6))
        tk.Label(settings, text="蓄力防抖", font=ui_font, bg=BG, fg=TEXT).pack(side="left")
        self.deadzone = tk.IntVar(value=3)
        tk.Scale(settings, variable=self.deadzone, from_=0, to=8, orient="horizontal",
                 length=145, bg=BG, fg=TEXT, troughcolor=PANEL, activebackground=ACCENT,
                 highlightthickness=0, bd=0).pack(side="left", padx=10)
        tk.Label(settings, text="像素 · 0 关闭", font=small_font, bg=BG, fg=DIM).pack(side="left")
        self.lock_preview = tk.BooleanVar(value=True)
        self.auto_shot = tk.BooleanVar(value=True)
        self.enter_key_enabled = tk.BooleanVar(value=False)
        self.enter_key = PlannedCharge() if self.record else None
        self.table_input = TableInput(self.enter_key) if self.enter_key else None
        self.preview_pct = tk.IntVar(value=100)
        if self.record:
            actions = tk.Frame(root, bg=BG)
            actions.pack(fill="x", padx=12)
            for label,option in [("F8 一键出杆",self.auto_shot),("回车手动",self.enter_key_enabled),("蓄力锁方向",self.lock_preview)]:
                tk.Checkbutton(actions,text=label,variable=option,font=ui_font,
                               bg=BG,fg=TEXT,selectcolor=PANEL).pack(side="left")

            power = tk.Frame(root, bg=BG)
            power.pack(fill="x", padx=12)
            tk.Label(power,text="目标力度",font=ui_font,bg=BG,fg=TEXT).pack(side="left")
            self.power_scale=tk.Scale(power, variable=self.preview_pct, from_=2, to=100, orient="horizontal",
                     length=165, bg=BG, fg=TEXT, troughcolor=PANEL, highlightthickness=0)
            self.power_scale.pack(side="left")
            self.preview_pct.trace_add("write",self.power_changed)
            tk.Label(power, text="% · 滚轮 ±2 · Shift ±1", font=small_font, bg=BG, fg=DIM).pack(side="left")
            row = tk.Frame(root, bg=BG)
            row.pack(fill="x", padx=12, pady=3)
            tk.Button(row, text="上杆对照", command=self.open_last, font=ui_font, bg=PANEL, fg=ACCENT).pack(side="left")
            tk.Button(row, text="全部记录", command=lambda: os.startfile(self.record.root),
                      font=ui_font, bg=PANEL, fg=TEXT).pack(side="left", padx=6)
            tk.Checkbutton(row, text="自动校准", variable=self.use_calibration, font=ui_font,
                           bg=BG, fg=TEXT, selectcolor=PANEL).pack(side="left")
            self.record_label = tk.Label(root, text="等待第一杆", font=small_font, bg=BG, fg=ACCENT, anchor="w")
            self.record_label.pack(fill="x", padx=14)
        self.text = tk.Text(root, bg=PANEL, fg=TEXT, font=ui_font, wrap="word", relief="flat",
                            padx=10, pady=8, height=28, highlightthickness=0)
        self.text.pack(fill="both", expand=True, padx=12, pady=(0, 6))
        self.text.tag_configure("h", foreground=ACCENT, font=("Microsoft YaHei UI", 10, "bold"))
        self.text.tag_configure("warn", foreground=ORANGE)
        self.text.tag_configure("dim", foreground=DIM)
        self.footer = tk.Label(root, text="P暂停 · G切源 · O覆盖层 · I反向 · Esc退出", bg=BG, fg=DIM, font=small_font, anchor="w")
        self.footer.pack(fill="x", padx=14, pady=(0, 10))

        root.bind("<Key-p>", self.toggle_pause)
        root.bind("<Key-P>", self.toggle_pause)
        root.bind("<Key-g>", self.cycle_source)
        root.bind("<Key-G>", self.cycle_source)
        root.bind("<Key-o>", self.toggle_overlay_key)
        root.bind("<Key-O>", self.toggle_overlay_key)
        root.bind("<Key-i>", self.toggle_flip)
        root.bind("<Key-I>", self.toggle_flip)
        root.bind("<Escape>", lambda e: self.on_close())
        self.overlay = NativeOverlay()
        self.overlay.visible = self.overlay_on
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(80, self._tick)
        if self.enter_key:
            root.after(8,self.poll_enter)

    def power_changed(self,*_):
        self.enter_key.percent=self.preview_pct.get()

    def poll_enter(self):
        ctl=self.enter_key
        if self.paused or not self.overlay_on or not (self.auto_shot.get() or self.enter_key_enabled.get()):
            ctl.stop()
        ctl.enabled=self.auto_shot.get()
        ctl.manual=self.enter_key_enabled.get()
        if ctl.target and ctl.goal is None and not ctl.manual:
            ctl.cancel()
        ctl.poll()
        if self.preview_pct.get()!=ctl.percent:
            self.preview_pct.set(ctl.percent)
        self.table_input.enable(bool(ctl.enabled and ctl.context and
                                    (ctl.available() or ctl.goal is not None)))
        self.root.after(8,self.poll_enter)

    def open_last(self):
        path = self.record.last or self.record.root / 'latest.html'
        if path.is_file():
            os.startfile(path)
        else:
            self.record.status = "尚未生成报告，请先完成一杆"

    def on_close(self):
        if self.table_input:
            self.table_input.close()
        if self.enter_key:
            self.enter_key.stop()
        if self.record:
            self.record.close()
        self.worker.close()
        self._logger.shutdown(wait=False, cancel_futures=True)
        try:
            self.overlay.close()
        finally:
            self.root.destroy()

    def toggle_pause(self, _e=None):
        self.paused = not self.paused
        if self.record and self.paused:
            self.enter_key.stop()
            self.record.finish(False)

    def cycle_source(self, _e=None):
        if self.fixture:
            return
        i = self.source_cycle.index(self.source_mode)
        self.source_mode = self.source_cycle[(i + 1) % len(self.source_cycle)]

    def toggle_overlay_key(self, _e=None):
        self.overlay_on = not self.overlay_on
        if self.overlay_on != self.overlay.visible:
            self.overlay.toggle()

    def toggle_flip(self, _e=None):
        self.flip_dir = not self.flip_dir

    # ------------------------------------------------------------- reading
    @staticmethod
    def _positions(entries, active_map=None):
        out = []
        for i, b in enumerate(entries):
            if active_map is not None and i < len(active_map) and not active_map[i]:
                continue
            x, y = float(b["x"]), float(b["y"])
            if math.isfinite(x) and math.isfinite(y) and abs(x) < 2.4 and abs(y) < 1.6:
                out.append((i, x, y))
        return out

    @staticmethod
    def _valid(pos):
        return len(pos) >= 1 and len({(round(x, 3), round(y, 3)) for _, x, y in pos}) >= min(2, len(pos))

    def _choose(self, snap, mode):
        gb = snap.get("g_balls")
        active = [bool(b.get("active")) for b in gb] if gb else None
        if active:
            active[0] = True       # cue ball can temporarily have G.active=0 while placed/aimed
        qp = self._positions(snap.get("state_b", []), active) if snap.get("state_b") else []
        gp = self._positions(gb, active) if gb else []
        q_ok, g_ok = self._valid(qp), self._valid(gp)
        if mode == "g":
            if g_ok:
                return gp, "G.render(强制)"
            raise RuntimeError("G 球位无效；按 G 切回 auto")
        if mode == "q":
            if q_ok:
                return qp, "Q.stateB(强制)"
            raise RuntimeError("Q.stateB 球位无效；按 G 切到 auto")
        if q_ok:
            return qp, "Q.stateB(实时物理状态)"
        if g_ok:
            return gp, "G(备用:Q尚未初始化)"
        raise RuntimeError("Q.stateB/G 均无有效球位（可能未进入球桌或正在初始化）")

    def read_live(self):
        preferred = self.pid_hint or self._cached_pid
        pids = [preferred] if preferred else mem_reader.find_pids()
        if not pids:
            raise RuntimeError("未找到 PocketRPG.exe：请先进入桌Q球桌")
        last_err = None
        for pid in pids:
            try:
                snap = mem_reader.read_snapshot(pid, "q")
                pos, src = self._choose(snap, self.source_mode)
                self._cached_pid = pid
                return snap, pos, src
            except PermissionError:
                raise
            except Exception as e:
                last_err = e
        self._cached_pid = None
        raise RuntimeError(str(last_err) if last_err else "读取失败")

    def _set_text(self, chunks):
        self.text.config(state="normal")
        self.text.delete("1.0", "end")
        for txt, tag in chunks:
            self.text.insert("end", txt, tag or ())
        self.text.config(state="disabled")

    # ---------------------------------------------------------------- tick
    def _tick(self):
        if self.close_at and time.time() >= self.close_at:
            self.on_close()
            return
        if self.paused:
            self.root.after(self.interval, self._tick)
            return
        active_power_for_sched = False
        started = time.perf_counter()
        moving = False
        active_power = meter_active = False
        force = 0.0
        speed = 0.0
        dirvec = None
        params = preview_params = ()
        memory_aim = False
        try:
            fx = fy = None
            if self.fixture is not None:
                pos = [(int(b["index"]), float(b["x"]), float(b["y"])) for b in self.fixture["balls"]]
                src = "FIXTURE"
                snap = None
                pid = self.pid_hint or 0
                inp = {}
                force = float(self.fixture.get("force", 0.6))
                active_power = force > 0
                d = self.fixture.get("dir", [1.0, 0.0])
                dn = math.hypot(d[0], d[1]) or 1.0
                dirvec = (self.flip_dir and -1 or 1) * d[0] / dn, (self.flip_dir and -1 or 1) * d[1] / dn
                cue = next((b for b in pos if b[0]==0),None)
                if cue and dn:
                    params = (cue[1]+dirvec[0],cue[2]+dirvec[1],0.,0.,0)
                wins = find_game_windows([pid]) if pid else []
                if wins:
                    self.overlay.place(wins[0])
                elif self.overlay.visible:
                    self.overlay.place((0, 0, 0, 1400, 1050))
            else:
                snap, pos, src = self.read_live()
                pid = snap["pid"]
                inp = snap.get("input", {}) or {}
                cached = self.overlay.rect
                rect = game_window_rect(cached[0], (pid,)) if cached else None
                if not rect:
                    rect = next(iter(find_game_windows([pid])), None)
                if not rect:
                    self.overlay.hide()
                    self.overlay.rect = None
                    raise RuntimeError("已读到球位但找不到可见的 PocketRPG 游戏窗口")
                self.overlay.place(rect)

                # physical motion straight from Q velocity fields
                st = snap.get("state_b") or []
                gb = snap.get("g_balls") or []
                for i, b in enumerate(st):
                    if i < len(gb) and not gb[i].get("active") and i != 0:
                        continue
                    if abs(float(b.get("vx", 0.0))) >= 0.01 or abs(float(b.get("vy", 0.0))) >= 0.01:
                        moving = True
                        break

                # Live force from the meter's float value.  The object keeps a
                # valid resting value even when active==0 (observed: value=-17
                # => 100%).  This is what lets the preview lines follow the
                # mouse continuously; while LMB is held active==1 and value
                # sweeps in real time.  frozen==1 is the just-released shot.
                meter_active = bool(inp.get("power_active")) and not bool(inp.get("power_frozen"))
                pv = inp.get("power_value")
                if meter_active:
                    force = float(inp.get("force01", 0.0))
                elif isinstance(pv, (int, float)) and math.isfinite(float(pv)) and -130.0 <= float(pv) <= -15.0:
                    force = max(0.0, min(1.0, (float(pv) + 120.0) / 103.0))
                    if abs(force) <= 0.01:
                        force = 0.02
                else:
                    force = 0.0
                active_power = force > 0.0005

                if not st and self.shots.previous and self.shots.source == (pid, src):
                    previous = {i: (x, y) for i, x, y in self.shots.previous}
                    moving = any(i in previous and math.dist(previous[i], (x, y)) > .00001
                                 for i, x, y in pos)

                if not moving and not self.shots.held and self.source_mode == "auto" and src.startswith("Q"):
                    pos = resolve_respots(pos, gb)
                if self._surface_rect != rect:
                    self._surface = playfield(rect)
                    self._surface_rect = rect if self._surface else None
                cur = cursor_screen_pos()
                if moving:
                    self._previous_cursor = None
                point, mouse_src = aim_cursor(rect, self._surface, cur, inp, self._previous_cursor)
                if mouse_src == "physical" and not moving:
                    self._previous_cursor = (rect, inp.get("mouse_raw_x"), inp.get("mouse_raw_y"), point)
                elif mouse_src != "last_physical":
                    self._previous_cursor = None
                screen_point = point
                point, memory_aim = input_point(self._surface, point, inp)
                if memory_aim:
                    mouse_src = "game_float"
                eligible = ((self.auto_shot.get() or self.enter_key_enabled.get()) and self._surface and not moving
                            and not self.shots.held and self.overlay_on and inp.get("power_value") is not None
                            and any(i==0 for i,x,y in pos))
                ctl=self.enter_key
                maximum=58 if inp.get("span_short") else 100
                if maximum!=ctl.maximum:
                    ctl.maximum=maximum
                    self.power_scale.configure(to=maximum)
                    ctl.percent=min(ctl.percent,maximum)
                if ctl.last_goal and not ctl.anchor and not moving and not self.shots.held and time.monotonic()>ctl.until+1:
                    ctl.last_goal=None
                ctl.arm((rect[0],pid,self._surface) if eligible else None,meter_active)
                ctl.meter(force)
                if ctl.last_goal is not None and moving:
                    inp["planned_force"]=ctl.last_goal
                    ctl.last_goal=None
                if eligible and self.enter_key.anchor:
                    point = self.enter_key.anchor
                    mouse_src = "F8" if ctl.goal or ctl.last_goal else "enter"
                    memory_aim = False
                unfiltered = point
                point = self.aim_filter.update((pid, rect, moving, self.flip_dir), point,
                                               meter_active and not moving, self.deadzone.get(), started, self.lock_preview.get())
                if point != unfiltered:
                    mouse_src = "stabilized"
                cue = next((b for b in pos if b[0] == 0), None)

                def direction_at(pixel):
                    if pixel is None or cue is None:
                        return None, None, None
                    x,y = (aim_table_point(self._surface, pixel) if self._surface
                           else self.overlay.screen_to_norm(*pixel))
                    if x is None:
                        return x,y,None
                    dx,dy = x-cue[1],y-cue[2]
                    length = math.hypot(dx,dy)
                    sign = -1 if self.flip_dir else 1
                    return x,y,((sign*dx/length,sign*dy/length) if length>.015 else None)

                fx,fy,dirvec = direction_at(point)
                ax,ay,raw_direction = direction_at(unfiltered)
                ctl.aim=point if raw_direction and not self.flip_dir else None
                if cue:
                    tip = (*inp.get("tip",(0.,0.)),inp.get("elevation",0))
                    def shot_params(x,y):
                        if self.flip_dir:
                            x,y = 2*cue[1]-x,2*cue[2]-y
                        return (x,y,*tip)
                    if raw_direction:
                        params = shot_params(ax,ay)
                    if dirvec:
                        preview_params = shot_params(fx,fy)

            balls = [{"index": i, "x": x, "y": y} for i, x, y in sorted(pos)]

            traj = None
            traj_err = None
            traj_elapsed = None
            traj_key = None
            meter_force = force
            positions = tuple(sorted(pos))
            shot = self.shots.update((pid, src), positions, raw_direction if snap else dirvec, force, moving,
                                     bool(inp.get("power_frozen")), started, params,
                                     inp.get("release_params") if not self.flip_dir else None)
            in_motion = moving
            moving = self.shots.held
            fixed = bool(snap is not None and not moving and self.auto_shot.get()
                         and (not meter_active or ctl.goal is not None or (ctl.anchor and ctl.last_goal)))
            if self.record:
                raw = shot
                shot = self.record.corrected(raw, moving, self.use_calibration.get())
                self.record.observe((pid, src), snap, pos, raw, shot, in_motion, moving, started,
                                    (CAL_SX*rect[3]/CAL_BASE_W, CAL_SY*rect[4]/CAL_BASE_H))
                if not moving:
                    # Only the display is damped. The release always uses the last raw aim.
                    if fixed:
                        force = ctl.goal or (ctl.anchor and ctl.last_goal) or ctl.percent/100
                        active_power = True
                    preview = Shot(positions, dirvec, force, preview_params) if dirvec and force>.0005 else None
                    shot = self.record.corrected(preview, False, self.use_calibration.get())
                    if shot:
                        dirvec, force = shot.direction, shot.force
                    if meter_active:
                        base = self._surface or rect[1:]
                        def local(p):
                            return (p[0]-base[0], p[1]-base[1]) if p else None
                        self.record.note_aim(started, dict(size=base[2:], surface=bool(self._surface),
                            cursor=local(screen_point), preview=local(point), direction=raw_direction,
                            planned_force=ctl.goal or ctl.last_goal, enter=mouse_src=="enter", memory_aim=memory_aim, logical=inp.get("logical_aim"), params=params,
                            preview_direction=dirvec, meter_force=meter_force, preview_force=force))
            if moving:
                dirvec = shot.direction if shot else None
                force = shot.force if shot else 0.
                active_power = shot is not None
            if shot:
                speed = float(G.max_speed) * shot.force
                traj_key = (pid, src, shot)
            result = self.forecast.update(traj_key, meter_active and not moving and not fixed, started)
            path_force = force
            if result:
                result_key, traj, traj_err, traj_elapsed, _ = result
                path_force = result_key[2].force
            truncated = traj is not None and traj.events[-1].get("reason") == "max_ms"
            traj_lag = traj_key is not None and not traj_err and (traj is None or path_force != force)
            if src.startswith("Q"):
                tag = "Q实时"
            elif src.startswith("G"):
                tag = "G备用"
            else:
                tag = "回放"
            ang_deg = math.degrees(math.atan2(dirvec[1], dirvec[0])) if dirvec else None
            if moving:
                badge = f"本杆轨迹 {force:.1%} · " + ("已锁定" if traj else "首段预览" if shot else "等待停稳")
                sub = f"{'管理员读取' if snap is not None else '演示'} | PID {pid} | {src} | 运动中(实时追踪球位)"
            elif dirvec is None:
                badge = f"{tag} · {len(balls)}球 · 等待鼠标"
                sub = f"管理员读取 | PID {pid} | {src}"
            elif active_power:
                meter_tag = "扫动中" if (snap is not None and meter_active) else ("锁定" if (snap is not None and inp.get("power_frozen")) else "")
                badge = f"力度 {force * 100:.1f}% · 初速 {speed:.2f} · 方向 {ang_deg:+.1f}°" + (f" · {meter_tag}" if meter_tag else "")
                if fixed:
                    badge = f"目标 {force:.0%} · 方向 {ang_deg:+.2f}°"
                    if meter_active:
                        badge += f" · 实时力度 {meter_force:.1%}"
                if traj and path_force != force:
                    badge += f" · 线路 {path_force:.1%}"
                if meter_active and self.deadzone.get():
                    badge += " · 已锁方向" if self.lock_preview.get() else f" · 防抖 {self.deadzone.get()}px"
                if traj is None:
                    badge += " · 首段预览"
                sub = f"{'管理员读取' if snap is not None else '演示模式'} | PID {pid} | {src} | 实时轨迹"
            else:
                badge = f"方向 {ang_deg:+.1f}° · 按住左键扫动力度"
                sub = f"管理员读取 | PID {pid} | {src} | 待蓄力(仅显示方向提示)"
            native = bool(getattr(traj,"native",False))
            if shot and shot.params:
                badge += " · 原生" if native else " · 快算"
                if not moving and snap:
                    if self.enter_key.goal:
                        badge += " · 自动蓄力 · Esc 取消"
                    elif self.enter_key.anchor:
                        badge += " · 已松杆" if self.enter_key.last_goal else " · 回车"
                    elif fixed:
                        badge += " · 滚轮调力 · F8 出杆" if not self.flip_dir else " · 反向模式不可自动出杆"
                    else:
                        badge += " · 游戏瞄点" if memory_aim else " · 光标"
                    if self.table_input.error:
                        badge += " · "+self.table_input.error
                    if self.enter_key.error:
                        badge += " · "+self.enter_key.error
            if truncated:
                badge += " · 未算到停稳"
            if traj_err:
                badge += " · 计算异常"
            frame = (self.overlay.rect, self.overlay.visible, tuple(pos), badge, dirvec, speed, traj_key, path_force, traj is not None, native)
            if frame != self._last_frame:
                self.overlay.draw([SimpleNamespace(**b) for b in balls], traj=traj, moving=moving,
                                  badge=badge, dirvec=dirvec, speed=speed, shot=shot)
                self._last_frame = frame
            self._last_error = None
            active_power_for_sched = active_power or self.fixture is not None or self.enter_key_enabled.get() or self.auto_shot.get()
            if started < self._next_panel:
                return
            self._next_panel = started + 0.25
            if self.record:
                model = self.record.model
                label = '实测采样中' if self.record.current else self.record.status
                state = ('关闭' if not self.use_calibration.get() else
                         '已应用' if (model['gain'],model['angle']) != (1.,0.) else '未修正')
                self.record_label.config(text=f"{label} · 有效 {model['n']} 杆 · {state}")
            self.subtitle.config(text=sub, fg=ACCENT if traj is not None or moving else ORANGE)

            chunks = [(f"时间 {time.strftime('%H:%M:%S')}   {self.source_mode.upper()}   '{'反向' if self.flip_dir else '正向'}'\n", "dim")]
            chunks.append((f"球位来源: {src}   球数 {len(balls)}\n\n", "dim"))
            if snap is not None and not moving:
                chunks.append(("=== 鼠标 / 方向 ===\n", "h"))
                chunks.append((f"屏幕鼠标: {cur if cur else '?'}   游戏窗口: {self.overlay.rect[1:]}\n", None))
                if fx is not None:
                    chunks.append((f"球台归一化鼠标({mouse_src}): x={fx:+.3f}  y={fy:+.3f}\n", None))
                if inp:
                    chunks.append((f"游戏内存原始鼠标: {inp.get('mouse_raw_x')},{inp.get('mouse_raw_y')}\n", "dim"))
                if ang_deg is not None and dirvec:
                    chunks.append((f"瞄准方向: ({dirvec[0]:+.3f},{dirvec[1]:+.3f})  角度 {ang_deg:+.1f}°\n\n", "h"))
                else:
                    chunks.append(("鼠标离白球太近，等待有效方向\n\n", "warn"))
                chunks.append(("=== 实时力度 ===\n", "h"))
                chunks.append((f"active={inp.get('power_active')}  value={inp.get('power_value')}  "
                               f"frozen={inp.get('power_frozen')}  spanShort={inp.get('span_short')}\n", None))
                chunks.append((f"力度计={meter_force:.1%}  线路力度={force:.1%}  预测初速={speed:.2f}"
                               + ("  (左键按住:实时扫动)" if meter_active else "  (待机基准值)")
                               + "\n", "warn" if active_power else None))
                if "g_shot_force" in snap:
                    chunks.append((f"(物理端 G+0x2D0 上次设定值={snap['g_shot_force']:.4f})\n", "dim"))
                chunks.append(("滚轮调力，F8 按一次出杆。Esc 或右键取消。手动仍可按住鼠标左键。\n\n", "dim"))
            elif self.fixture is not None:
                chunks.append((f"FIXTURE 回放: 力度={force*100:.0f}%  初速={speed:.2f}  方向={dirvec}\n\n", "dim"))

            if moving:
                if shot:
                    chunks.append((f"本杆已锁定  方向 {ang_deg:+.1f}°  力度 {force:.1%}\n球圈跟随实时位置，全部停稳后重新瞄准。\n", "warn"))
                else:
                    chunks.append(("没有出杆前的记录，等待球停稳。\n", "warn"))
            elif traj is not None:
                chunks.append(("=== 本次击球预测 ===\n", "h"))
                fc = traj.first_contact
                if fc:
                    chunks.append((f"首碰估计: #{fc['ball']} {ball_label(fc['ball'])}  @ {fc['time_ms']}ms\n", None))
                else:
                    chunks.append(("首次撞球: 无（空杆）\n", None))
                nrail = sum(1 for e in traj.events if e.get("type") == "rail")
                if native:
                    nrail = "未采集"
                chunks.append((f"预测时长: {traj.duration_ms}ms   库边反弹: {nrail} 次\n", None))
                chunks.append((f"轨迹点: 白球{len(traj.cue_path)}  其他运动球 {[k for k in sorted(traj.ball_paths) if k != 0]}\n", None))
                if traj.pocketed:
                    for pk in traj.pocketed:
                        chunks.append((f"预测进袋: #{pk.get('ball')} {ball_label(int(pk.get('ball', 0)))} → {pk.get('pocket')} @ {pk.get('time_ms')}ms\n", "warn"))
                else:
                    chunks.append(("预测进袋: 无\n", "dim"))
                if truncated:
                    chunks.append(("达到 60 秒模拟上限，尚未停稳。\n", "warn"))
                if traj_elapsed is not None:
                    chunks.append((f"后台物理计算耗时: {traj_elapsed:.1f}ms" + ("  (后台正在按最新值更新)" if traj_lag else "  (已是最新)") + "\n", "dim"))
                chunks.append(("绿线=白球轨迹  橙线=第一颗被撞球  紫线=其他被撞球  粉圈=进袋  圆点=停球\n", "dim"))
            elif traj_err:
                chunks.append((f"轨迹预测失败: {traj_err}\n", "warn"))
            elif active_power and traj is None:
                chunks.append(("正在计算到停球，暂时显示首段预览…\n", "warn"))
            elif not active_power:
                chunks.append(("力度计数值不可用，暂时无法预测轨迹。\n", "warn"))
            else:
                chunks.append(("缺少有效鼠标方向，未预测。\n", "warn"))
            chunks.append(("\n力度→初速暂按 v0=5.6×force01 标定；若方向反了按 I。\n", "dim"))

            if self._saving is None or self._saving.done():
                self._saving = self._logger.submit(self._save_live, pid, src, pos, inp if snap else {}, {
                    "target_pct": self.preview_pct.get(), "native": native, "memory_aim": memory_aim, "meter_force": meter_force, "fixed_preview": fixed, "path_force": path_force, "deadzone_px": self.deadzone.get(),
                    "held": moving, "initial_positions": shot.positions if moving and shot else None,
                    "cursor_screen": cur if snap else None,
                    "aim_screen": point if snap else None,
                    "surface": self._surface,
                    "window": self.overlay.rect,
                    "cursor_norm": [fx, fy] if fx is not None else None,
                    "mouse_src": mouse_src if snap is not None else "fixture",
                    "dir": list(dirvec) if dirvec else None,
                    "angle_deg": ang_deg, "force": force, "active_power": active_power,
                    "speed": speed, "flip_dir": self.flip_dir,
                    "traj_elapsed_ms": traj_elapsed, "traj_lag": traj_lag,
                }, traj)
            self._set_text(chunks)
        except PermissionError as e:
            if self.enter_key:
                self.enter_key.stop()
            if self.record:
                self.record.finish(False)
            self._last_error = str(e)
            self._last_frame = None
            self.overlay.hide()
            self.subtitle.config(text="权限不足 / 被保护进程拒绝", fg="#ff5555")
            self._set_text([("无法读取 PocketRPG.exe 内存\n\n", "warn"), (str(e) + "\n\n", None),
                            ("请确认 UAC 点了“是”，或右键 exe → 以管理员身份运行。\n", None)])
            active_power_for_sched = False
        except Exception as e:
            if self.enter_key:
                self.enter_key.stop()
            if self._last_error == str(e):
                return
            if self.record:
                self.record.finish(False)
            self._last_error = str(e)
            self._last_frame = None
            try:
                self.overlay.clear()
                self.overlay.hide()
            except Exception:
                pass
            self.subtitle.config(text="等待球桌数据 / 重试中", fg=ORANGE)
            self._set_text([("暂未读到有效球局（自动重试中）\n\n", "warn"), (str(e) + "\n\n", None),
                            ("· 确认已在桌Q球桌界面；\n· 多个进程时可用 --pid 指定；\n· 按 G 切换 Q/G 数据源；\n· 按住左键才会扫动力度。\n", "dim")])
            try:
                outdir = APP_DIR / "work" / "live"
                outdir.mkdir(parents=True, exist_ok=True)
                (outdir / "last_error.txt").write_text(time.strftime("%Y-%m-%d %H:%M:%S ") + str(e) + "\n" + traceback.format_exc(), encoding="utf-8")
            except Exception:
                pass
            active_power_for_sched = False
        finally:
            target = 600 if self._last_error is not None else (16 if moving or active_power_for_sched else self.interval)
            elapsed = (time.perf_counter() - started) * 1000
            self.root.after(max(1, round(target - elapsed)), self._tick)

    def _save_live(self, pid, src, balls, inp, aim, traj):
        try:
            outdir = APP_DIR / "work" / "live"
            outdir.mkdir(parents=True, exist_ok=True)
            data = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "pid": pid, "source": src,
                    "active_balls": len(balls),
                    "balls": [{"index": i, "label": ball_label(i), "x": x, "y": y} for i, x, y in sorted(balls)],
                    "input": inp, "aim": aim}
            if traj is not None:
                data["trajectory"] = {
                    "duration_ms": traj.duration_ms, "native_velocity": getattr(traj,"velocity",None),
                    "stop_reason": traj.events[-1].get("reason"),
                    "final_positions": traj.final_positions,
                    "first_contact": ({k: v for k, v in traj.first_contact.items() if isinstance(v, (int, float, str))}
                                      if traj.first_contact else None),
                    "pocketed": [{"ball": int(pk.get("ball", -1)), "pocket": pk.get("pocket"),
                                  "time_ms": pk.get("time_ms")} for pk in traj.pocketed],
                    "rail_count": None if getattr(traj,"native",False) else sum(1 for e in traj.events if e.get("type") == "rail"),
                    "path_points": {str(k): len(v) for k, v in traj.ball_paths.items()},
                }
            else:
                data["trajectory"] = None
            text = json.dumps(data, ensure_ascii=False, indent=1)
            if self.fixture:
                (outdir / "demo_v16.json").write_text(text, encoding="utf-8")
                return
            (outdir / "latest_v16.json").write_text(text, encoding="utf-8")
            (outdir / "latest_aim.json").write_text(text, encoding="utf-8")
            try:
                (outdir / "last_error.txt").unlink(missing_ok=True)
            except Exception:
                pass
        except Exception:
            pass


def _demo_fixture():
    # standard starting layout for a synthetic no-game preview (proper colours/invariants)
    data = {"force": 0.62, "dir": [0.936, 0.352], "balls": [
        {"index": 0, "x": -1.2287, "y": 0.0},
        {"index": 1, "x": -0.9362, "y": -0.2925}, {"index": 2, "x": -0.9362, "y": 0.2925},
        {"index": 3, "x": -0.9362, "y": 0.0}, {"index": 4, "x": 0.0, "y": 0.0},
        {"index": 5, "x": 0.8007, "y": 0.0}, {"index": 6, "x": 1.4258, "y": 0.0},
        {"index": 7, "x": 0.9018, "y": 0.0},
        {"index": 8, "x": 0.9807, "y": 0.04555}, {"index": 9, "x": 0.9807, "y": -0.04555},
        {"index": 10, "x": 1.0596, "y": 0.0911}, {"index": 11, "x": 1.0596, "y": 0.0},
        {"index": 12, "x": 1.0596, "y": -0.0911},
        {"index": 13, "x": 1.1385, "y": 0.13665}, {"index": 14, "x": 1.1385, "y": 0.04555},
        {"index": 15, "x": 1.1385, "y": -0.13665}, {"index": 16, "x": 1.1385, "y": -0.04555},
        {"index": 17, "x": 1.2174, "y": 0.1822}, {"index": 18, "x": 1.2174, "y": 0.0911},
        {"index": 19, "x": 1.2174, "y": 0.0}, {"index": 20, "x": 1.2174, "y": -0.0911},
        {"index": 21, "x": 1.2174, "y": -0.1822}]}
    return data


def main(argv=None):
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--demo", action="store_true", help="不读游戏，用合成球位/固定力度演示轨迹绘制")
    ap.add_argument("--fixture", default=None, help="回放 JSON 球位/方向/力度绘制")
    ap.add_argument("--auto-close", type=int, default=0, help="毫秒后自动关闭（测试用）")
    ap.add_argument("--interval", type=int, default=80, help="静止未蓄力时刷新间隔 ms")
    ap.add_argument("--pid", type=int, default=None)
    ap.add_argument("--source", choices=["auto", "q", "g"], default="auto")
    ap.add_argument("--no-overlay", action="store_true")
    ap.add_argument("--no-elevate", action="store_true")
    ap.add_argument("--flip-dir", action="store_true", help="反向瞄准方向（若默认方向相反）")
    args = ap.parse_args(argv)

    if args.demo and not args.fixture:
        import tempfile
        tmp = APP_DIR / "work" / "live" / "_demo_input.json"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(_demo_fixture()), encoding="utf-8")
        args.fixture = str(tmp)
        args.no_elevate = True

    if not args.fixture and not args.no_elevate and not is_admin():
        if not elevate_self():
            try:
                ctypes.windll.user32.MessageBoxW(None, "需要管理员权限读取 PocketRPG.exe。\n请在 UAC 弹窗点“是”，或右键以管理员身份运行。", "桌Q实时轨迹覆盖层", 0x30)
            except Exception:
                pass
        return 0


    try:
        import tkinter as tk
        root = tk.Tk()
    except Exception as e:
        try:
            ctypes.windll.user32.MessageBoxW(None, f"无法创建界面: {e}", "桌Q实时轨迹覆盖层", 0x10)
        except Exception:
            pass
        return 1
    try:
        App(root, args)
        timer = ctypes.windll.winmm
        precise = timer.timeBeginPeriod(1) == 0
        try:
            root.mainloop()
        finally:
            if precise:
                timer.timeEndPeriod(1)
    except Exception:
        try:
            outdir = APP_DIR / "work" / "live"
            outdir.mkdir(parents=True, exist_ok=True)
            (outdir / "overlay_gui_error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        except Exception:
            pass
        return 1
    return 0


if __name__ == "__main__":
    mp.freeze_support()
    sys.exit(main())
