"""Optional acceleration for default snooker geometry. All events stay in Physics.step."""
import ctypes as ct
import math
from pathlib import Path

from taqiu_physics import Physics, f32, MAX_BALLS as N

Double = ct.c_double
Ptr = ct.POINTER(Double)
try:
    _flight = ct.CDLL(str(Path(__file__).with_name('flight.dll'))).flight
    _flight.argtypes = [Ptr, Ptr, ct.c_uint, ct.c_uint, ct.c_int, ct.c_int, Double, Ptr]
    _flight.restype = ct.c_int
except (OSError, AttributeError):
    _flight = None


def _segments():
    # Ask the reference dispatcher for the actual seven segments per quadrant.
    values = []
    def capture(i, x, y, x2, y2):
        dx, dy = f32(x2-x), f32(y2-y)
        size = f32(math.sqrt(f32(dx*dx+dy*dy)))
        values.extend((x, y, f32(dx/size), f32(dy/size), size))
        return False
    physics = Physics()
    physics.collide_segment = capture
    for x,y in ((1.6,.82),(1.6,-.82),(-1.6,.82),(-1.6,-.82)):
        physics.balls[0].x, physics.balls[0].y = x,y
        physics.collide_cushions(0)
    assert len(values) == 4*7*5
    return (Double * len(values))(*values)


SEGMENTS = _segments()
BATCH = 1024


class Flight:
    available = _flight is not None and N == 22

    def __init__(self, interval):
        self.interval = interval
        self.state = (Double * (2*N*7))()
        self.points = (Double * (2*N*(BATCH//interval+1)))()

    def run(self, p, live, awake, remaining, catch2, paths, last_sample, timeline=None):
        buf = self.state
        for i in live:
            b = p.balls[i]
            fields = (b.x,b.y,b.vx,b.vy,b.c,b.d,b.w)
            buf[7*i:7*i+7] = fields
            if i not in awake:
                buf[7*(N+i):7*(N+i+1)] = fields
        steps = _flight(buf, SEGMENTS, sum(1<<i for i in live), sum(1<<i for i in awake),
                        min(remaining,BATCH), self.interval,catch2,self.points)
        if not steps:
            return 0
        for i in awake:
            b = p.balls[i]
            k = 7*(i+(steps%2)*N)
            b.x,b.y,b.vx,b.vy,b.c,b.d,b.w = buf[k:k+7]
            path = paths[i]
            for j in range(steps//self.interval):
                idx = 2*(j*N+i)
                pt = self.points[idx], self.points[idx+1]
                if timeline is not None:
                    timeline[i].append((p.tick + (j+1)*self.interval, *pt))
                if pt != path[-1]:
                    path.append(pt)
            if steps >= self.interval:
                last_sample[i] = p.tick + steps - steps%self.interval
            if timeline is not None and timeline[i][-1][0] != p.tick+steps:
                timeline[i].append((p.tick+steps, b.x, b.y))
        p.tick += steps
        return steps
