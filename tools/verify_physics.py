#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One-command verification: real PocketClient.dll (native oracle) vs Python port."""
from __future__ import annotations

import math
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "research"))
from taqiu_physics import Physics, setup_ball  # noqa: E402

FIXTURES = ROOT / "docs" / "fixtures"
ORACLE = ROOT / "work" / "native" / "PhysicsOracle.exe"
BALL_RE = re.compile(r"BALL (\d+) (.*)")
STATE_RE = re.compile(r"STATE tick=(\d+) ")

CASES = [
    {
        "name": "单球 摩擦/滚动/直库反弹",
        "file": "case_single.txt",
        "active": [0],
        "ticks": [1, 10, 100, 450, 500, 1000, 1112, 1200, 2000],
        "tol": 2e-4,
    },
    {
        "name": "白球正撞目标球（含跟进旋转）",
        "file": "case_bb.txt",
        "active": [0, 1],
        "ticks": [119, 130, 150, 250, 499],
        "tol": 2e-4,
    },
    {
        "name": "斜撞库边（多次反弹 + 旋转耦合）",
        "file": "case_oblique.txt",
        "active": [0],
        "ticks": [500, 1000, 2000, 2500, 3000],
        "tol": 5e-4,
    },
]


def load_init(path: Path):
    balls = []
    for raw in path.read_text(encoding="ascii").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        t = line.split()
        idx = int(t[0])
        vals = [float(x) for x in t[1:]]
        while len(vals) < 7:
            vals.append(0.0)
        balls.append((idx, vals[0], vals[1], vals[2], vals[3], vals[4], vals[5], vals[6]))
    return balls


def run_native(case):
    cmd = [str(ORACLE), str(FIXTURES / case["file"])] + [str(t) for t in case["ticks"]]
    cp = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    if cp.returncode != 0:
        raise RuntimeError(f"oracle exit {cp.returncode}: {cp.stderr[:300]}")
    out, cur = {}, None
    for line in cp.stdout.splitlines():
        m = STATE_RE.match(line)
        if m:
            cur = int(m.group(1))
            out.setdefault(cur, {})
            continue
        m = BALL_RE.match(line)
        if m and cur is not None:
            idx = int(m.group(1))
            d = {}
            for k, v in re.findall(r"(\w+)=([^\s]+)", m.group(2)):
                d[k] = int(v) if k == "roll" else float(v)
            out[cur][idx] = d
    return out


def run_python(case):
    p = Physics()
    p.active = [False] * p.n
    for idx, x, y, vx, vy, c, d, w in load_init(FIXTURES / case["file"]):
        setup_ball(p, idx, x, y, vx=vx, vy=vy, c=c, d=d, w=w)
        p.active[idx] = True
    res, wanted = {}, set(case["ticks"])
    for t in range(1, max(wanted) + 1):
        p.step()
        if t in wanted:
            res[t] = {}
            for i in case["active"]:
                b = p.balls[i]
                res[t][i] = {"x": b.x, "y": b.y, "c": b.c, "d": b.d, "w": b.w,
                             "vx": b.vx, "vy": b.vy, "roll": int(b.rolling), "ang": b.angle}
    return res


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if not ORACLE.exists():
        print(f"找不到 {ORACLE}")
        return 2
    all_ok = True
    for case in CASES:
        native = run_native(case)
        py = run_python(case)
        tol = case["tol"]
        max_rel = 0.0
        worst = None
        ok = True
        checks = 0
        for t in case["ticks"]:
            if t not in native:
                ok = False
                worst = f"native 缺少 tick {t}"
                break
            for i in case["active"]:
                n, p = native[t][i], py[t][i]
                for key in ("x", "y", "c", "d", "w", "vx", "vy", "ang"):
                    checks += 1
                    diff = abs(n[key] - p[key])
                    rel = diff / max(1.0, abs(n[key]))
                    if rel > max_rel:
                        max_rel, worst = rel, f"t={t} ball{i}.{key} native={n[key]:.9g} python={p[key]:.9g}"
                    if rel > tol:
                        ok = False
                checks += 1
                if int(n["roll"]) != int(p["roll"]):
                    ok = False
                    worst = f"t={t} ball{i}.roll native={n['roll']} python={p['roll']}"
            # end balls
        status = "PASS" if ok else "FAIL"
        all_ok &= ok
        print(f"[{status}] {case['name']}  比较 {checks} 个字段  最大相对误差={max_rel:.3e}")
        if worst:
            print(f"         误差最大/异常: {worst}")
    print("=" * 64)
    print("全部通过：指定场景的采样点误差在容限内" if all_ok else "存在不一致，见上方 FAIL")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
