#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mem_reader.py — read the live billiards state straight out of PocketRPG.exe
(PocketClient.dll). No screen capture, no image recognition.

Static layout recovered from PocketClient.dll (preferred base 0x10000000):
  RVA 0xDA51C  DAT_100da51c -> holder -> [holder+4] = Q (physics/game state, size 0x65c)
  RVA 0xDA480  DAT_100da480 -> G (geometry/render ball array, size 0x10d8)

  Q + 0x018 : state snapshot A (0x2dc bytes)
  Q + 0x2f4 : live state B (0x2dc bytes)  <-- simulated by FUN_10055730
  Q + 0x5d0 : ball count (int)

  within a state S:
    +0x004 + 4*i : x      +0x05c + 4*i : y
    +0x0b4 + 4*i : C      +0x10c + 4*i : D      +0x164 + 4*i : w
    +0x1bc + 4*i : vx     +0x214 + 4*i : vy
    +0x26c + i   : rolling flag

  G + 0x008 + 0x20*i : rendered ball i {x,y,...}; active byte at +0x1c (G+0x24+0x20*i)

NOTE: PocketRPG.exe is protected; reading its VM requires an elevated (administrator)
process. Without it OpenProcess returns error 5 and this script says so plainly.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import struct
import subprocess
import sys
from pathlib import Path

RVA_HOLDER = 0xDA51C
RVA_G = 0xDA480
RVA_POWER_OBJ = 0xD7F58       # PocketClient global -> live shot-power meter object
RVA_AIM_POINT_OBJ = 0xD7F3C   # cue-ball contact point (spin) widget, NOT power
RVA_MOUSE_RAW_X = 0xD5CF8     # last mouse x forwarded by PocketClientPlayMouse
RVA_MOUSE_RAW_Y = 0xD5CFC
Q_STATE_A = 0x18
Q_STATE_B = 0x2F4
Q_COUNT = 0x5D0
Q_SIZE = 0x65C
G_ENTRY0 = 0x8
G_STRIDE = 0x20
G_ACTIVE0 = 0x24
G_SIZE = 0x10D8

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TH32CS_SNAPPROCESS = 0x00000002
TH32CS_SNAPMODULE = 0x00000008
TH32CS_SNAPMODULE32 = 0x00000010
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
LIST_MODULES_ALL = 0x03

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
psapi = ctypes.WinDLL("psapi", use_last_error=True)

k32.OpenProcess.restype = wt.HANDLE
k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.CloseHandle.argtypes = [wt.HANDLE]
k32.ReadProcessMemory.restype = wt.BOOL
k32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
psapi.EnumProcessModules.restype = wt.BOOL
psapi.EnumProcessModules.argtypes = [wt.HANDLE, ctypes.POINTER(wt.HMODULE), wt.DWORD, ctypes.POINTER(wt.DWORD)]
psapi.EnumProcessModulesEx.restype = wt.BOOL
psapi.EnumProcessModulesEx.argtypes = [wt.HANDLE, ctypes.POINTER(wt.HMODULE), wt.DWORD,
                                        ctypes.POINTER(wt.DWORD), wt.DWORD]
psapi.GetModuleBaseNameW.restype = wt.DWORD
psapi.GetModuleBaseNameW.argtypes = [wt.HANDLE, wt.HMODULE, wt.LPWSTR, wt.DWORD]
psapi.GetModuleInformation.restype = wt.BOOL
psapi.GetModuleInformation.argtypes = [wt.HANDLE, wt.HMODULE, ctypes.c_void_p, wt.DWORD]


class MODULEINFO(ctypes.Structure):
    _fields_ = [("lpBaseOfDll", ctypes.c_void_p), ("SizeOfImage", wt.DWORD), ("EntryPoint", ctypes.c_void_p)]


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", wt.LONG),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


_k32_snap = ctypes.WinDLL("kernel32", use_last_error=True)
_k32_snap.CreateToolhelp32Snapshot.restype = wt.HANDLE
_k32_snap.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
_k32_snap.Process32FirstW.restype = wt.BOOL
_k32_snap.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_k32_snap.Process32NextW.restype = wt.BOOL
_k32_snap.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_k32_snap.CloseHandle.argtypes = [wt.HANDLE]


def find_pids(name: str = "PocketRPG.exe") -> list[int]:
    """List PIDs by Toolhelp snapshot, entirely in-process.

    Deliberately does NOT spawn `tasklist`: the GUI is a windowed (no-console)
    PyInstaller app, and spawning a console child every refresh makes black
    console windows flash on the desktop.
    """
    TH32CS_SNAPPROCESS = 0x00000002
    h = _k32_snap.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if h == INVALID_HANDLE_VALUE or not h:
        # Fallback: console child explicitly hidden (CREATE_NO_WINDOW).
        try:
            out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                                 encoding="mbcs", errors="replace", timeout=10,
                                 creationflags=0x08000000).stdout
        except Exception:
            return []
        pids = []
        for line in out.splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) >= 2 and parts[0].lower() == name.lower():
                try:
                    pids.append(int(parts[1]))
                except ValueError:
                    pass
        return pids
    pids: list[int] = []
    try:
        pe = _PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = _k32_snap.Process32FirstW(h, ctypes.byref(pe))
        while ok:
            if pe.szExeFile.lower() == name.lower():
                pids.append(int(pe.th32ProcessID))
            ok = _k32_snap.Process32NextW(h, ctypes.byref(pe))
    finally:
        _k32_snap.CloseHandle(h)
    return pids


class ProcessMemory:
    def __init__(self, pid: int):
        self.pid = pid
        self.h = k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
        if not self.h:
            self.h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if self.h:
                k32.CloseHandle(self.h)
                raise PermissionError("被保护进程拒绝 VM_READ（OpenProcess error=5）。请以管理员身份运行本工具；游戏驱动会拦截非授权进程的内存读取。")
            raise PermissionError(f"OpenProcess 失败，错误码 {ctypes.get_last_error()}")

    def close(self):
        if self.h:
            k32.CloseHandle(self.h)
            self.h = None

    def read(self, addr: int, size: int) -> bytes:
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t(0)
        ok = k32.ReadProcessMemory(self.h, ctypes.c_void_p(addr), buf, size, ctypes.byref(got))
        if not ok or got.value != size:
            raise OSError(f"ReadProcessMemory(0x{addr:08X}, {size}) 失败 err={ctypes.get_last_error()} got={got.value}")
        return buf.raw

    def u32(self, addr: int) -> int:
        return struct.unpack("<I", self.read(addr, 4))[0]

    def modules(self) -> list[tuple[str, int, int]]:
        count = 1024
        arr = (wt.HMODULE * count)()
        needed = wt.DWORD(0)
        # PocketRPG.exe is a 32-bit (WOW64) process.  From a 64-bit caller the old
        # EnumProcessModules only returns the 64-bit WOW64 shell (PocketRPG.exe,
        # ntdll, wow64*.dll) and hides every 32-bit module.  EnumProcessModulesEx
        # with LIST_MODULES_ALL (0x03) is required to also see PocketClient.dll.
        ok = psapi.EnumProcessModulesEx(self.h, arr, ctypes.sizeof(arr), ctypes.byref(needed), LIST_MODULES_ALL)
        if not ok:
            # fallback for old systems without Ex (won't see WOW64 32-bit modules)
            if not psapi.EnumProcessModules(self.h, arr, ctypes.sizeof(arr), ctypes.byref(needed)):
                raise OSError(f"EnumProcessModulesEx 失败 err={ctypes.get_last_error()}")
        n = min(count, needed.value // ctypes.sizeof(wt.HMODULE))
        out = []
        for i in range(n):
            base = arr[i]
            name = ctypes.create_unicode_buffer(260)
            psapi.GetModuleBaseNameW(self.h, base, name, 260)
            mi = MODULEINFO()
            psapi.GetModuleInformation(self.h, base, ctypes.byref(mi), ctypes.sizeof(mi))
            out.append((name.value, int(mi.lpBaseOfDll or 0), int(mi.SizeOfImage)))
        return out


def parse_state(raw: bytes) -> list[dict]:
    balls = []
    for i in range(22):
        b = {
            "index": i,
            "x": struct.unpack_from("<f", raw, 0x004 + 4 * i)[0],
            "y": struct.unpack_from("<f", raw, 0x05c + 4 * i)[0],
            "c": struct.unpack_from("<f", raw, 0x0b4 + 4 * i)[0],
            "d": struct.unpack_from("<f", raw, 0x10c + 4 * i)[0],
            "w": struct.unpack_from("<f", raw, 0x164 + 4 * i)[0],
            "vx": struct.unpack_from("<f", raw, 0x1bc + 4 * i)[0],
            "vy": struct.unpack_from("<f", raw, 0x214 + 4 * i)[0],
            "rolling": raw[0x26c + i],
            "angle": struct.unpack_from("<f", raw, 0x284 + 4 * i)[0],
        }
        balls.append(b)
    return balls


def read_snapshot(pid: int | None = None, source: str = "q") -> dict:
    if pid is None:
        pids = find_pids()
        if not pids:
            raise RuntimeError("未找到 PocketRPG.exe 进程，请先进入桌Q球桌界面。")
        pid = pids[0]
    pm = ProcessMemory(pid)
    try:
        mods = pm.modules()
        mod = next((m for m in mods if m[0].lower() == "pocketclient.dll"), None)
        if mod is None:
            raise RuntimeError("进程里未加载 PocketClient.dll: " + ", ".join(m[0] for m in mods[:30]))
        name, base, size = mod
        holder = pm.u32(base + RVA_HOLDER)
        q = pm.u32(holder + 4) if holder else 0
        g = pm.u32(base + RVA_G)
        snap = {"pid": pid, "module": name, "module_base": hex(base), "holder": hex(holder), "q": hex(q), "g": hex(g)}
        if q:
            qraw = pm.read(q, Q_SIZE)
            snap["count"] = struct.unpack_from("<I", qraw, Q_COUNT)[0]
            snap["state_a"] = parse_state(qraw[Q_STATE_A:Q_STATE_A + 0x2dc])
            snap["state_b"] = parse_state(qraw[Q_STATE_B:Q_STATE_B + 0x2dc])
            snap["tick"] = struct.unpack_from("<I", qraw, Q_STATE_B)[0]   # state B dword 0 = current tick
        if g:
            graw = pm.read(g, G_SIZE)
            glist = []
            for i in range(22):
                off = G_ENTRY0 + G_STRIDE * i
                glist.append({"index": i,
                              "x": struct.unpack_from("<f", graw, off)[0],
                              "y": struct.unpack_from("<f", graw, off + 4)[0],
                              "active": bool(graw[G_ACTIVE0 + G_STRIDE * i]),
                              "raw": graw[off:off + 0x20].hex()})
            snap["g_balls"] = glist
            # Physics shot setup writes G+0x2D0 = -param1 / maxSpeed (set-shot cmd only)
            try:
                snap["g_shot_force"] = struct.unpack("<f", pm.read(g + 0x2D0, 4))[0]
            except Exception:
                pass
        # ---- live input / power state (static reverse-engineering 2026-12-24) ----
        inp: dict = {}
        try:
            inp["mouse_raw_x"] = struct.unpack("<i", pm.read(base + RVA_MOUSE_RAW_X, 4))[0]
            inp["mouse_raw_y"] = struct.unpack("<i", pm.read(base + RVA_MOUSE_RAW_Y, 4))[0]
        except Exception:
            pass
        try:
            po = pm.u32(base + RVA_POWER_OBJ)
            inp["power_obj"] = hex(po)
            if po:
                meter = pm.read(po,0x29)
                p4,frozen,span_mode = meter[4],meter[0x20],meter[0x28]
                value = struct.unpack_from("<f",meter,0xc)[0]
                force = 0.0
                if p4:
                    force = (value + 120.0) / 103.0
                    if abs(force) <= 0.01:
                        force = 0.02
                inp.update({"power_active": bool(p4), "power_value": value,
                            "power_frozen": bool(frozen), "span_short": bool(span_mode),
                            "force01": max(0.0, min(1.0, force)), "force_raw": force})
        except Exception as e:
            inp["power_error"] = str(e)
        try:
            ao = pm.u32(base + RVA_AIM_POINT_OBJ)
            if ao:
                radius,dx,dy = struct.unpack("<iii",pm.read(ao+0x1c,12))
                if radius==32 and dx*dx+dy*dy <= 30**2:
                    inp.update(aim_dx=dx,aim_dy=dy,tip=(dx/64,dy/32*(.8 if dy<0 else .7)))
        except Exception:
            pass
        # FUN_10009580 caches fractional mouse coordinates. FUN_10009490
        # consumes these same values on release (except during replay).
        try:
            ctrl = pm.u32(base+0xd5cec)
            if ctrl:
                block = pm.read(ctrl+0x70,0xb4)
                x,y = struct.unpack_from("<ff",block,4)
                mode,w,h = struct.unpack_from("<iii",block,0xa8)
                if not (block[0] and block[12]) and mode!=1 and 0<=x<800 and 0<=y<536:
                    inp["logical_aim"]=(x,y)
        except Exception:
            pass
        try:
            recorder=pm.u32(base+0xd7f4c)
            if recorder:
                rec=pm.read(recorder+0x20,0x30)
                if rec[9]:
                    force,_,nx,ny,angle,dx,dy,x,y=struct.unpack_from("<4fi2i2f",rec,12)
                    if 0<force<=1 and abs(nx)<=.5 and abs(ny)<=.8 and 0<=angle<=90 and abs(x)<3 and abs(y)<2:
                        inp["release_params"]=(force,x,y,nx,ny,angle)
        except Exception:
            pass
        try:
            obj=pm.u32(base+0xda2a8)
            if obj:
                angle=struct.unpack("<i",pm.read(obj+4,4))[0]
                if 0<=angle<=90:
                    inp["elevation"]=angle
        except Exception:
            pass
        snap["input"] = inp
        src = snap.get("state_b") if source == "q" else snap.get("g_balls")
        if not src:
            raise RuntimeError("没有可用的球位数据（Q/G 指针为空）")
        active = snap.get("g_balls")
        balls = []
        for i, b in enumerate(src):
            if active is not None and i < len(active) and not active[i]["active"]:
                continue
            balls.append({"index": i, "x": round(b["x"], 6), "y": round(b["y"], 6),
                          "label": "白球" if i == 0 else ("球%d" % i)})
        snap["balls"] = balls
        return snap
    finally:
        pm.close()


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="直接读取桌Q(PocketRPG.exe)物理状态")
    ap.add_argument("--pid", type=int, default=None)
    ap.add_argument("--source", choices=["q", "g"], default="q", help="q=物理状态 stateB；g=渲染球数组 G")
    ap.add_argument("--out", default=None, help="写出快照 JSON 路径")
    ap.add_argument("--print", action="store_true", help="打印摘要")
    args = ap.parse_args(argv)
    try:
        snap = read_snapshot(args.pid, args.source)
    except PermissionError as e:
        print(f"[权限] {e}", file=sys.stderr)
        return 2
    except Exception as e:
        print(f"[错误] {e}", file=sys.stderr)
        return 1
    text = json.dumps(snap, ensure_ascii=False, indent=1)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"[+] snapshot -> {args.out}")
    if args.print or not args.out:
        print(f"pid={snap['pid']} module_base={snap['module_base']} q={snap['q']} g={snap['g']} count={snap.get('count')}")
        for b in snap.get("balls", []):
            print(f"  #{b['index']:>2} {b['label']:<3} x={b['x']:+.5f} y={b['y']:+.5f}")
        if "state_b" in snap:
            print("  state_b velocities/spin:")
            for b in snap["state_b"]:
                if abs(b["vx"]) > 1e-6 or abs(b["vy"]) > 1e-6 or abs(b["w"]) > 1e-6:
                    print(f"    #{b['index']} vx={b['vx']:+.5f} vy={b['vy']:+.5f} c={b['c']:+.4f} d={b['d']:+.4f} w={b['w']:+.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
