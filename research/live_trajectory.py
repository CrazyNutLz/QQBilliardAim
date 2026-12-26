#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
live_trajectory.py — 即时击球轨迹预测（独立、可测试，不依赖 UI）

在已验证的 taqiu_physics.Physics 之上做前向逐步仿真：给定当前球位、白球方向和力度
（速度大小）以及可选初始旋转 (c, d, w)，预测白球及被撞球的运动轨迹、首次碰球、
球-球/库边/进袋事件、最终位置与持续时间，供透明覆盖层画折线。

用法::

    from live_trajectory import predict_shot
    res = predict_shot(balls, (1.0, 0.0), 1.5)          # 方向 + 速度大小
    res = predict_shot(balls, (2.0, 0.0))               # speed=None: 直接给速度向量
    res = predict_shot(balls, (0.8, 0.6), 3.0, spin=(0, 0, 0), max_ms=6000)

约定
----
* 坐标与 taqiu_physics 一致：x 向右、y 向上，原点在台面中心，球心坐标为引擎归一化值。
* 1 tick = dt = 1 ms；结果里的 time_ms / tick 均以 ms 计（首个 tick 后为 1）。
* 白球索引固定为 0；其余输入球初始速度/旋转均为 0。
* 物理推进完全由 taqiu_physics.Physics.step 完成（本模块只用子类做碰撞观测），
  不改写任何物理公式，也不修改 taqiu_physics.py。
* 加速：每 tick 只把仍在运动的球（awake）和它们可能碰到的静止球设为 active，
  其余静止球暂时 active=False。静止球在引擎里 friction/integrate/cushion 都是空操作，
  因此与“输入球全部 active”的结果逐位一致；optimize_sleeping=False 可关闭该优化用于对拍。
* 进袋：复用 aim_solver.POCKETS 的六个袋口坐标与 simulate_shot 的捕获圆规则
  （球心到袋口中心距离 < pocket_catch，默认 0.10）。实时模式使用袋口触发线，
  所以默认进袋后把该球冻结在捕获位置并 active=False（remove_pocketed=True）。
* 路径采样：默认每 sample_every_ms=10 ms 追加一点；碰到球/库边/进袋时强制追加
  “事件前一点”和“事件后一点”，保证反弹拐角不被弦截断。
* ball_paths 包含白球（键 0，与 cue_path 是同一个列表对象）以及所有被撞动的球。

自测::

    $env:PYTHONIOENCODING='utf-8'; python research\\live_trajectory.py
"""
from __future__ import annotations

import math
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from taqiu_physics import MAX_BALLS, SNOOKER, Physics, setup_ball  # noqa: E402
from aim_solver import POCKETS  # noqa: E402

__all__ = ["TrajResult", "predict_shot", "benchmark"]


# ---------------------------------------------------------------------------
# 结果数据结构
# ---------------------------------------------------------------------------
@dataclass
class TrajResult:
    """一次击球预测的结果。所有位置均为引擎归一化坐标 (x, y)。"""
    cue_path: list[tuple[float, float]]                       # 白球球心轨迹采样点
    ball_paths: dict[int, list[tuple[float, float]]]          # 被撞动/参与运动的球轨迹（含白球0）
    first_contact: Optional[dict]                             # 白球首次碰球（无则 None）
    events: list[dict]                                        # 按时间排序：ball / rail / pocket / stop
    pocketed: list[dict]                                      # 被捕获进袋的球
    final_positions: dict[int, tuple[float, float]]           # 所有输入球的最终球心位置
    duration_ms: int                                          # 仿真时长（ms；1 tick = 1 ms）


# ---------------------------------------------------------------------------
# 观测型 Physics 子类：不改任何积分/碰撞代码，只在 collide_* 成功时记一笔
# ---------------------------------------------------------------------------
class _TrackedPhysics(Physics):
    """Physics 的旁路观测子类。step() 仍是 taqiu_physics.Physics.step 原样继承。"""

    def __init__(self, geom=SNOOKER, n: int = MAX_BALLS):
        super().__init__(geom, n)
        self.ball_hits: list[tuple[int, int, float, float, float, float, float]] = []
        self.rail_hits: list[int] = []
        self.pocket_lines = self.remove_on_hit = False
        self.sunk = []

    def pocket_hit(self, i):
        if self.pocket_lines:
            self.sunk.append(i)
            if self.rail_hits and self.rail_hits[-1] == i:
                self.rail_hits.pop()
            if self.remove_on_hit:
                super().pocket_hit(i)

    def collide_balls(self, a: int, bb: int):
        hit, rel = super().collide_balls(a, bb)
        if hit:
            A = self.balls[a]
            B = self.balls[bb]
            # 记录“碰撞解算刚完成、本 tick 后续积分之前”的两球心位置：
            # 最接近真实接触瞬间，不受同 tick 后续积分/二次碰撞影响。
            self.ball_hits.append((a, bb, rel, float(A.x), float(A.y), float(B.x), float(B.y)))
        return hit, rel

    def collide_segment(self, i: int, x1: float, y1: float, x2: float, y2: float,
                        out_max: Optional[list] = None) -> bool:
        hit = super().collide_segment(i, x1, y1, x2, y2, out_max)
        if hit:
            self.rail_hits.append(i)
        return hit


# ---------------------------------------------------------------------------
# 输入解析
# ---------------------------------------------------------------------------
def _parse_balls(balls: Iterable[Any]) -> dict[int, tuple[float, float]]:
    """把 list[dict] / list[BallIn] 统一成 {index: (x, y)}；active=False 的条目忽略。"""
    if balls is None:
        raise ValueError("balls 不能为 None，必须包含 index=0 的白球")
    try:
        items = list(balls)
    except TypeError as exc:
        raise TypeError("balls 必须是球列表（dict 或 BallIn）") from exc

    out: dict[int, tuple[float, float]] = {}
    for pos, item in enumerate(items):
        if isinstance(item, Mapping):
            if not item.get("active", True):
                continue
            idx = item.get("index", pos)
            if "x" not in item or "y" not in item:
                raise ValueError(f"第 {pos} 个球缺少 x/y 字段")
            x, y = item["x"], item["y"]
        else:
            if not getattr(item, "active", True):
                continue
            idx = getattr(item, "index", pos)
            try:
                x = getattr(item, "x")
                y = getattr(item, "y")
            except AttributeError as exc:
                raise TypeError(f"第 {pos} 个球既不是 dict 也缺少 index/x/y 属性") from exc

        try:
            idx_i = int(idx)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"第 {pos} 个球序号无效: {idx!r}") from exc
        if idx_i < 0 or idx_i >= MAX_BALLS:
            raise ValueError(f"球序号 {idx_i} 超出范围 0..{MAX_BALLS - 1}")
        if idx_i in out:
            raise ValueError(f"球序号 {idx_i} 重复")
        try:
            xf, yf = float(x), float(y)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"球 {idx_i} 坐标无效: ({x!r}, {y!r})") from exc
        if not (math.isfinite(xf) and math.isfinite(yf)):
            raise ValueError(f"球 {idx_i} 坐标非有限值: ({x!r}, {y!r})")
        out[idx_i] = (xf, yf)

    if 0 not in out:
        raise ValueError("缺少白球（index=0）；请检查输入或 active=False 过滤")
    return out


def _parse_vec2(vec: Any, name: str) -> tuple[float, float]:
    try:
        vx, vy = vec
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是长度为 2 的序列 (x, y)") from exc
    xf, yf = float(vx), float(vy)
    if not (math.isfinite(xf) and math.isfinite(yf)):
        raise ValueError(f"{name} 含非有限值: {vec!r}")
    return xf, yf


def _parse_spin(spin: Any) -> tuple[float, float, float]:
    if spin is None:
        return 0.0, 0.0, 0.0
    try:
        c, d, w = spin
    except (TypeError, ValueError) as exc:
        raise ValueError("spin 必须是 (c, d, w) 三元组") from exc
    vals = (float(c), float(d), float(w))
    if not all(math.isfinite(v) for v in vals):
        raise ValueError(f"spin 含非有限值: {spin!r}")
    return vals


def _append_xy(path: list[tuple[float, float]], x: float, y: float,
               eps: float = 1e-12) -> bool:
    """追加采样点并去掉与上一点的重复；返回是否真的追加。"""
    x = float(x)
    y = float(y)
    if path:
        lx, ly = path[-1]
        if -eps <= x - lx <= eps and -eps <= y - ly <= eps:
            return False
    path.append((x, y))
    return True


_SCAN_INTERVAL = 4          # 静止球邻近扫描周期（tick）；期间保留已激活的邻近球
_GROWTH_PER_TICK = 0.006    # 摩擦/旋转在 1 tick 内可能给球速带来的最大增量上界（保守）


# ---------------------------------------------------------------------------
# 核心预测
# ---------------------------------------------------------------------------
def predict_shot(balls: Iterable[Any], cue_dir_or_velocity: Any,
                 speed: Optional[float] = None, spin: Any = (0.0, 0.0, 0.0),
                 max_ms: int = 10000, clamp: bool = True,
                 sample_every_ms: int = 10, pocket_catch: Optional[float] = 0.10,
                 remove_pocketed: bool = True, geom=None,
                 optimize_sleeping: bool = True, cancelled=None, accelerate=False, pocket_mouth=False, timeline=None) -> TrajResult:
    """预测一杆：白球以给定方向/速度和初始旋转运动，返回轨迹与事件。

    Args:
        balls: 球列表，元素为 dict（index/x/y[/active]）或带 index/x/y 属性的对象
            （如 aim_solver.BallIn）；active=False 的条目忽略；必须含 index=0 白球。
        cue_dir_or_velocity: 长度为 2 的 (x, y)。
            - speed 不为 None：当作方向向量，归一化后乘以 |speed|；
            - speed 为 None：当作白球初始速度向量（|v| 即速度大小）。
        speed: 白球速度大小（绝对值）；None 时取 cue_dir_or_velocity 的模长。
        spin: 白球初始旋转 (c, d, w)，即引擎的切向旋转速度分量 c、d 与自旋角速度 w；
            默认 (0, 0, 0)。
        max_ms: 最长仿真时长（ms，默认 10000）；所有活动球停止或进袋后提前结束。
        clamp: True（默认）时把白球初速限制在 geom.max_speed（5.6）以内。
        sample_every_ms: 周期采样间隔（ms，默认 10）；<=0 关闭周期采样（仍保留
            事件前后点与首尾点）。
        pocket_catch: 袋口捕获半径（默认 0.10，与 aim_solver.simulate_shot 一致）；
            None 或 <=0 关闭进袋检测。
        remove_pocketed: True（默认）时球被捕获进袋后冻结在捕获点并 active=False；
            False 时只在首次捕获时记录、不中断该球在原始物理里的继续运动
            （与 simulate_shot 相同）。
        geom: 台面几何（taqiu_physics.TableGeom），默认 SNOOKER。
        accelerate: 在默认球台下可使用本地无碰撞积分，事件仍由 Physics.step 处理。
        pocket_mouth: 复用客户端袋口线段触发条件，替代捕获圆。
        timeline: 可选输出字典，各球按毫秒记录 (tick,x,y)。
        optimize_sleeping: True（默认）只激活运动球及可能被碰到的静止球，结果与
            全部输入球常驻 active 逐位一致；False 用于对拍/调试。

    Returns:
        TrajResult。events 中每条事件含 time_ms、type、ball/balls、position：
          - "ball": 球-球碰撞；ball=a, other=b, balls=[a,b], position=两球心中点,
                    a_point/b_point=碰撞解算瞬间两球心, rel_speed=引擎返回的相对速度；
                    同一 tick 同一对球只记一次。
          - "rail": 库边/袋口胶边碰撞；ball=i, balls=[i], position=该 tick 结束时的球心。
          - "pocket": 进袋；ball=i, balls=[i], pocket=袋口名, position=捕获时球心。
          - "stop": 仿真结束（reason="all_stopped"/"max_ms"/"zero_speed"）, position=None。
        first_contact 非空时含：tick、time_ms、ball、cue_point（碰撞瞬间白球心）、
        target_point（碰撞瞬间目标球心）、contact_point/position（两球心中点）、rel_speed。
    """
    geom = SNOOKER if geom is None else geom
    init = _parse_balls(balls)
    all_idx = sorted(init.keys())
    dx, dy = _parse_vec2(cue_dir_or_velocity, "cue_dir_or_velocity")
    sc, sd, sw = _parse_spin(spin)

    # ---- 白球初始速度 ----
    if speed is None:
        vx, vy = dx, dy
    else:
        sp = float(speed)
        if not math.isfinite(sp):
            raise ValueError(f"speed 必须为有限数值，收到 {speed!r}")
        mag = math.hypot(dx, dy)
        if mag == 0.0 or sp == 0.0:
            vx = vy = 0.0
        else:
            sp = abs(sp)
            vx = dx / mag * sp
            vy = dy / mag * sp
    vmag = math.hypot(vx, vy)
    max_speed = float(geom.max_speed)
    if clamp and vmag > max_speed > 0.0:
        scale = max_speed / vmag
        vx *= scale
        vy *= scale

    max_ms_i = int(max_ms)
    if max_ms_i < 0:
        raise ValueError("max_ms 必须 >= 0")
    sample_ms = int(sample_every_ms)
    if pocket_catch is None:
        pc = 0.0
    else:
        pc = float(pocket_catch)
        if not math.isfinite(pc) or pc < 0.0:
            raise ValueError("pocket_catch 必须为 >=0 的有限数或 None")
    pockets = tuple(POCKETS)
    pc2 = pc * pc
    min_abs_py = min(abs(float(pk.y)) for pk in pockets) if pockets else 0.0

    n = MAX_BALLS
    p = _TrackedPhysics(geom, n)
    p.pocket_lines = pocket_mouth and pc > 0
    p.remove_on_hit = remove_pocketed
    if timeline is not None:
        timeline.clear()
        timeline.update({i: [(0,x,y)] for i,(x,y) in init.items()})
    p.active = [False] * n
    for i in all_idx:
        x0, y0 = init[i]
        setup_ball(p, i, x0, y0)
    setup_ball(p, 0, init[0][0], init[0][1], vx=vx, vy=vy, w=sw, c=sc, d=sd)

    start_x = float(p.balls[0].x)
    start_y = float(p.balls[0].y)
    b0 = p.balls[0]
    if b0.vx == 0.0 and b0.vy == 0.0 and b0.c == 0.0 and b0.d == 0.0 and b0.w == 0.0:
        # 无方向且无旋转：原地静止，不必推进物理
        cue_path = [(start_x, start_y)]
        return TrajResult(
            cue_path=cue_path,
            ball_paths={0: cue_path},
            first_contact=None,
            events=[{"time_ms": 0, "type": "stop", "ball": None, "balls": [],
                     "position": None, "reason": "zero_speed"}],
            pocketed=[],
            final_positions={i: (float(p.balls[i].x), float(p.balls[i].y)) for i in all_idx},
            duration_ms=0,
        )

    tracked: dict[int, list[tuple[float, float]]] = {0: [(start_x, start_y)]}
    last_sample: dict[int, int] = {0: 0}
    awake: set[int] = set()
    for i in all_idx:
        bi = p.balls[i]
        if bi.vx != 0.0 or bi.vy != 0.0 or bi.c != 0.0 or bi.d != 0.0 or bi.w != 0.0:
            awake.add(i)

    removed: set[int] = set()
    captured_once: set[int] = set()
    events: list[dict] = []
    pocketed: list[dict] = []
    first_contact: Optional[dict] = None

    pre_x = [0.0] * n
    pre_y = [0.0] * n
    D = float(p.D)
    dt = float(p.g.dt)

    if not optimize_sleeping:
        for i in all_idx:
            p.active[i] = True

    # 静止球邻近唤醒状态
    near_static: list[int] = []
    awake_at_scan: set[int] = set()
    scan_bound = 0.0
    scan_k = _SCAN_INTERVAL
    next_scan_tick = 1

    stop_tick = 0
    stop_reason = "max_ms"

    flight = None
    if accelerate and geom is SNOOKER and 0 < sample_ms <= 1024 and pc <= .1 and remove_pocketed and optimize_sleeping:
        from fast_flight import Flight
        if Flight.available:
            flight = Flight(sample_ms)
    while p.tick < max_ms_i:
        if cancelled is not None and (flight or p.tick % 32 == 0) and cancelled():
            from concurrent.futures import CancelledError
            raise CancelledError()
        if not awake:
            stop_tick = p.tick
            stop_reason = "all_stopped"
            break

        if flight:
            jumped = flight.run(p, init.keys()-removed, awake, max_ms_i-p.tick, 0.0 if pocket_mouth else pc2, tracked, last_sample, timeline)
            if p.tick >= max_ms_i or jumped == 1024:
                continue
            next_scan_tick = p.tick + 1
        if optimize_sleeping:
            upcoming = p.tick + 1
            cur_max = 0.0
            for i in awake:
                bi = p.balls[i]
                s = abs(bi.vx) + abs(bi.vy)
                if s > cur_max:
                    cur_max = s
            need_rescan = upcoming >= next_scan_tick
            if not need_rescan:
                if cur_max > scan_bound + 1e-12:
                    need_rescan = True
                else:
                    for i in awake:
                        if i not in awake_at_scan:
                            need_rescan = True
                            break
            if need_rescan:
                scan_bound = cur_max
                lim = D + ((scan_bound + _GROWTH_PER_TICK * scan_k) * dt * scan_k) + 1e-4
                # 邻近闭包：与运动球或已唤醒静止球包围盒相邻的静止球一起激活，
                # 覆盖同一 tick 内连续碰撞传递（如球堆）。
                near_static = []
                frontier = list(awake)
                remaining = [j for j in all_idx if j not in awake and j not in removed]
                while frontier:
                    added: list[int] = []
                    for j in remaining:
                        bj = p.balls[j]
                        xj = bj.x
                        yj = bj.y
                        hit = False
                        for i in frontier:
                            bi = p.balls[i]
                            ddx = bi.x - xj
                            if -lim < ddx < lim:
                                ddy = bi.y - yj
                                if -lim < ddy < lim:
                                    hit = True
                                    break
                        if hit:
                            added.append(j)
                    if not added:
                        break
                    near_static.extend(added)
                    if len(added) == len(remaining):
                        remaining = []
                    else:
                        added_set = set(added)
                        remaining = [j for j in remaining if j not in added_set]
                    frontier = added
                awake_at_scan = set(awake)
                next_scan_tick = upcoming + scan_k

            act = list(awake)
            for j in near_static:
                if j not in awake and j not in removed:
                    act.append(j)
            p.active = [False] * n
            for i in act:
                p.active[i] = True
        else:
            act = [i for i in all_idx if i not in removed]

        for i in act:
            bi = p.balls[i]
            pre_x[i] = bi.x
            pre_y[i] = bi.y
        p.ball_hits.clear()
        p.rail_hits.clear()
        p.sunk.clear()

        stopped = p.step()
        tick = p.tick

        # ---- 更新运动球集合 ----
        new_awake: set[int] = set()
        for i in act:
            if i in removed:
                continue
            bi = p.balls[i]
            if bi.vx != 0.0 or bi.vy != 0.0 or bi.c != 0.0 or bi.d != 0.0 or bi.w != 0.0:
                new_awake.add(i)
        awake = new_awake

        # ---- 球-球碰撞事件 & 首次碰球 ----
        tick_balls: set[int] = set()
        if p.ball_hits:
            seen_pairs: set[tuple[int, int]] = set()
            for a, bb, rel, ax, ay, bx, by in p.ball_hits:
                key = (a, bb) if a < bb else (bb, a)
                if key in seen_pairs:
                    continue
                seen_pairs.add(key)
                contact = ((ax + bx) * 0.5, (ay + by) * 0.5)
                events.append({
                    "time_ms": tick, "type": "ball", "ball": a, "other": bb,
                    "balls": [a, bb], "position": contact, "a_point": (ax, ay),
                    "b_point": (bx, by), "rel_speed": float(rel),
                })
                tick_balls.add(a)
                tick_balls.add(bb)
                if first_contact is None and (a == 0 or bb == 0):
                    other = bb if a == 0 else a
                    if a == 0:
                        cp, tp = (ax, ay), (bx, by)
                    else:
                        cp, tp = (bx, by), (ax, ay)
                    cpt = ((cp[0] + tp[0]) * 0.5, (cp[1] + tp[1]) * 0.5)
                    first_contact = {
                        "tick": tick, "time_ms": tick, "ball": other,
                        "cue_point": cp, "target_point": tp,
                        "contact_point": cpt, "position": cpt,
                        "rel_speed": float(rel),
                    }

        # ---- 库边碰撞事件 ----
        if p.rail_hits:
            seen_rail: set[int] = set()
            for i in p.rail_hits:
                if i in seen_rail or i in p.sunk:
                    continue
                seen_rail.add(i)
                bi = p.balls[i]
                events.append({
                    "time_ms": tick, "type": "rail", "ball": i, "balls": [i],
                    "position": (float(bi.x), float(bi.y)),
                })
                tick_balls.add(i)

        # Live mode uses the actual trigger segments. The optional circular
        # estimate remains available for legacy solver callers.
        if pc > 0.0 and pockets:
            for i in (p.sunk if pocket_mouth else list(awake)):
                if i in removed or i in captured_once:
                    continue
                bi = p.balls[i]
                xi, yi = bi.x, bi.y
                if pocket_mouth:
                    caught = min(pockets, key=lambda pk: (xi-pk.x)**2+(yi-pk.y)**2)
                elif abs(yi) < min_abs_py - pc:
                    continue
                else:
                    caught = next((pk for pk in pockets if (xi-pk.x)**2+(yi-pk.y)**2 < pc2), None)
                if caught is None:
                    continue
                pos = (float(xi), float(yi))
                captured_once.add(i)
                pocketed.append({
                    "ball": i, "pocket": caught.name, "time_ms": tick,
                    "tick": tick, "position": pos,
                })
                events.append({
                    "time_ms": tick, "type": "pocket", "ball": i, "balls": [i],
                    "pocket": caught.name, "position": pos,
                })
                tick_balls.add(i)
                if remove_pocketed:
                    removed.add(i)
                    awake.discard(i)
                    p.active[i] = False

        # ---- 轨迹采样：事件点强制写入（事件前一点 + 事件后一点） ----
        if tick_balls:
            for i in tick_balls:
                path = tracked.get(i)
                if path is None:
                    path = []
                    tracked[i] = path
                _append_xy(path, pre_x[i], pre_y[i])
                bi = p.balls[i]
                _append_xy(path, bi.x, bi.y)
                last_sample[i] = tick

        if timeline is not None:
            for i in tick_balls | (awake if tick % max(1, sample_ms) == 0 else set()):
                if timeline[i][-1][0] < tick-1:
                    timeline[i].append((tick-1,pre_x[i],pre_y[i]))
                timeline[i].append((tick,p.balls[i].x,p.balls[i].y))

        # ---- 周期采样 ----
        if sample_ms > 0:
            for i, path in tracked.items():
                if i in removed:
                    continue
                if tick - last_sample.get(i, 0) >= sample_ms:
                    bi = p.balls[i]
                    _append_xy(path, bi.x, bi.y)
                    last_sample[i] = tick

        if stopped:
            stop_tick = tick
            stop_reason = "all_stopped"
            break
    else:
        stop_tick = p.tick
        stop_reason = "max_ms"

    # ---- 收尾：补齐每球最后一点、组装结果 ----
    for i, path in tracked.items():
        bi = p.balls[i]
        _append_xy(path, bi.x, bi.y)

    if timeline is not None:
        for i in tracked:
            if i not in removed and timeline[i][-1][0] < stop_tick:
                timeline[i].append((stop_tick,p.balls[i].x,p.balls[i].y))
    final_positions = {i: (float(p.balls[i].x), float(p.balls[i].y)) for i in all_idx}
    events.append({
        "time_ms": int(stop_tick), "type": "stop", "ball": None, "balls": [],
        "position": None, "reason": stop_reason,
    })
    cue_path = tracked.get(0)
    if cue_path is None:                      # 理论上不会发生（0 始终在 tracked 中）
        cue_path = [(start_x, start_y)]
        tracked[0] = cue_path
    ball_paths = {i: tracked[i] for i in sorted(tracked)}
    return TrajResult(
        cue_path=cue_path,
        ball_paths=ball_paths,
        first_contact=first_contact,
        events=events,
        pocketed=pocketed,
        final_positions=final_positions,
        duration_ms=int(stop_tick),
    )


# ---------------------------------------------------------------------------
# 基准（供自测/调优用）
# ---------------------------------------------------------------------------
def benchmark(repeats: int = 3) -> dict:
    """对若干典型场景计时（毫秒）。返回 {场景名: 最快耗时ms}。"""
    sparse22 = [{"index": 0, "x": -1.2, "y": 0.0}]
    for i in range(21):
        # 21 个静止球分布在直线 y=0 两侧，模拟 22 球台面
        y = 0.15 + 0.03 * (i % 8) if i % 2 == 0 else -0.16 - 0.03 * (i % 7)
        x = -1.3 + 0.24 * (i // 2) + 0.013 * (i % 3)
        sparse22.append({"index": i + 1, "x": round(x, 4), "y": round(y, 4)})

    scenes = [
        ("empty_1ball_6000ms_5.6", [{"index": 0, "x": -1.2, "y": 0.0}], (1.0, 0.0), 5.6, 6000),
        ("chain_3balls_6000ms_1.5",
         [{"index": 0, "x": -1.0, "y": 0.0}, {"index": 1, "x": 0.0, "y": 0.0},
          {"index": 2, "x": 1.3, "y": 0.0}], (1.0, 0.0), 1.5, 6000),
        ("chain_3balls_hit_6000ms_5.0",
         [{"index": 0, "x": -1.0, "y": 0.0}, {"index": 1, "x": 0.0, "y": 0.0},
          {"index": 2, "x": 1.3, "y": 0.0}], (1.0, 0.0), 5.0, 6000),
        ("sparse22_1moving_6000ms_5.6", sparse22, (1.0, 0.0), 5.6, 6000),
    ]
    out: dict[str, float] = {}
    for name, balls, direction, speed, max_ms in scenes:
        predict_shot(balls, direction, speed, max_ms=max_ms, optimize_sleeping=True)
        best = float("inf")
        for _ in range(repeats):
            t0 = time.perf_counter()
            predict_shot(balls, direction, speed, max_ms=max_ms, optimize_sleeping=True)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            if dt_ms < best:
                best = dt_ms
        out[name] = round(best, 2)
    return out


# ---------------------------------------------------------------------------
# 自测
# ---------------------------------------------------------------------------
def _test_chain_shot() -> None:
    """2~3 球连撞：白球 (1,0) v=1.5；校验前进方向、首次碰球、后续球路/库边折点、与直接 Physics 对拍。"""
    from aim_solver import BallIn, D as BALL_D, FAR_X, R as BALL_R
    from taqiu_physics import Physics, setup_ball

    layout = [BallIn(0, -1.0, 0.0, "白球"), BallIn(1, 0.0, 0.0, "红球"),
              BallIn(2, 1.3, 0.0, "红球")]
    t0 = time.perf_counter()
    res = predict_shot(layout, (1.0, 0.0), 1.5, max_ms=6000)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert isinstance(res, TrajResult)
    assert set(res.final_positions.keys()) == {0, 1, 2}
    cue = res.cue_path
    assert cue is res.ball_paths.get(0), "cue_path 应与 ball_paths[0] 为同一列表"

    # (a) 白球先沿 +X 运动
    assert abs(cue[0][0] + 1.0) < 1e-6 and abs(cue[0][1]) < 1e-9, f"白球起点异常: {cue[0]}"
    assert len(cue) > 100, f"cue_path 采样点过少: {len(cue)}"
    early = cue[:40]
    assert all(b[0] > a[0] for a, b in zip(early, early[1:])), "白球起步未沿 +X 单调前进"
    assert all(abs(pt[1]) < 1e-9 for pt in early), "白球起步 Y 不应变化（dir=(1,0), spin=0）"

    # (b) first_contact
    fc = res.first_contact
    assert fc is not None, "first_contact 不应为 None"
    assert fc["ball"] == 1, f"首次撞到球号应为 1，实际 {fc['ball']}"
    assert fc["tick"] == fc["time_ms"] == 826, f"首次碰球 tick 异常: {fc}"
    cp, tp = fc["cue_point"], fc["target_point"]
    assert cp[0] < tp[0] and abs(cp[1]) < 1e-9 and abs(tp[1]) < 1e-9, f"首次碰球位置异常: {fc}"
    sep = math.hypot(tp[0] - cp[0], tp[1] - cp[1])
    assert abs(sep - (BALL_D + 0.001)) < 2e-5, f"首次碰球球心距 {sep:.7f} 应为 D+0.001"
    assert cp in cue, "first_contact.cue_point 应作为路径点写入 cue_path"
    ev0 = res.events[0]
    assert ev0["type"] == "ball" and ev0["time_ms"] == 826 and ev0["balls"] == [0, 1], f"首个事件异常: {ev0}"
    assert ev0["position"] == fc["contact_point"] == fc["position"]

    # (c) 后续目标球轨迹
    p1 = res.ball_paths.get(1)
    p2 = res.ball_paths.get(2)
    assert p1 is not None and len(p1) > 100, "球1轨迹缺失或采样不足"
    assert p2 is not None and len(p2) > 80, "球2轨迹缺失或采样不足"
    assert abs(p1[0][0]) < 1e-9 and abs(p1[0][1]) < 1e-9, "球1轨迹应从静止位置出发"
    assert all(b[0] > a[0] for a, b in zip(p1[:80], p1[1:80])), "球1被撞后应沿 +X 前进"
    assert abs(p2[0][0] - 1.3) < 1e-6 and abs(p2[0][1]) < 1e-9, "球2轨迹应从静止位置出发"
    assert p2[8][0] > p2[0][0] + 0.02 and p2[-1][0] > p2[0][0] + 0.25, "球2应被球1撞动"
    ev_chain = [e for e in res.events if e["type"] == "ball" and e["balls"] == [1, 2]]
    assert len(ev_chain) == 1 and ev_chain[0]["time_ms"] > fc["time_ms"], "缺少球1→球2碰撞事件"

    # (d) 球2的库边反弹折点（事件位置写入路径、前后方向相反、不被弦截角）
    rails2 = [e for e in res.events if e["type"] == "rail" and e["ball"] == 2]
    assert rails2, "球2应至少撞库一次"
    rail = rails2[0]
    pos = rail["position"]
    assert rail["time_ms"] > ev_chain[0]["time_ms"]
    assert abs(pos[0] - (FAR_X - BALL_R)) < 1e-5 and abs(pos[1]) < 1e-9, f"库边接触点异常: {pos}"
    k = p2.index(pos)
    assert 0 < k < len(p2) - 1, "库边事件位置应作为路径点写入"
    assert p2[k - 1][0] < pos[0] and p2[k + 1][0] < pos[0], "库边前后点应在库内侧/已反向离开"
    assert abs(max(pt[0] for pt in p2) - pos[0]) <= 1e-12, "路径最大 X 应等于库边折点（未用弦截角）"
    assert p2[k - 2][0] < p2[k - 1][0] < p2[k][0] and p2[k][0] - p2[k + 1][0] > 1e-4

    # (e) 结束事件
    stop = res.events[-1]
    assert stop["type"] == "stop" and stop["reason"] == "all_stopped", f"结束事件异常: {stop}"
    assert stop["time_ms"] == res.duration_ms and 5000 < res.duration_ms <= 6000, f"时长异常: {res.duration_ms}"

    # (f) 与直接 Physics（全部输入球 active、不优化、不观测）同步推进对拍
    ref = Physics()
    ref.active = [False] * ref.n
    for b in layout:
        setup_ball(ref, b.index, b.x, b.y)
    setup_ball(ref, 0, layout[0].x, layout[0].y, vx=1.5, vy=0.0)
    ref_fc = None
    for _ in range(res.duration_ms):
        ref.step()
        if ref_fc is None:
            for j in (1, 2):
                bj = ref.balls[j]
                if bj.vx != 0.0 or bj.vy != 0.0:
                    ref_fc = (ref.tick, j)
                    break
    assert ref.tick == res.duration_ms, f"直接 Physics tick={ref.tick} != duration_ms={res.duration_ms}"
    assert ref_fc == (fc["tick"], fc["ball"]), f"直接 Physics 首次碰球 {ref_fc} != {(fc['tick'], fc['ball'])}"
    maxdiff = 0.0
    for b in layout:
        rb = ref.balls[b.index]
        x, y = res.final_positions[b.index]
        maxdiff = max(maxdiff, abs(rb.x - x), abs(rb.y - y))
    assert maxdiff < 1e-9, f"final_positions 与直接 Physics 偏差 {maxdiff}"

    # (g) 睡眠优化与非优化（全输入球常驻 active）逐位一致
    naive = predict_shot(layout, (1.0, 0.0), 1.5, max_ms=6000, optimize_sleeping=False)
    assert (naive.events == res.events and naive.final_positions == res.final_positions
            and naive.ball_paths == res.ball_paths and naive.first_contact == res.first_contact
            and naive.duration_ms == res.duration_ms), "睡眠优化结果与全激活推进不一致"

    evs = [(e["time_ms"], e["type"], e.get("ball")) for e in res.events]
    print(f"[PASS] 三球连撞 (1,0) v=1.5：耗时 {elapsed_ms:.1f} ms | first_contact tick={fc['tick']} ball={fc['ball']} "
          f"cue={tuple(round(v, 5) for v in cp)} target={tuple(round(v, 5) for v in tp)}")
    print(f"       事件={evs} | 球路点数={ {k: len(v) for k, v in res.ball_paths.items()} } | "
          f"球2库边折点 x={pos[0]:.6f}（路径第{k}点，前后反向）")
    print(f"       直接 Physics 对拍：tick={ref.tick} 首次碰球={ref_fc} 最终位置最大偏差={maxdiff:.2e}；"
          f"optimize_sleeping=False 结果逐位一致")


def _test_empty_table_rebound() -> None:
    """空台单白球：多次库边反弹折线、拐点前后反向、与直接 Physics 对拍。"""
    from aim_solver import FAR_X, R as BALL_R
    from taqiu_physics import Physics, setup_ball

    balls = [{"index": 0, "x": -1.2, "y": 0.0}]
    t0 = time.perf_counter()
    res = predict_shot(balls, (1.0, 0.0), 5.0, max_ms=5000)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert res.first_contact is None, "空台不应有 first_contact"
    assert res.pocketed == [], "水平中线不应进袋"
    assert set(res.ball_paths) == {0} and res.cue_path is res.ball_paths[0]
    cue = res.cue_path
    assert abs(cue[0][0] + 1.2) < 1e-6 and abs(cue[0][1]) < 1e-9
    assert cue[1][0] > cue[0][0], "白球应先向 +X 运动"
    assert abs(cue[-1][0] - res.final_positions[0][0]) <= 1e-12, "轨迹末点应等于最终位置"
    assert abs(cue[-1][1] - res.final_positions[0][1]) <= 1e-12

    rails = [e for e in res.events if e["type"] == "rail"]
    assert len(rails) == 2, f"v=5.0/5000ms 空台应恰好两次库边，实际 {len(rails)}"
    wall = FAR_X - BALL_R
    corners: list[tuple[int, tuple[float, float], int]] = []
    for ev in rails:
        pos = ev["position"]
        assert ev["ball"] == 0
        assert abs(abs(pos[0]) - wall) < 1e-5 and abs(pos[1]) < 1e-9, f"库边接触点异常: {pos}"
        idx = cue.index(pos)
        assert 0 < idx < len(cue) - 1, "库边位置必须是路径中的内部点"
        corners.append((idx, pos, ev["time_ms"]))

    assert corners[0][1][0] > 0 and corners[1][1][0] < 0, "应先撞右库再撞左库"
    for idx, pos, _ms in corners:
        toward_wall = 1.0 if pos[0] > 0 else -1.0
        assert (cue[idx][0] - cue[idx - 1][0]) * toward_wall > 0.0, "拐点前一点应朝库边运动"
        assert (cue[idx + 1][0] - cue[idx][0]) * toward_wall < 0.0, "拐点后一点应已反向离开库边"
    assert abs(max(pt[0] for pt in cue) - wall) < 1e-6, "右库拐点应是轨迹最大 X"
    assert abs(min(pt[0] for pt in cue) + wall) < 1e-6, "左库拐点应达到 -wall"
    i1, i2 = corners[0][0], corners[1][0]
    xs = [cue[k][0] for k in range(i1, i2 + 1)]
    assert all(b < a for a, b in zip(xs, xs[1:])), "两次库边之间应单调向左"

    # 与直接 Physics 对拍
    ref = Physics()
    ref.active = [False] * ref.n
    setup_ball(ref, 0, -1.2, 0.0)
    setup_ball(ref, 0, -1.2, 0.0, vx=5.0, vy=0.0)
    for _ in range(res.duration_ms):
        ref.step()
    diff = max(abs(ref.balls[0].x - res.final_positions[0][0]),
               abs(ref.balls[0].y - res.final_positions[0][1]))
    assert ref.tick == res.duration_ms and diff < 1e-9, f"空台与直接 Physics 偏差: tick={ref.tick} diff={diff}"
    stop = res.events[-1]
    assert stop["type"] == "stop" and stop["reason"] == "max_ms"
    assert stop["time_ms"] == res.duration_ms == 5000
    print(f"[PASS] 空台反弹 (1,0) v=5.0/5000ms：耗时 {elapsed_ms:.1f} ms | 采样点={len(cue)} | "
          f"库边={'/'.join(f'{pt[0]:+.6f}@{ms}ms' for _i, pt, ms in corners)} | 直接 Physics 偏差={diff:.2e}")


def _test_api_contracts() -> None:
    """clamp、速度向量入口、dict/BallIn/active、spin、进袋捕获、参数校验、睡眠优化对拍。"""
    from aim_solver import BallIn, FAR_X, FAR_Y

    base = [{"index": 0, "x": -1.2, "y": 0.0}]

    # clamp：speed=50 应被夹到 G.max_speed(5.6)
    r_fast = predict_shot(base, (1.0, 0.0), 50.0, max_ms=600)
    r_cap = predict_shot(base, (1.0, 0.0), float(SNOOKER.max_speed), max_ms=600)
    assert (r_fast.ball_paths == r_cap.ball_paths and r_fast.events == r_cap.events
            and r_fast.final_positions == r_cap.final_positions), "clamp=True 未把速度夹到 max_speed"
    r_unclamped = predict_shot(base, (1.0, 0.0), 50.0, max_ms=50, clamp=False)
    r_cap_50 = predict_shot(base, (1.0, 0.0), float(SNOOKER.max_speed), max_ms=50)
    assert r_unclamped.final_positions[0][0] > r_cap_50.final_positions[0][0] + 0.5, "clamp=False 应允许超速"

    # 方向+speed 与直接给速度向量等价
    rv = predict_shot(base, (5.0, 0.0), None, max_ms=1200)
    rd = predict_shot(base, (1.0, 0.0), 5.0, max_ms=1200)
    assert rv.ball_paths == rd.ball_paths and rv.events == rd.events and rv.final_positions == rd.final_positions, \
        "speed=None 速度向量入口与 方向+speed 不一致"

    # dict / BallIn 两种输入结果一致；active=False 条目忽略
    b_dict = [{"index": 0, "x": -1.0, "y": 0.0}, {"index": 1, "x": 0.0, "y": 0.0},
              {"index": 2, "x": 1.3, "y": 0.0}]
    b_obj = [BallIn(b["index"], b["x"], b["y"]) for b in b_dict]
    ra = predict_shot(b_dict, (1.0, 0.0), 1.5, max_ms=1000)
    rb = predict_shot(b_obj, (1.0, 0.0), 1.5, max_ms=1000)
    assert (ra.events == rb.events and ra.ball_paths == rb.ball_paths
            and ra.final_positions == rb.final_positions and ra.first_contact == rb.first_contact), \
        "dict 与 BallIn 输入结果不一致"
    r_inactive = predict_shot([{"index": 0, "x": -1.0, "y": 0.0},
                               {"index": 1, "x": 0.0, "y": 0.0, "active": False}],
                              (1.0, 0.0), 1.5, max_ms=2000)
    assert set(r_inactive.final_positions) == {0} and set(r_inactive.ball_paths) == {0}, "active=False 的球未被忽略"
    assert r_inactive.first_contact is None, "active=False 的球不应被撞到"

    # spin=(c,d,w) 设置到白球并生效
    r0 = predict_shot([{"index": 0, "x": 0.0, "y": 0.0}], (1.0, 0.0), 1.5, max_ms=1500)
    rs = predict_shot([{"index": 0, "x": 0.0, "y": 0.0}], (1.0, 0.0), 1.5, spin=(1.5, 0.0, 0.0), max_ms=1500)
    assert rs.ball_paths != r0.ball_paths and abs(rs.final_positions[0][1]) > 1e-3, "spin=(c,d,w) 未生效"
    assert abs(rs.final_positions[0][1] - r0.final_positions[0][1]) > 1e-3

    # 进袋检测：朝左下角袋口打，使用 aim_solver.POCKETS + 捕获半径 0.10
    pocket_balls = [{"index": 0, "x": -0.8, "y": 0.2}]
    aim_dir = (-FAR_X - (-0.8), -FAR_Y - 0.2)
    rp = predict_shot(pocket_balls, aim_dir, 2.5, max_ms=2000)
    assert len(rp.pocketed) == 1, f"应捕获进袋 1 次，实际 {rp.pocketed}"
    pk = rp.pocketed[0]
    assert pk["ball"] == 0 and pk["pocket"] == "左下角" and pk["time_ms"] > 0, f"进袋记录异常: {pk}"
    dist_pk = math.hypot(pk["position"][0] + FAR_X, pk["position"][1] + FAR_Y)
    assert dist_pk < 0.10, f"捕获点应在袋口半径 0.10 内，实际 {dist_pk}"
    pe = [e for e in rp.events if e["type"] == "pocket"]
    assert len(pe) == 1 and pe[0]["time_ms"] == pk["time_ms"] and pe[0]["position"] == pk["position"]
    assert rp.final_positions[0] == pk["position"], "进袋球应冻结在捕获位置"
    assert rp.duration_ms == pk["time_ms"], "白球进袋后应立即结束（无其它运动球）"
    assert rp.events[-1]["type"] == "stop" and rp.events[-1]["reason"] == "all_stopped"
    rp_naive = predict_shot(pocket_balls, aim_dir, 2.5, max_ms=2000, optimize_sleeping=False)
    assert (rp_naive.pocketed == rp.pocketed and rp_naive.events == rp.events
            and rp_naive.ball_paths == rp.ball_paths and rp_naive.final_positions == rp.final_positions), \
        "进袋场景睡眠优化与非优化不一致"
    # 关闭进袋检测：同一杆不会捕获
    rp_raw = predict_shot(pocket_balls, aim_dir, 2.5, max_ms=2000, pocket_catch=None)
    assert rp_raw.pocketed == [], "pocket_catch=None 时不应进袋检测"

    # 零方向/零速度：原地静止
    rz = predict_shot([{"index": 0, "x": -0.8, "y": 0.2}], (0.0, 0.0), 0.0, max_ms=1000)
    assert rz.duration_ms == 0 and rz.events[-1]["reason"] == "zero_speed"
    assert rz.cue_path == [(-0.800000011920929, 0.20000000298023224)] or abs(rz.cue_path[0][0] + 0.8) < 1e-6

    # 输入校验
    for bad_balls in ([{"index": 1, "x": 0.0, "y": 0.0}],
                      [{"index": 0, "x": 0.0, "y": 0.0}, {"index": 0, "x": 0.1, "y": 0.0}],
                      [{"index": 0, "x": 0.0, "y": 0.0}, {"index": 22, "x": 0.1, "y": 0.0}]):
        try:
            predict_shot(bad_balls, (1.0, 0.0), 1.0, max_ms=100)
        except ValueError:
            pass
        else:
            raise AssertionError(f"非法输入应抛 ValueError: {bad_balls}")

    print(f"[PASS] API 契约：clamp(50→{float(SNOOKER.max_speed):.4f})、速度向量入口、dict/BallIn/active、"
          f"spin=(1.5,0,0)、进袋捕获（{pk['pocket']} @ {pk['time_ms']}ms，捕获半径 {dist_pk:.4f}）、"
          f"零速静止、非法输入校验；进袋场景睡眠优化逐位一致")


if __name__ == "__main__":
    print("=== research/live_trajectory.py 自测 ===")
    _test_chain_shot()
    _test_empty_table_rebound()
    _test_api_contracts()
    print("benchmark(最佳耗时ms):", benchmark(repeats=2))
    print("=== ALL PASS ===")
