"""Immediate centre-ball guide. Only draw unobstructed rays, never predict banks."""
from math import hypot, sqrt, floor

from aim_solver import D, R, FAR_X, FAR_Y, _roll_model
from taqiu_physics import CFG


def _ray(origin, direction, distance, positions, skip):
    x, y = origin
    dx, dy = direction
    for coord, delta, edge in ((x, dx, FAR_X - R), (y, dy, FAR_Y - R)):
        if delta:
            wall = edge if delta > 0 else -edge
            distance = min(distance, max(0., (wall - coord) / delta))
    hit = None
    for i, (bx, by) in positions.items():
        if i in skip:
            continue
        rx, ry = bx - x, by - y
        along = rx * dx + ry * dy
        cross = rx * dy - ry * dx
        if along <= 0 or abs(cross) >= D:
            continue
        t = max(0., along - sqrt(D * D - cross * cross))
        if t < distance:
            distance, hit = t, i
    return (x + dx * distance, y + dy * distance), hit, distance


def _impact(speed, travel):
    # Engine resolves overlap after each 1 ms step. A continuous tangent
    # overestimates the cut angle on fast shots. Invert the two drag phases
    # and advance to the first tick strictly beyond the geometric hit.
    slide_ticks = max(0, int((speed - 1e-6) / .0077))
    slide_dist = .001 * slide_ticks * (speed - .0011 * slide_ticks)
    if travel < slide_dist:
        drag, remaining, v = .0022, travel, speed
    else:
        drag, remaining, v = .000095, travel - slide_dist, speed - .0022 * slide_ticks
    u = sqrt(max(0., v*v - 2000 * drag * remaining))
    tick = floor(2000 * remaining / (v + u)) + 1
    return .001 * tick * (v - drag * tick / 2) - remaining, max(0., v - drag * tick)


def guide(positions, direction, speed):
    """Return cue segment and optional object segment, each in table coordinates."""
    origin = positions[0]
    length = hypot(*direction)
    if not length or speed <= 0:
        return (origin, origin), None
    unit = dx, dy = direction[0] / length, direction[1] / length
    end, hit, travel = _ray(origin, unit, _roll_model(speed)[0], positions, (0,))
    cue = origin, end
    if hit is None:
        return cue, None
    extra, impact_speed = _impact(speed, travel)
    end = end[0] + dx * extra, end[1] + dy * extra
    cue = origin, end
    target = positions[hit]
    nx, ny = target[0] - end[0], target[1] - end[1]
    norm = hypot(nx, ny)
    if not norm:
        return cue, None
    nx, ny = nx / norm, ny / norm
    outgoing = impact_speed * CFG.k_5e4 * max(0., nx * dx + ny * dy)
    stop, _, _ = _ray(target, (nx, ny), _roll_model(outgoing)[0], positions, (0, hit))
    return cue, (target, stop)
