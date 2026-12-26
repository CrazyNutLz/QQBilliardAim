"""Shot lifecycle and isolated, latest-request-only simulation."""
import math
import multiprocessing as mp
import time
from concurrent.futures import CancelledError
from queue import Empty
from typing import NamedTuple

from live_trajectory import predict_shot
from taqiu_physics import SNOOKER, f32


class Shot(NamedTuple):
    positions: tuple
    direction: tuple
    force: float
    params: tuple = ()


def aim_table_point(surface, point):
    """Input uses the 800 x 536 game surface, independently of sprite calibration."""
    left, top, w, h = surface
    x = f32((point[0]-left)*800/w)
    y = f32((point[1]-top)*536/h)
    return f32((x-400)*f32(3.34)/754), f32((218-y)*f32(3.34)/754)


def resolve_respots(positions, rendered):
    """Only replace stale pocket endpoints with a valid, unoccupied resting spot."""
    def pocket(x,y):
        x,y = abs(x),abs(y)
        return ((x < .064 and abs(y-.859488)<.002) or
                (x>1.56 and y>.76 and abs(x+y-2.454224)<.002))
    result = list(positions)
    for j,(i,x,y) in enumerate(result):
        if i > 6 or not pocket(x,y) or i>=len(rendered) or not rendered[i].get('active'):
            continue
        u,v = rendered[i]['x'], rendered[i]['y']
        if (abs(u)<1.67 and abs(v)<.85 and not pocket(u,v) and math.dist((x,y),(u,v))>.01
                and all(k==i or math.dist((u,v),(a,b))>.087 for k,a,b in result)):
            result[j] = (i,u,v)
    return result


def input_point(surface, pixel, inp):
    """Use the fractional aim cached by the client, rejecting stale UI samples."""
    logical = inp.get("logical_aim")
    if not logical or not surface or pixel is None:
        return pixel, False
    left,top,w,h = surface
    game = (left+logical[0]*w/800,top+logical[1]*h/536)
    if math.dist(game,pixel)>6:
        return pixel, False
    return game, True


class AimFilter:
    """Anchor only while charging. Deliberate large moves bypass the filter."""
    def __init__(self):
        self.context = self.anchor = self.since = None

    def update(self, context, point, charging, radius, now, stable=False):
        context = (context, charging if stable else None)
        if context != self.context or not charging or not radius or self.anchor is None:
            self.context, self.anchor, self.since = context, point, None
        elif point is not None:
            distance = math.dist(point, self.anchor)
            if stable or distance <= radius:
                self.since = None
            elif distance >= max(8, radius*2) or (self.since is not None and now-self.since >= .045):
                self.anchor, self.since = point, None
            elif self.since is None:
                self.since = now
        return self.anchor


class Forecast:
    """Pipeline power samples only for an unchanged table and direction."""
    def __init__(self, worker):
        self.worker = worker
        self.key = self.ready = None
        self.submitted = self.completed = 0.

    def update(self, key, sweeping, now):
        if key is None:
            if self.key is not None:
                self.worker.cancel()
                self.key = self.ready = None
            return None
        shot = key[2]
        result = self.worker.latest()
        if result and result[0] == self.key and self.ready is not result:
            self.ready, self.completed = result, now
        # Never reuse a path after changing aim, table, source, or on release.
        same = (self.key is not None and key[:2] == self.key[:2]
                and shot[:2] == self.key[2][:2] and shot.params == self.key[2].params)
        if not (sweeping and same):
            if self.ready and self.ready[0] != key:
                self.ready = None
        pending = self.key is not None and result is None
        wait = sweeping and same and pending and now-self.submitted < .045
        if self.key != key and not wait:
            balls = [dict(index=i, x=x, y=y) for i, x, y in shot.positions]
            self.worker.submit(key, balls, shot.direction, shot.force*SNOOKER.max_speed, immediate=True)
            self.key, self.submitted = key, now
        if self.ready and (self.ready[0] == key or
                           (sweeping and same and now-self.completed <= .045 and self.ready[1])):
            return self.ready
        return None


class ShotHold:
    """Keep pre-shot coordinates until every ball settles, even across a zero-velocity frame."""
    def __init__(self):
        self.source = None
        self.shot = None
        self.held = self.frozen = False
        self.still_since = None
        self.previous = None
        self.saw_motion = False

    def update(self, source, positions, direction, force, moving, frozen, now, params=(), release=None):
        if source != self.source:
            self.__init__()
            self.source = source
        released = frozen and not self.frozen
        self.frozen = frozen
        if not self.held and (moving or (released and self.shot)):
            self.held = True
            self.saw_motion = False
            if self.shot and frozen and force > 0:
                self.shot = self.shot._replace(force=force)
                if release and abs(release[0]-force)<.0001 and self.shot.params:
                    _,x,y,*tip = release
                    _,cx,cy = self.shot.positions[0]
                    dist = math.hypot(x-cx,y-cy)
                    if dist>.015 and math.dist((x,y),self.shot.params[:2])<.08:
                        self.shot = self.shot._replace(direction=((x-cx)/dist,(y-cy)/dist),
                            params=(x,y,*tip),force=release[0])
        if self.held:
            self.saw_motion |= moving or positions != self.previous
            if moving or positions != self.previous:
                self.still_since = None
            elif self.still_since is None:
                self.still_since = now
            elif now - self.still_since >= (.25 if self.saw_motion or not frozen else 1.5):
                self.held = False
                self.still_since = None
        if not self.held:
            self.shot = Shot(positions, direction, force, params) if direction and force > .0005 else None
        self.previous = positions
        return self.shot


def sweep_launch(direction, speed, params):
    """Quick equivalent of the two native cue-tip transforms for a changing meter."""
    if not params or not any(params[2:]):
        return speed,(0.,0.,0.)
    _,_,side,height,angle = params
    dx,dy = direction
    tilt = math.radians(angle)
    factor = speed*5/SNOOKER.r
    horizontal = side*math.sin(tilt) if angle>15 else 0.
    vertical = side*math.cos(tilt) if angle>15 else side
    return speed*math.cos(tilt), (factor*(-dy*height-dx*horizontal),
                                  factor*(dx*height-dy*horizontal),factor*vertical)


def _simulate(requests, results, generation):
    while True:
        request = requests.get()
        if request is None:
            return
        while request is not None:
            serial, token, balls, direction, speed, immediate = request
            if immediate:
                break
            try:
                request = requests.get(timeout=.035)
            except Empty:
                break
        if request is None:
            return

        def obsolete():
            return generation.value != serial
        if obsolete():
            continue
        started = time.perf_counter()
        trajectory = error = None
        try:
            params = getattr(token[2],"params",()) if isinstance(token,tuple) and len(token)==3 else ()
            speed,spin = sweep_launch(direction,speed,params)
            trajectory = predict_shot(balls, direction, speed, spin=spin, max_ms=60000, sample_every_ms=32,
                                      cancelled=obsolete, accelerate=True, pocket_mouth=True)
        except CancelledError:
            continue
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        if not obsolete():
            results.put((serial, token, trajectory, error, (time.perf_counter()-started)*1000, time.time()))


def _native(requests, results, generation):
    from native_flight import Engine, display
    engine = None
    try:
        while True:
            item = requests.get()
            while item is not None:
                try:
                    item = requests.get(timeout=.10)
                except Empty:
                    break
            if item is None:
                return
            serial,token = item
            if serial!=generation.value:
                continue
            shot = token[2]
            start = time.perf_counter()
            try:
                if not engine:
                    engine = Engine()
                traj = display(engine.run(shot.positions,shot.force,shot.params,exact=False))
            except Exception:
                # Fast prediction stays usable on missing/mismatched client builds.
                return
            if generation.value==serial:
                results.put((serial,token,traj,None,(time.perf_counter()-start)*1000,time.time()))
    finally:
        if engine:
            engine.close()


class TrajectoryWorker:
    def __init__(self):
        self._generation = mp.RawValue('I', 0)
        self._requests = mp.Queue()
        self._results = mp.Queue()
        self._latest = None
        self._process = mp.Process(target=_simulate, daemon=True,
                                   args=(self._requests, self._results, self._generation))
        self._process.start()
        self._native_requests = mp.Queue()
        self._native = mp.Process(target=_native, daemon=True,
            args=(self._native_requests, self._results, self._generation))
        self._native.start()

    def cancel(self):
        self._generation.value += 1
        self._latest = None

    def submit(self, token, balls, dirvec, speed, immediate=False):
        self.cancel()
        self._requests.put((self._generation.value, token, balls, dirvec, speed, immediate))
        if isinstance(token,tuple) and len(token)==3 and getattr(token[2],"params",()) and self._native.is_alive():
            self._native_requests.put((self._generation.value, token))

    def latest(self):
        while True:
            try:
                serial, *result = self._results.get_nowait()
            except Empty:
                return self._latest
            if serial == self._generation.value and not (self._latest and getattr(self._latest[1],"native",False)):
                self._latest = result

    def close(self):
        self.cancel()
        self._requests.put(None)
        self._native_requests.put(None)
        self._native.join(.5)
        if self._native.is_alive():
            self._native.terminate()
            self._native.join(.3)
        self._process.join(.3)
        if self._process.is_alive():
            self._process.terminate()
            self._process.join(.3)
        for channel in (self._requests, self._results, self._native_requests):
            channel.cancel_join_thread()
            channel.close()
