#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Native per-pixel-alpha layered overlay (UpdateLayeredWindow).

Unlike Tk's -transparentcolor (which uses a colour key and can't reliably be
click-through / sometimes disappears with WS_EX_TRANSPARENT), this creates a
real WS_EX_LAYERED popup with a 32-bit premultiplied BGRA DIB and pushes every
frame with UpdateLayeredWindow.  The window is topmost, never activates, and
has WS_EX_TRANSPARENT, so every mouse event passes to the game beneath it.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
from typing import Optional, Tuple

from PIL import ImageDraw
from PIL import Image

WS_EX_LAYERED = 0x00080000
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TRANSPARENT = 0x00000020
WS_POPUP = 0x80000000
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0
AC_SRC_ALPHA = 1
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER)]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class NativeLayer:
    def __init__(self, width: int, height: int):
        self.sw, self.sh = int(width), int(height)
        self._u32 = ctypes.WinDLL("user32", use_last_error=True)
        self._gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._hwnd = None
        self._hdc_screen = None
        self._memdc = None
        self._hbmp = None
        self._old_obj = None

        self._buf = None

        self._create_window()
        self.shown = True
        self._create_dib()

    def _create_window(self):
        u = self._u32
        u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p]
        u.CreateWindowExW.restype = wt.HWND
        k = self._k32
        k.GetModuleHandleW.argtypes = [wt.LPCWSTR]
        k.GetModuleHandleW.restype = wt.HMODULE
        ex = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT
        hwnd = u.CreateWindowExW(ex, "STATIC", "QQ2DPhysicsOverlay", WS_POPUP, 0, 0, self.sw, self.sh,
                                 None, None, k.GetModuleHandleW(None), None)
        if not hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self._hwnd = hwnd
        u.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
        u.SetWindowPos.restype = wt.BOOL
        u.SetWindowPos(hwnd, wt.HWND(HWND_TOPMOST), 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)
        u.ShowWindow(hwnd, SW_SHOWNOACTIVATE)

    def _create_dib(self):
        u, g = self._u32, self._gdi
        u.GetDC.argtypes = [wt.HWND]
        u.GetDC.restype = wt.HDC
        u.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
        u.ReleaseDC.restype = ctypes.c_int
        g.CreateCompatibleDC.argtypes = [wt.HDC]
        g.CreateCompatibleDC.restype = wt.HDC
        g.DeleteDC.argtypes = [wt.HDC]
        g.DeleteDC.restype = ctypes.c_int
        g.DeleteObject.argtypes = [wt.HGDIOBJ]
        g.DeleteObject.restype = ctypes.c_int

        self._hdc_screen = u.GetDC(None)
        if not self._hdc_screen:
            raise ctypes.WinError(ctypes.get_last_error())
        self._memdc = g.CreateCompatibleDC(self._hdc_screen)
        if not self._memdc:
            raise ctypes.WinError(ctypes.get_last_error())

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self.sw
        bmi.bmiHeader.biHeight = -self.sh  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        g.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
        g.CreateDIBSection.restype = wt.HBITMAP
        bits_ptr = ctypes.c_void_p()
        self._hbmp = g.CreateDIBSection(self._memdc, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
        if not self._hbmp:
            raise ctypes.WinError(ctypes.get_last_error())
        g.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
        g.SelectObject.restype = wt.HGDIOBJ
        self._old_obj = g.SelectObject(self._memdc, self._hbmp)
        arr_type = ctypes.c_uint8 * (self.sh * self.sw * 4)
        self._buf = ctypes.cast(bits_ptr, ctypes.POINTER(arr_type)).contents
        # Pillow shares the top-down DIB. Draw in byte order B,G,R,A.
        self._canvas = Image.frombuffer("RGBA", (self.sw, self.sh), self._buf,
                                        "raw", "RGBA", 0, 1)
        self._canvas.readonly = 0
        self._draw = ImageDraw.Draw(self._canvas)

        self._pt_dst = _POINT(0, 0)
        self._size = _SIZE(self.sw, self.sh)
        self._pt_src = _POINT(0, 0)
        self._blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        u.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.c_void_p, ctypes.c_void_p,
                                          wt.HDC, ctypes.c_void_p, wt.COLORREF, ctypes.c_void_p, wt.DWORD]
        u.UpdateLayeredWindow.restype = wt.BOOL

    def show(self):
        if self._hwnd:
            self._u32.ShowWindow(self._hwnd, SW_SHOWNOACTIVATE)
            self.shown = True

    def hide(self):
        if self._hwnd:
            self._u32.ShowWindow(self._hwnd, 0)  # SW_HIDE
            self.shown = False

    def _push(self):
        c = ctypes
        ok = self._u32.UpdateLayeredWindow(self._hwnd, self._hdc_screen, c.byref(self._pt_dst),
                                           c.byref(self._size), self._memdc, c.byref(self._pt_src),
                                           0, c.byref(self._blend), ULW_ALPHA)
        # re-assert TOPMOST after each update (the game itself is topmost during play)
        self._u32.SetWindowPos(self._hwnd, wt.HWND(HWND_TOPMOST), 0, 0, 0, 0,
                               SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

    def snapshot(self):
        return bytes(self._buf)

    def begin(self, background=None):
        self._gdi.GdiFlush()
        if background is None:
            ctypes.memset(self._buf, 0, len(self._buf))
        else:
            if len(background) != len(self._buf):
                raise ValueError("overlay background size mismatch")
            ctypes.memmove(self._buf, background, len(background))
        return self._draw

    def present(self, x: int, y: int):
        self._pt_dst.x, self._pt_dst.y = int(x), int(y)
        self._push()


    def close(self):
        self._draw = self._canvas = None
        try:
            if self._hwnd:
                self._u32.DestroyWindow(self._hwnd)
                self._hwnd = None
            if self._hbmp and self._memdc:
                old = self._old_obj
                if old:
                    self._gdi.SelectObject(self._memdc, old)
                self._gdi.DeleteObject(self._hbmp)
                self._hbmp = None
            if self._memdc:
                self._gdi.DeleteDC(self._memdc)
                self._memdc = None
            if self._hdc_screen:
                self._u32.ReleaseDC(None, self._hdc_screen)
                self._hdc_screen = None
        except Exception:
            pass
