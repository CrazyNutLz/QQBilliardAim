#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
taqiu_physics.py — clean-room Python port of the 2D billiards physics core
reversed from QQGame PocketRPG `PocketClient.dll` (32-bit, image base 0x10000000).

Reversed routines
-----------------
  FUN_10054fb0  table cloth friction / sliding -> rolling (per-ball)
  FUN_10054770  ball vs ball impulse + overlap separation
  FUN_10055a30  ball vs oriented line segment (cushion / pocket jaw) impulse
  FUN_10055ff0  cushion dispatch: selects jaw/rail segments by quadrant
  FUN_10054f40  repeated ball-ball resolution for one ball after integration
  FUN_10055730  main sub-step: integrate every active ball, rail, ball-ball

State layout (base S = Q + 0x18 for snapshot A; Q + 0x2f4 for live state B)
  S+0x004 + 4*i : x
  S+0x05c + 4*i : y
  S+0x0b4 + 4*i : surface velocity C (x-like component of spin couple)
  S+0x10c + 4*i : surface velocity D (y-like component)
  S+0x164 + 4*i : vertical spin w
  S+0x1bc + 4*i : vx  (centre velocity, integrated into x)
  S+0x214 + 4*i : vy  (centre velocity, integrated into y)
  S+0x26c + i   : rolling/contact flag byte
  S+0x284 + 4*i : last cushion incidence angle (radians, float)

All values are single precision in the binary.  This port rounds to float32 at
the same stores/loads that matter for trajectory prediction, while keeping the
code readable.
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

MAX_BALLS = 22
STATE_SIZE = 0x2DC


def f32(x: float) -> float:
    return struct.unpack("<f", struct.pack("<f", float(x)))[0]


def u32_as_f32(x: int) -> float:
    return struct.unpack("<f", struct.pack("<I", x))[0]


# ---------------------------------------------------------------------------
# Constants recovered from PocketClient.dll
# ---------------------------------------------------------------------------
# rdata 0x100bf778..0x100bf80c
EPS          = u32_as_f32(0x358637BD)   # 1e-6
EPS_SPEED    = u32_as_f32(0x3C23D70A)   # 0.01   (stop threshold in FUN_10054660)
DT           = u32_as_f32(0x3F800000) / 1000.0  # _DAT_100da400 = [100ce740]/1000 = 0.001 s
TICK_HZ_INV  = 1.0
PI           = u32_as_f32(0x40490FDB)

# physics object Q constructor FUN_10054480 (offsets are absolute Q fields)
class PhysConfig:
    radius_diameter = f32(0.093023874)   # _DAT_100ce7f0, ball diameter D (collision distance)
    max_speed       = u32_as_f32(0x40B33333)  # 5.6
    k_5e0 = u32_as_f32(0x38D1B717)   # 0.0001
    k_5e4 = u32_as_f32(0x3F733333)   # 0.95
    k_5e8 = u32_as_f32(0x3E4CCCCD)   # 0.2
    k_5ec = u32_as_f32(0x3FE66666)   # 1.8
    k_5f0 = u32_as_f32(0x400CCCCD)   # 2.2
    k_5f4 = u32_as_f32(0x3DC28F5C)   # 0.095
    k_5f8 = u32_as_f32(0x3F666666)   # 0.9
    k_5fc = u32_as_f32(0x3F6147AE)   # 0.88
    k_600 = u32_as_f32(0x3E99999A)   # 0.3
    k_604 = u32_as_f32(0x3F7D70A4)   # 0.99
    k_608 = u32_as_f32(0x3F333333)   # 0.7
    k_60c = u32_as_f32(0x3ECCCCCD)   # 0.4
    k_610 = 0.0
    k_614 = u32_as_f32(0x3F4CCCCD)   # 0.8
    # interpolation table P+0x618.. (16+1 floats)
    tbl = [
        u32_as_f32(0x00000000), u32_as_f32(0x3DCCCCCD), u32_as_f32(0x3E2E147B),
        u32_as_f32(0x3E3851EC), u32_as_f32(0x3E428F5C), u32_as_f32(0x3E4CCCCD),
        u32_as_f32(0x3E800000), u32_as_f32(0x3ECCCCCD), u32_as_f32(0x3F19999A),
        u32_as_f32(0x3F333333), u32_as_f32(0x3F4CCCCD), u32_as_f32(0x3F666666),
        u32_as_f32(0x3F6E147B), u32_as_f32(0x3F733333), u32_as_f32(0x3F7AE148),
        u32_as_f32(0x3F800000), u32_as_f32(0x3F800000),
    ]


CFG = PhysConfig()
D_BALL = CFG.radius_diameter      # collision distance = 2R in physics
R_BALL = D_BALL / 2.0             # _DAT_100da44c


# Snooker (game type 0x10) constants installed by FUN_10056cd0 / FUN_10056f50
@dataclass
class TableGeom:
    r: float = f32(0.093023874)
    dt: float = f32(0.001)
    max_speed: float = f32(5.6)
    ce7f4: float = f32(0.003672)   # FUN_100575d0 overwrites the 0.007344 from FUN_10056cd0
    ce7f8: float = f32(3.34)
    ce7fc: float = f32(1.74)
    half_w: float = f32(1.67)       # DAT_100da450
    half_h: float = f32(0.87)       # DAT_100da454
    # cushion segment coordinates (FUN_10056f50: rdata pixels / 500)
    a404: float = f32(804.0 / 500.0)   # 1.608
    a40c: float = f32(851.0 / 500.0)   # 1.702
    a408: float = f32(32.0 / 500.0)    # 0.064
    a414: float = f32(409.0 / 500.0)   # 0.818
    a410: float = f32(456.0 / 500.0)   # 0.912
    a418: float = f32(453.0 / 500.0)   # 0.906
    a428: float = f32(39.0 / 500.0)    # 0.078
    a424: float = f32(780.0 / 500.0)   # 1.56
    a420: float = f32(388.0 / 500.0)   # 0.776


SNOOKER = TableGeom()


# ---------------------------------------------------------------------------
# State container
# ---------------------------------------------------------------------------
class BallState:
    __slots__ = ("x", "y", "c", "d", "w", "vx", "vy", "rolling", "angle")
    def __init__(self):
        self.x = self.y = 0.0
        self.c = self.d = 0.0     # S+0xb4, S+0x10c  spin-couple surface velocity
        self.w = 0.0              # S+0x164 vertical spin
        self.vx = self.vy = 0.0   # S+0x1bc, S+0x214 centre velocity
        self.rolling = 0          # S+0x26c
        self.angle = 0.0          # S+0x284

    def copy(self) -> "BallState":
        b = BallState()
        for k in BallState.__slots__:
            setattr(b, k, getattr(self, k))
        return b

    def __repr__(self):
        return (f"Ball(x={self.x:.5f}, y={self.y:.5f}, vx={self.vx:.5f}, vy={self.vy:.5f}, "
                f"c={self.c:.4f}, d={self.d:.4f}, w={self.w:.4f})")


class Physics:
    """Port of the Q object physics (all balls in one shared flat state)."""
    def __init__(self, geom: TableGeom = SNOOKER, n: int = MAX_BALLS):
        self.g = geom
        self.n = n
        self.balls: List[BallState] = [BallState() for _ in range(n)]
        self.active: List[bool] = [True] * n
        self.tick = 0
        self.warn_overflow = False

    # ---- helpers ---------------------------------------------------------
    @property
    def D(self) -> float:
        return self.g.r

    @property
    def R(self) -> float:
        return self.g.r * 0.5

    def clone(self) -> "Physics":
        p = Physics(self.g, self.n)
        p.balls = [b.copy() for b in self.balls]
        p.active = list(self.active)
        p.tick = self.tick
        return p

    # ---- table cloth friction: FUN_10054fb0 -----------------------------
    def friction_step(self, i: int) -> None:
        """Advance velocities/spin of ball i for one 1 ms tick (no gravity)."""
        P = CFG
        R = self.R
        b = self.balls[i]
        vx, vy, c, d, w = b.vx, b.vy, b.c, b.d, b.w
        if vx == 0.0 and vy == 0.0 and c == 0.0 and d == 0.0 and w == 0.0:
            return
        dt = self.g.dt
        fv = f32(R * P.k_60c)         # fVar5 = R*0.4
        a = f32((P.k_5f0 / fv) * dt)  # 0.11825...

        speed = f32(math.sqrt(f32(vx * vx + vy * vy)))
        if speed != 0.0:
            ux = f32(vx / speed)
            uy = f32(vy / speed)
            # rotate into velocity-aligned frame: forward = +x
            lat_v = f32(ux * vy - uy * vx)           # == 0 mathematically
            w_t = f32(ux * d - uy * c)               # lateral V2 component
            v_fwd = speed
            u_fwd = f32(ux * c + uy * d)             # forward V2 component
            rotated = True
        else:
            lat_v, w_t, v_fwd, u_fwd = vy, d, vx, c
            ux = uy = 0.0
            rotated = False

        # --- slip 1: forward surface velocity u_fwd decelerates to zero ---
        local_8 = 0.0
        if abs(u_fwd) >= EPS:
            if u_fwd <= 0.0:
                if u_fwd == 0.0:
                    du = 0.0
                    local_8 = 0.0
                else:
                    du = a
                    if 0.0 < du + u_fwd:
                        du = f32(-u_fwd)
                    local_8 = f32(-(du * fv))
            else:
                du = -a
                if du + u_fwd < 0.0:
                    du = f32(-u_fwd)
                local_8 = f32(-(du * fv))
        else:
            du = 0.0
            local_8 = 0.0

        # --- slip 2: rolling/sliding of centre speed vs lateral spin ------
        bVar6 = False
        slip = abs(f32(R * w_t + v_fwd))
        dv = 0.0
        dw_t = 0.0
        if slip >= EPS:
            target = f32(-R * w_t)
            if target <= v_fwd:
                if target < v_fwd:
                    cand = -a
                    if -f32((cand + w_t) * R) <= v_fwd:
                        dw_t = cand
                        dv = f32(cand * fv)
                    else:
                        bVar6 = True
                # equal: unreachable with slip>=eps
            else:
                cand = a
                if v_fwd <= -f32((cand + w_t) * R):
                    dw_t = cand
                    dv = f32(dt * P.k_5f0)   # +0.0022
                else:
                    bVar6 = True
        else:
            dw_t = 0.0
            bVar6 = True

        # --- vertical spin decay: w -> 0 at rate dt*P.k_5ec ---------------
        abs_w = abs(w)
        if abs_w >= EPS:
            if w <= 0.0:
                dw = f32(dt * P.k_5ec)
                if not (dw + w <= 0.0):
                    dw = f32(-w)
            else:
                dw = f32(-(dt * P.k_5ec))
                if not (0.0 <= dw + w):
                    dw = f32(-w)
        else:
            dw = 0.0

        if bVar6:
            b.rolling = 1
            dv = f32(-(dt * P.k_5f4))               # rolling resistance -0.000095
            dw_t = f32(-w_t - (dv + v_fwd) / R)      # enforce v + R*w_t' = -? rolling
        else:
            b.rolling = 0

        v_new = f32(v_fwd + dv)
        lat_new = f32(lat_v + local_8)
        u_new = f32(u_fwd + du)
        wt_new = f32(w_t + dw_t)
        w_new = f32(w + dw)

        if not rotated:
            b.vx, b.vy, b.c, b.d, b.w = v_new, lat_new, u_new, wt_new, w_new
        else:
            b.vx = f32(ux * v_new - uy * lat_new)
            b.vy = f32(uy * v_new + ux * lat_new)
            b.c = f32(ux * u_new - uy * wt_new)
            b.d = f32(uy * u_new + ux * wt_new)
            b.w = w_new

    # ---- ball-ball collision: FUN_10054770 ------------------------------
    def collide_balls(self, a: int, bb: int) -> Tuple[bool, float]:
        """Try impulse between ball a and ball b. Returns (hit, relative_speed)."""
        P = CFG
        D = self.D
        A = self.balls[a]
        B = self.balls[bb]
        if a == bb:
            return False, 0.0
        if not (self.active[a] and self.active[bb]):
            return False, 0.0
        dx = f32(B.x - A.x)
        dy = f32(B.y - A.y)
        if (D - 0.0143125) < abs(dx) and (D - 0.0143125) < abs(dy):
            return False, 0.0
        dist2 = f32(dx * dx + dy * dy)
        if dist2 >= f32(D * D):
            return False, 0.0
        dist = f32(math.sqrt(dist2))
        if dist == 0.0:
            return False, 0.0
        nx = f32(dx / dist)
        ny = f32(dy / dist)

        rvx = f32(A.vx - B.vx)
        rvy = f32(A.vy - B.vy)
        if rvx == 0.0 and rvy == 0.0:
            return False, 0.0
        vn = f32(nx * rvx + ny * rvy)
        vt = f32(nx * rvy - ny * rvx)
        an = f32(nx * A.c + ny * A.d)
        at = f32(nx * A.d - ny * A.c)
        bn = f32(nx * B.c + ny * B.d)
        bt = f32(nx * B.d - ny * B.c)
        rel = f32(math.sqrt(f32(vn * vn + vt * vt)))
        out = rel
        if rel <= EPS:
            ballvic = 0.0
            normal_a = 0.0
            tang_a = 0.0
            j = 0.0
        else:
            ballvic = f32(vn * P.k_5e4)
            normal_a = f32((A.w + B.w) * P.k_5e0 * ballvic)  # spin coupling
            tang_a = f32(vt * P.k_5e4 - normal_a)
            j = f32(vn / rel) * P.k_5e8
        one_minus_j = f32(1.0 - j)
        at_new = f32(one_minus_j * at - j * bt)
        bt_new = f32(one_minus_j * bt - at * j)

        # spin scalar w mix
        A.w, B.w = f32(one_minus_j * A.w - j * B.w), f32(one_minus_j * B.w - A.w * j)
        # A: normal spin unchanged, tangent mixed
        A.c = f32(an * nx - at_new * ny)
        A.d = f32(at_new * nx + an * ny)
        # B: normal unchanged, tangent mixed
        B.c = f32(bn * nx - bt_new * ny)
        B.d = f32(bt_new * nx + bn * ny)
        # translational velocities
        # A' = vB + tang_a * t  where t=(-ny,nx), no normal residual
        A.vx = f32(B.vx - tang_a * ny)
        A.vy = f32(B.vy + tang_a * nx)
        # B' = vB + ballvic*n + normal_a*t
        B.vx = f32(B.vx + ballvic * nx - normal_a * ny)
        B.vy = f32(B.vy + normal_a * nx + ballvic * ny)
        # position correction: B moved to distance (D+0.001) from A along n
        sep = f32(D + 0.001)
        B.x = f32(nx * sep + A.x)
        B.y = f32(ny * sep + A.y)
        return True, out

    def resolve_ball_collisions(self, i: int) -> bool:
        # The snooker Q constructor installs the derived vtable. Its slot
        # 0x1c (1005a610) follows the struck ball *before* the next sibling.
        # Explicit stack preserves that order without Python recursion depth.
        stack = [(i, 0)]
        hits = 0
        while stack:
            a, start = stack.pop()
            if not self.active[a]:
                continue
            for j in range(start, self.n):
                if j == a or not self.active[j]:
                    continue
                if self.collide_balls(a, j)[0]:
                    hits += 1
                    if hits > 4096:
                        raise ArithmeticError("同一时刻碰撞数异常，请检查重叠球位")
                    stack.append((a, j + 1))
                    stack.append((j, 0))
                    break
        return hits != 0

    def pocket_hit(self, i):
        # 10055ff0 -> 10058c00 -> 10058300: remove before pair tests.
        self.active[i] = False

    # ---- ball vs line segment: FUN_10055a30 ------------------------------
    def collide_segment(self, i: int, x1: float, y1: float, x2: float, y2: float,
                        out_max: Optional[list] = None) -> bool:
        P = CFG
        b = self.balls[i]
        R = self.R
        vx0, vy0 = b.vx, b.vy
        if vx0 == 0.0 and vy0 == 0.0:
            return False
        dx = f32(b.x - x1)
        dy = f32(b.y - y1)
        ex = f32(x2 - x1)
        ey = f32(y2 - y1)
        elen = f32(math.sqrt(f32(ex * ex + ey * ey)))
        if elen == 0.0:
            return False
        dirx = f32(ex / elen)
        diry = f32(ey / elen)
        along = f32(dirx * dx + diry * dy)
        perp = f32(dirx * dy - diry * dx)
        if not (along >= 0.0):
            return False
        if not (along < elen):
            return False
        if not (-R < perp < R):
            return False

        vt = f32(dirx * b.vx + diry * b.vy)      # along segment
        vn = f32(dirx * b.vy - diry * b.vx)      # left normal
        st = f32(diry * b.d + dirx * b.c)        # spin-couple, along
        sn = f32(dirx * b.d - diry * b.c)        # spin-couple, normal
        spin = b.w
        abs_n = abs(vn)
        speed = f32(math.sqrt(f32(vt * vt + vn * vn)))
        if out_max is not None and out_max[0] < abs_n:
            out_max[0] = abs_n

        if speed != 0.0:
            ratio = f32(abs_n / speed)
            ratio = max(-1.0, min(1.0, ratio))
            ang = f32(math.asin(ratio))
            b.angle = ang
            tt = f32(ang * 10.0)
            k = int(tt)  # trunc toward zero; tt >= 0
            if k > 15:
                k = 15
            # linear interpolation: P+0x618[k] .. P+0x61c[k]
            if k >= 15:
                interp = P.tbl[15] if tt >= 15.0 else P.tbl[k]
            else:
                lo = P.tbl[k]
                hi = P.tbl[k + 1]
                interp = f32((tt - k) * (hi - lo) + lo)

            new_vn = f32(-(vn * P.k_5fc))
            factor = f32(abs_n / P.k_614) if abs_n < P.k_614 else 1.0
            # V2 along friction toward zero
            delta = f32(abs(f32(new_vn * 5.0 / (2.0 * R))) * P.k_600)
            if abs(st) <= delta:
                st_new = 0.0
            elif st <= 0.0:
                st_new = f32(st + delta)
            else:
                st_new = f32(st - delta)
            J = f32(f32(f32(vt / R) - spin) * P.k_608 * factor * interp)
            vt_new = f32(vt * P.k_5f8 - f32(R * P.k_60c * J))
            sn_new = f32(sn * P.k_604)
            spin_new = f32(J + spin)
        else:
            new_vn = vn
            vt_new, st_new, sn_new, spin_new = vt, st, sn, spin

        b.w = spin_new
        b.vx = f32(dirx * vt_new - diry * new_vn)
        b.vy = f32(diry * vt_new + dirx * new_vn)
        b.c = f32(dirx * st_new - diry * sn_new)
        b.d = f32(diry * st_new + dirx * sn_new)
        # snap centre onto the legal (inside) side at perpendicular distance -R
        perp_final = -R
        b.x = f32(along * dirx - perp_final * diry + x1)
        b.y = f32(along * diry + perp_final * dirx + y1)
        return True

    # ---- cushion dispatcher: FUN_10055ff0 -------------------------------
    def collide_cushions(self, i: int) -> bool:
        g = self.g
        b = self.balls[i]
        D = self.D
        far_x = f32(g.half_w + g.ce7f4)   # 1.677344
        far_y = f32(g.half_h + g.ce7f4)   # 0.877344
        absx = abs(b.x)
        absy = abs(b.y)
        if absx < f32(g.half_w - D) and absy < f32(g.half_h - D):
            return False
        negx = b.x < 0.0
        negy = b.y < 0.0
        if not negx:
            quad = 1 if negy else 0
        else:
            quad = 3 if negy else 2

        A = g.a404; B = g.a40c; C = g.a408; Dd = g.a414; E = g.a410; F = g.a418; Gv = g.a428
        H = g.a424; I = g.a420

        hit1 = hit2 = False
        if quad == 0:
            hit1 = self.collide_segment(i, A, E, B, Dd)
            hit2 = self.collide_segment(i, -C, F, C, F)
        elif quad == 1:
            hit1 = self.collide_segment(i, B, -Dd, A, -E)
            hit2 = self.collide_segment(i, C, -F, -C, -F)
        elif quad == 2:
            hit1 = self.collide_segment(i, -B, Dd, -A, E)
            hit2 = self.collide_segment(i, -C, F, C, F)
        else:
            hit1 = self.collide_segment(i, -A, -E, -B, -Dd)
            hit2 = self.collide_segment(i, C, -F, -C, -F)
        if hit1 or hit2:
            self.pocket_hit(i)
            return True

        # second-stage segments (rails + pocket jaws)
        return self._cushion_stage2(i, quad, A, B, C, Dd, E, F, Gv, H, I, far_x, far_y)

    def _cushion_stage2(self, i, quad, A, B, C, Dd, E, F, Gv, H, I, far_x, far_y) -> bool:
        """Direct translation of the fall-through part of FUN_10055ff0."""
        hit_any = False
        if quad == 0:
            fVar8 = far_y
            fVar12 = far_x
            checks = [(H, fVar8, A, E), (B, Dd, fVar12, I), (C, F, Gv, fVar8), (Gv, fVar8, H, fVar8)]
            for seg in checks:
                if self.collide_segment(i, *seg):
                    hit_any = True
            # LAB_1005649c: f( fVar10, fVar8, fVar9, fVar8 ) with fVar9=H,fVar10=Gv already done above
            # then fVar9=I, fVar8=-I; final f(fVar12, fVar9, fVar12, fVar8)
            if self.collide_segment(i, fVar12, I, fVar12, -I):
                hit_any = True
        elif quad == 1:
            fVar8 = -far_y
            fVar12 = far_x
            # uVar7 calls; all return values OR into param_1 flag
            segs = [(A, -E, H, fVar8), (fVar12, -I, B, -Dd), (Gv, fVar8, C, -F)]
            for seg in segs:
                if self.collide_segment(i, *seg):
                    hit_any = True
            # LAB_1005649c: fVar9 = Gv, fVar10 = H; f(H, fVar8, Gv, fVar8)
            if self.collide_segment(i, H, fVar8, Gv, fVar8):
                hit_any = True
            if self.collide_segment(i, fVar12, I, fVar12, -I):
                hit_any = True
        elif quad == 2:
            fVar8 = far_y
            fVar12 = -far_x
            segs = [(-A, E, -H, fVar8), (fVar12, I, -B, Dd), (-Gv, fVar8, -C, F),
                    (-H, fVar8, -Gv, fVar8), (fVar12, -I, fVar12, I)]
            for seg in segs:
                if self.collide_segment(i, *seg):
                    hit_any = True
        else:  # quad==3
            fVar8 = -far_y
            fVar12 = -far_x
            segs = [(-H, fVar8, -A, -E), (-B, -Dd, fVar12, -I), (-C, -F, -Gv, fVar8),
                    (-Gv, fVar8, -H, fVar8)]
            for seg in segs:
                if self.collide_segment(i, *seg):
                    hit_any = True
            fVar9 = -I
            fVar8 = I
            if self.collide_segment(i, fVar12, fVar9, fVar12, fVar8):
                hit_any = True
        return hit_any

    # ---- one integration tick: body of FUN_10055730 ---------------------
    def step(self) -> bool:
        """Advance one tick (1 ms). Returns True if all balls have stopped."""
        any = False
        for i in range(self.n):
            if not self.active[i]:
                continue
            old_vx, old_vy = self.balls[i].vx, self.balls[i].vy
            self.friction_step(i)
            b = self.balls[i]
            avg_vx = f32((old_vx + b.vx) * 0.5)
            avg_vy = f32((old_vy + b.vy) * 0.5)
            b.x = f32(b.x + f32(self.g.dt * avg_vx))
            b.y = f32(b.y + f32(self.g.dt * avg_vy))
            self.collide_cushions(i)
            self.resolve_ball_collisions(i)
        self.tick += 1
        return self.all_stopped()

    def all_stopped(self) -> bool:
        """FUN_10054660: true when every active ball has |vx|,|vy| < 0.01."""
        for i in range(self.n):
            if not self.active[i]:
                continue
            b = self.balls[i]
            if abs(b.vx) >= EPS_SPEED or abs(b.vy) >= EPS_SPEED:
                return False
        for i in range(self.n):
            if not self.active[i]:
                continue
            b = self.balls[i]
            b.vx = b.vy = b.c = b.d = b.w = 0.0
        return True

    def advance_to(self, target_tick: int, max_ticks: int = 200000) -> bool:
        """FUN_10055730 loop. Returns True if balls stopped before target."""
        n = 0
        while self.tick < target_tick and n < max_ticks:
            if self.step():
                return True
            n += 1
        return False

    def advance_ms(self, ms: float, max_ticks: int = 200000) -> bool:
        target = int(ms * TICK_HZ_INV)
        return self.advance_to(target, max_ticks)


# ---------------------------------------------------------------------------
# convenience constructors
# ---------------------------------------------------------------------------
def setup_ball(p: Physics, i: int, x: float, y: float, vx: float = 0.0, vy: float = 0.0,
               w: float = 0.0, c: float = 0.0, d: float = 0.0) -> None:
    b = p.balls[i]
    b.x, b.y, b.vx, b.vy, b.w, b.c, b.d = f32(x), f32(y), f32(vx), f32(vy), f32(w), f32(c), f32(d)
    p.active[i] = True


if __name__ == "__main__":
    # sanity: a ball rolling without spin starts sliding and then rolls
    p = Physics()
    p.active = [False] * p.n
    setup_ball(p, 0, 0.0, 0.0, vx=2.0, vy=0.0)
    start = (p.balls[0].vx, p.balls[0].x)
    for t in range(1, 2001):
        p.step()
        if t in (1, 10, 100, 450, 500, 1000, 2000):
            b = p.balls[0]
            print(f"t={t:4d}ms x={b.x:+.5f} vx={b.vx:.5f} D={b.d:+.4f} w={b.w:+.4f} rolling={b.rolling}")
    print("start", start)
