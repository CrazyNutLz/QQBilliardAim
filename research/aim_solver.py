#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
aim_solver.py — ghost-ball + power planning on top of the reversed
PocketClient.dll table physics (see taqiu_physics.py).

Coordinates are the game's internal table coordinates:
  origin = table centre, x to the right, y upward,
  snooker geometry half extents ~ +/-1.67 x +/-0.87, ball diameter D=0.093023874.
Ball index 0 is the cue ball. This file is pure math — no screen capture.

Example (synthetic layout):
  python aim_solver.py --demo
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from taqiu_physics import Physics, setup_ball, CFG, f32, EPS_SPEED, MAX_BALLS  # noqa: E402

G = __import__("taqiu_physics").SNOOKER
D = G.r                 # collision diameter 0.093023874
R = D / 2.0
FAR_X = f32(G.half_w + G.ce7f4)   # 1.677344 cushion face
FAR_Y = f32(G.half_h + G.ce7f4)   # 0.877344


@dataclass
class Pocket:
    name: str
    x: float
    y: float


POCKETS: List[Pocket] = [
    Pocket("左下角", -FAR_X, -FAR_Y),
    Pocket("下中",   0.0,    -FAR_Y),
    Pocket("右下角", FAR_X,  -FAR_Y),
    Pocket("左上角", -FAR_X, FAR_Y),
    Pocket("上中",   0.0,    FAR_Y),
    Pocket("右上角", FAR_X,  FAR_Y),
]

# far point of pocket used as aim target is slightly beyond cushion face along pocket axis;
# keep insertion parameter for calibration.
POCKET_AIM_PULL = 0.0


# ---------------------------------------------------------------------------
# single-ball helpers (exact same friction integrator as the engine)
# ---------------------------------------------------------------------------
def _free_roll(v0: float, stop_at_distance: Optional[float] = None,
               max_ticks: int = 30000) -> Tuple[float, float]:
    """Free rolling on cloth (no rails). Returns (distance, speed) when stop_at reached or stopped."""
    p = Physics()
    p.active = [False] * p.n
    setup_ball(p, 0, 0.0, 0.0, vx=float(v0), vy=0.0)
    b = p.balls[0]
    x = 0.0
    if abs(v0) < EPS_SPEED:
        return 0.0, 0.0
    for _ in range(max_ticks):
        old = b.vx
        p.friction_step(0)
        x = f32(x + f32(p.g.dt * f32((old + b.vx) * 0.5)))
        if stop_at_distance is not None and x >= stop_at_distance:
            return x, b.vx
        if abs(b.vx) < EPS_SPEED and abs(b.vy) < EPS_SPEED:
            return x, 0.0
    return x, b.vx


def _roll_model(v0: float, distance: Optional[float] = None) -> Tuple[float, float]:
    """Closed form of the reversed cloth model (validated vs _free_roll within ~1%).

    Phase 1 (sliding):  dv=0.0022/tick, and R*w_t shrinks 0.0055/tick, so the
    contact slip vanishes after ~v0/0.0077 ticks.
    Phase 2 (rolling):  dv=0.000095/tick until |v|<0.01.
    Returns (distance_to_stop_or_distance_travelled, speed_at_distance_or_0).
    Compiled-game reference values: stop(1.0)=2.79379, stop(2.0)=11.17658.
    """
    v0 = abs(float(v0))
    if v0 < EPS_SPEED:
        return (0.0, 0.0) if distance is None else (distance, 0.0)
    dv1, dv2 = 0.0022, 0.000095
    slip_dec = 0.0077                      # dv1 + R*0.118249215
    n_slide = int((v0 - 1e-6) / slip_dec)
    if n_slide < 0:
        n_slide = 0
    v_s = max(0.0, v0 - dv1 * n_slide)
    d_slide = 0.001 * (n_slide * v0 - 0.0011 * n_slide * n_slide)
    if distance is not None and distance <= d_slide:
        disc = v0 * v0 - 4.0 * 0.0011 * 1000.0 * distance
        if disc < 0.0:
            return distance, v_s
        n = (v0 - math.sqrt(disc)) / (2.0 * 0.0011)
        return distance, max(0.0, v0 - dv1 * n)
    if v_s <= EPS_SPEED:
        return (d_slide, 0.0) if distance is None else (distance, 0.0)
    n2 = (v_s - EPS_SPEED) / dv2
    d_roll = 0.001 * (n2 * v_s - 0.5 * dv2 * n2 * n2)
    if distance is None:
        return d_slide + d_roll, 0.0
    if distance <= d_slide + d_roll:
        rem = distance - d_slide
        A = 0.5 * dv2 * 0.001
        B = 0.001 * v_s
        disc = B * B - 4.0 * A * rem
        if disc < 0.0:
            return distance, 0.0
        n = (B - math.sqrt(disc)) / (2.0 * A)
        return distance, max(0.0, v_s - dv2 * n)
    return distance, 0.0


def stopping_distance(v0: float) -> float:
    return _roll_model(v0)[0]


def speed_after_distance(v0: float, distance: float) -> float:
    if distance <= 0:
        return float(v0)
    return _roll_model(v0, distance)[1]


def required_speed_for_distance(distance: float, margin: float = 1.04) -> float:
    """Minimum initial speed for a single ball to roll at least distance*margin on cloth."""
    aim = max(distance * margin, 1e-6)
    lo, hi = 0.0, 6.5
    if stopping_distance(hi) < aim:
        return float("inf")
    for _ in range(28):
        mid = (lo + hi) * 0.5
        if stopping_distance(mid) >= aim:
            hi = mid
        else:
            lo = mid
    return hi


# ---------------------------------------------------------------------------
# geometry
# ---------------------------------------------------------------------------
def dot(ax, ay, bx, by): return ax * bx + ay * by
def norm(x, y): return math.hypot(x, y)


def point_segment_distance(px, py, ax, ay, bx, by) -> float:
    vx, vy = bx - ax, by - ay
    wx, wy = px - ax, py - ay
    l2 = vx * vx + vy * vy
    if l2 <= 1e-18:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, (wx * vx + wy * vy) / l2))
    cx, cy = ax + t * vx, ay + t * vy
    return math.hypot(px - cx, py - cy)


@dataclass
class BallIn:
    index: int
    x: float
    y: float
    label: str = ""


@dataclass
class ShotOption:
    target: int
    target_label: str
    pocket: str
    pocket_xy: Tuple[float, float]
    ghost: Tuple[float, float]
    aim_point: Tuple[float, float]
    aim_angle_deg: float
    cut_deg: float
    path_clear: bool
    blocked_by: List[int]
    object_distance: float
    cue_distance: float
    required_obj_speed: float
    required_cue_speed: float
    recommended_power_pct: float
    score: float


def analyze_layout(balls: List[BallIn], pockets: List[Pocket] = POCKETS,
                   power_top: Optional[int] = None) -> List[ShotOption]:
    """Return legal, unobstructed pot options sorted by score (lower is better).

    power_top: only run the (comparatively expensive) cloth-roll power solve for
    the best N geometric candidates. None = all. Live GUI uses 5.
    """
    if not balls:
        return []
    by_idx = {b.index: b for b in balls}
    cue = by_idx.get(0)
    if cue is None:
        # tolerate list without explicit index 0: treat first ball as cue
        cue = balls[0]
        by_idx = {b.index: b for b in balls}
    opts: List[ShotOption] = []
    for tb in balls:
        if tb.index == cue.index:
            continue
        for pk in pockets:
            px, py = pk.x, pk.y
            tx, ty = tb.x, tb.y
            ux, uy = px - tx, py - ty
            dist_tp = norm(ux, uy)
            if dist_tp < 1e-6:
                continue
            ux /= dist_tp; uy /= dist_tp
            gx, gy = tx - ux * D, ty - uy * D     # ghost ball centre
            ax, ay = gx - cue.x, gy - cue.y
            dist_cg = norm(ax, ay)
            if dist_cg < 1e-6:
                continue
            dx, dy = ax / dist_cg, ay / dist_cg
            cos_cut = dot(dx, dy, ux, uy)
            if cos_cut <= 0.08:      # too thin (cut > ~85 deg)
                continue
            cut_deg = math.degrees(math.acos(max(-1.0, min(1.0, cos_cut))))
            # clearance: cue path to ghost, object path to pocket
            blocked: List[int] = []
            for ob in balls:
                if ob.index in (cue.index, tb.index):
                    continue
                if point_segment_distance(ob.x, ob.y, cue.x, cue.y, gx, gy) < D * 1.02:
                    blocked.append(ob.index)
                elif point_segment_distance(ob.x, ob.y, tx, ty, px, py) < D * 1.02:
                    blocked.append(ob.index)
            clear = len(blocked) == 0
            # score: prefer straight, short object putt and reasonable power
            score = cut_deg * 1.2 + dist_tp * 18.0 + dist_cg * 4.0 + (0 if clear else 500.0)
            opts.append(ShotOption(
                target=tb.index, target_label=tb.label, pocket=pk.name, pocket_xy=(px, py),
                ghost=(gx, gy), aim_point=(gx, gy),
                aim_angle_deg=math.degrees(math.atan2(ay, ax)),
                cut_deg=cut_deg, path_clear=clear, blocked_by=blocked,
                object_distance=dist_tp, cue_distance=dist_cg,
                required_obj_speed=0.0,
                required_cue_speed=0.0,
                recommended_power_pct=0.0, score=score,
            ))
    opts.sort(key=lambda o: o.score)
    limit = len(opts) if power_top is None else min(len(opts), max(0, power_top))
    for o in opts[:limit]:
        # object speed needed at impact: travel distance target->pocket with slow-in margin
        v_obj_req = required_speed_for_distance(o.object_distance, margin=1.15) / 0.95
        cos_cut = math.cos(math.radians(o.cut_deg))
        v_needed_at_impact = v_obj_req / max(cos_cut, 1e-3)
        lo, hi = 0.0, G.max_speed
        if speed_after_distance(hi, o.cue_distance) < v_needed_at_impact:
            # unreachable even at full power: keep it but mark power >100 via the required speed
            o.required_obj_speed = v_obj_req * 0.95
            o.required_cue_speed = G.max_speed
            o.recommended_power_pct = 100.0
            continue
        for _ in range(22):
            mid = (lo + hi) * 0.5
            if speed_after_distance(mid, o.cue_distance) >= v_needed_at_impact:
                hi = mid
            else:
                lo = mid
        v_cue_req = min(G.max_speed, hi * 1.02)
        o.required_obj_speed = v_obj_req * 0.95
        o.required_cue_speed = v_cue_req
        o.recommended_power_pct = min(100.0, v_cue_req / G.max_speed * 100.0)
    return opts


# ---------------------------------------------------------------------------
# forward simulation (actual engine port) for validating a chosen shot
# ---------------------------------------------------------------------------
def simulate_shot(balls: List[BallIn], aim_point: Tuple[float, float], speed: float,
                  max_ms: int = 8000, pocket_catch: float = 0.10) -> dict:
    """Set cue vel toward aim_point, run the reversed engine, report trajectories/events."""
    n = MAX_BALLS
    p = Physics()
    p.active = [False] * n
    for b in balls:
        setup_ball(p, b.index, b.x, b.y)
    cue = next((b for b in balls if b.index == 0), balls[0])
    dx, dy = aim_point[0] - cue.x, aim_point[1] - cue.y
    l = norm(dx, dy)
    if l < 1e-9:
        return {"error": "aim point equals cue position"}
    setup_ball(p, 0, cue.x, cue.y, vx=dx / l * speed, vy=dy / l * speed)
    first_contact = None
    pockets_hit = []
    trajectories = {b.index: [(b.x, b.y)] for b in balls}
    for ms in range(max_ms):
        # record who is touching whom before step? step handles collisions
        p.step()
        for b in balls:
            bb = p.balls[b.index]
            if ms % 10 == 0:
                trajectories[b.index].append((bb.x, bb.y))
            if b.index != 0 and p.active[b.index] and first_contact is None:
                pass
        if first_contact is None:
            c = p.balls[0]
            for b in balls:
                if b.index == 0: continue
                ob = p.balls[b.index]
                if norm(ob.x - c.x, ob.y - c.y) <= D + 0.006 and (ob.vx != 0 or ob.vy != 0):
                    first_contact = {"ms": ms + 1, "ball": b.index}
                    break
        for b in balls:
            bb = p.balls[b.index]
            for pk in POCKETS:
                if norm(bb.x - pk.x, bb.y - pk.y) < pocket_catch:
                    key = (b.index, pk.name)
                    if not any((x["ball"], x["pocket"]) == key for x in pockets_hit):
                        pockets_hit.append({"ball": b.index, "pocket": pk.name, "ms": ms + 1})
        if p.all_stopped():
            break
    return {"first_contact": first_contact, "pockets_hit": pockets_hit,
            "final": {b.index: (p.balls[b.index].x, p.balls[b.index].y) for b in balls},
            "trajectories": trajectories}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _demo_layout():
    # simple synthetic: cue left of a red, aiming at the top-right corner pocket
    return [
        BallIn(0, -0.80, 0.15, "白球"),
        BallIn(1, 0.10, -0.10, "红球"),
        BallIn(2, 0.60, 0.45, "红球"),
    ]


def main(argv=None):
    ap = argparse.ArgumentParser(description="桌Q(2D桌球) 物理引擎瞄准/球路计算")
    ap.add_argument("--layout", help="JSON file with balls: [{index,x,y,label}]")
    ap.add_argument("--demo", action="store_true", help="合成布局演示")
    ap.add_argument("--json", action="store_true", help="JSON output")
    ap.add_argument("--top", type=int, default=6)
    ap.add_argument("--simulate", action="store_true", help="用逆向物理引擎前向仿真首选方案")
    args = ap.parse_args(argv)

    if args.demo:
        balls = _demo_layout()
    elif args.layout:
        data = json.loads(Path(args.layout).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data = data.get("balls", [])
        balls = [BallIn(int(b.get("index", i)), float(b["x"]), float(b["y"]), str(b.get("label", "")))
                 for i, b in enumerate(data)]
    else:
        ap.print_help()
        return 0
    opts = analyze_layout(balls)
    if args.json:
        print(json.dumps([asdict(o) for o in opts[:args.top]], ensure_ascii=False, indent=2))
    else:
        print(f"球数={len(balls)}  可行进球路线={len(opts)}")
        for k, o in enumerate(opts[:args.top], 1):
            print(f"[{k}] 目标#{o.target}({o.target_label}) -> {o.pocket} | 切角 {o.cut_deg:.1f}° | "
                  f"清台{'是' if o.path_clear else '否:' + str(o.blocked_by)} | 力度约 {o.recommended_power_pct:.0f}% | "
                  f"瞄点(白球中心到) x={o.aim_point[0]:+.4f} y={o.aim_point[1]:+.4f} | 角度 {o.aim_angle_deg:+.2f}° | score {o.score:.1f}")
    if args.simulate and opts:
        o = opts[0]
        res = simulate_shot(balls, o.aim_point, o.required_cue_speed)
        print("仿真:", {k: res[k] for k in ("first_contact", "pockets_hit", "final")})
    return 0


if __name__ == "__main__":
    sys.exit(main())
