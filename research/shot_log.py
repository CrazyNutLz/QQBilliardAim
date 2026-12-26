"""Shot telemetry. Keep a pre-shot prediction separate from the measured-launch replay."""
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import math
from pathlib import Path
from statistics import median
from uuid import uuid4

from live_trajectory import predict_shot
from taqiu_physics import SNOOKER

MAX = SNOOKER.max_speed


def write_json(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':')), encoding='utf8')
    tmp.replace(path)


def at(path, t):
    j = bisect_right(path, t, key=lambda p:p[0])
    if not j or j == len(path):
        return path[max(0,j-1)][1:]
    a,b = path[j-1], path[j]
    f = (t-a[0])/(b[0]-a[0])
    return a[1]+f*(b[1]-a[1]), a[2]+f*(b[2]-a[2])


def simulate(positions, direction, speed=None, spin=(0.,0.,0.)):
    timeline = {}
    r = predict_shot([dict(index=i,x=x,y=y) for i,x,y in positions], direction, speed,
                     spin=spin, max_ms=60000, sample_every_ms=5, accelerate=True,
                     pocket_mouth=True, timeline=timeline, clamp=speed is not None)
    return dict(paths=timeline, events=r.events, duration=r.duration_ms,
                first_contact=r.first_contact, pocketed=r.pocketed)


def deviation(plan, actual, scale):
    errors = {}
    pockets = {p['ball']:p['time_ms'] for p in plan['pocketed']}
    for i,track in actual.items():
        if i not in plan['paths'] or not track:
            continue
        path = plan['paths'][i]
        samples = []
        for t,x,y in track:
            if i in pockets and t > pockets[i]:
                continue
            px,py = at(path,t)
            samples.append((t,math.hypot((x-px)*scale[0], (y-py)*scale[1])))
        if not samples:
            continue
        peak = max(samples,key=lambda item:item[1])
        errors[i] = dict(peak_px=round(peak[1],3), peak_ms=peak[0],
                         rms_px=round(math.sqrt(sum(e*e for t,e in samples)/len(samples)),3),
                         last_px=round(samples[-1][1],3),
                         first_5px_ms=next((t for t,e in samples if e>=5),None))
    return errors


def calibration(rows):
    # Use uncorrected inputs, chronological holdout and only centre-ball shots.
    rows = rows[-60:]
    result = dict(n=len(rows), gain=1., angle=0.)
    if len(rows)<12:
        return result
    training, test = rows[:len(rows)*2//3], rows[len(rows)*2//3:]
    for key,base,minimum,limit in [('gain',1.,.005,.2),('angle',0.,.04,2.)]:
        value = median(r[key] for r in training)
        if not minimum <= abs(value-base) <= limit:
            continue
        before = [abs(r[key]-base) for r in test]
        after = [abs(r[key]-value) for r in test]
        if median(after)<.7*median(before) and sum(after)<.8*sum(before) and max(after)<=max(before):
            result[key] = value
    return result


def analyse(data):
    frames = data['frames']
    raw_ticks = [f['tick'] for f in frames]
    physics_clock = (all(isinstance(t,int) and 0<=t<=120000 for t in raw_ticks)
                     and raw_ticks[0]<=500 and len(set(raw_ticks))>=2
                     and all(b>=a for a,b in zip(raw_ticks,raw_ticks[1:])))
    actual = {}
    times = []
    for frame in frames:
        t = frame['tick'] if physics_clock else frame['ms']
        times.append(t)
        for i,x,y in frame['balls']:
            track = actual.setdefault(i,[])
            if track and track[-1][0]==t:
                track.pop()
            track.append((t,x,y))
    summary = dict(clock='physics' if physics_clock else 'relative', frames=len(frames),
                   duration_ms=times[-1], max_gap_ms=max([b-a for a,b in zip(times,times[1:])] or [0]),
                   measured_missing=sorted(set(actual)-{i for i,x,y in frames[-1]['balls']}))
    data['summary'] = summary
    plan = data['shot']
    if not plan:
        return None
    scale = data['scale']
    predicted = data.get('native_prediction') or simulate(plan['positions'],plan['direction'],plan['force']*MAX)
    data['prediction'] = predicted
    errors = deviation(predicted,actual,scale)
    summary['errors'] = errors
    initial = {i:(x,y) for i,x,y in plan['positions']}
    summary['first_event'] = next((e for e in predicted['events'] if e['type']!='stop'),None)
    summary['pocket_mismatch'] = sorted(set(summary['measured_missing']) ^
                                        {p['ball'] for p in predicted['pocketed']})
    first = min(((v['first_5px_ms'],i) for i,v in errors.items() if v['first_5px_ms'] is not None),default=None)
    if first:
        t,i = first
        ev = [e for e in predicted['events'] if e['type']!='stop' and e['time_ms']<=t]
        summary['first_error'] = dict(ms=t,ball=i,preceding_event=ev[-1] if ev else None)
    layout = frames[0]['balls'] if physics_clock and times[0]==0 else plan['positions']
    summary['initial_shifts'] = [i for i,x,y in layout if i in initial and math.dist(initial[i],(x,y))>.001]
    initial = {i:(x,y) for i,x,y in layout}
    # Which ball actually began to move first? Simultaneous starts are not ordered.
    starts = {i:t for i,track in actual.items() if i for t in
              [next((t for t,x,y in track if math.dist((x,y),initial.get(i,track[0][1:]))>.001),None)] if t is not None}
    summary['first_movers'] = sorted(i for i,t in starts.items() if t==min(starts.values()))
    a = data.get('launch')
    if not a or not physics_clock or not actual.get(0):
        return None
    vx,vy,c,d,w = a
    speed = math.hypot(vx,vy)
    if not .01<speed<=MAX+.002:
        return None
    replay = data.get("native_replay") or simulate(layout,(vx,vy),spin=(c,d,w))
    delta = deviation(replay,actual,scale)
    # Q updates positions before it increments the tick. Keep original errors
    # and count exact next-tick matches separately, never shift the prediction.
    if replay.get('engine'):
        summary['next_tick_matches'] = sum(
            (x,y)!=tuple(at(replay['paths'][i],t)) and (x,y)==tuple(at(replay['paths'][i],t+1))
            for i,track in actual.items() if i in replay['paths'] for t,x,y in track)
    # Reject stale A snapshots, misaligned clocks and shots already in progress.
    early = [(t,x,y) for t,x,y in actual[0] if 0<t<=200]
    if len(early)<2 or any(math.dist(at(replay['paths'][0],t),(x,y))*max(scale)>2
                           and not (replay.get('engine') and (x,y)==tuple(at(replay['paths'][0],t+1)))
                           for t,x,y in early):
        return None
    data['measured_replay'] = replay
    summary['replay_errors'] = delta
    summary['launch_spin'] = [c,d,w]
    def angle(direction):
        return math.remainder(math.degrees(math.atan2(vy,vx)-math.atan2(*direction[::-1])),360)
    summary.update(speed=speed, speed_error=speed-plan['force']*MAX, angle_error=angle(plan['direction']))
    original = data['raw']
    if (0 in summary['initial_shifts'] or not data['complete'] or not data['release_confirmed'] or not original or
            not .12<=original['force']<=1 or max(abs(c),abs(d),abs(w))>.01 or
            abs(angle(original['direction']))>5 or not data['charging_seen']):
        return None
    gain = speed/(original['force']*MAX)
    if not .65<gain<1.35:
        return None
    return dict(gain=gain,angle=angle(original['direction']))


class ShotLog:
    def note_aim(self, now, sample):
        if not self.aim or now-self.aim[-1][0] >= .02:
            self.aim.append((now,sample))
        else:
            self.aim[-1] = (self.aim[-1][0],sample)

    def __init__(self, directory):
        from collections import deque
        self.aim = deque(maxlen=500)
        self.root = Path(directory)
        self.root.mkdir(parents=True,exist_ok=True)
        self.pool = ThreadPoolExecutor(1,thread_name_prefix='shot-log')
        self.current = self.source = None
        self.status = '等待第一杆'
        self.charging = False
        self.last = None
        self.samples = []
        try:
            self.samples = json.loads((self.root/'calibration_v13.json').read_text(encoding='utf8'))['samples']
            self.model = calibration(self.samples)
        except (OSError,KeyError,TypeError,ValueError):
            self.samples = []
            self.model = calibration([])
        self.locked = None
        self.release = False

    def corrected(self, shot, held, enabled):
        if not held:
            self.locked = None
        if not shot:
            return None
        if held and self.locked:
            return self.locked
        if enabled:
            model = self.model
            a = math.radians(model['angle'])
            x,y = shot.direction
            if shot.params and a:
                _,cx,cy = shot.positions[0]
                u,v,*tip = shot.params
                u,v = u-cx,v-cy
                shot = shot._replace(params=(cx+u*math.cos(a)-v*math.sin(a),
                                             cy+u*math.sin(a)+v*math.cos(a),*tip))
            shot = shot._replace(direction=(x*math.cos(a)-y*math.sin(a),x*math.sin(a)+y*math.cos(a)),
                                 force=min(1.,shot.force*model['gain']))
        if held:
            self.locked = shot
        return shot

    def observe(self, source, snap, pos, raw, shot, moving, held, now, scale):
        if self.source != source:
            self.finish(False)
            self.aim.clear()
            self.source = source
            self.charging = False
        inp = snap.get('input',{})
        frozen = bool(inp.get('power_frozen'))
        if not held:
            self.release = False
        elif frozen and inp.get('power_active') and self.charging:
            self.release = True
        if inp.get('power_active') and not frozen and not moving:
            self.charging = True
        elif not held and not moving:
            self.aim.clear()
            self.charging = False
        if self.current and not held:
            self.finish(True)
        if moving and self.current is None:
            a = snap.get('state_a') or []
            launch = None
            origin = pos if snap.get('tick')==0 and source[1].startswith('Q') else (shot.positions if shot else [])
            if a and origin and origin[0][0]==0:
                b = a[0]
                if math.dist((b['x'],b['y']),origin[0][1:])<.001:
                    values = [b[k] for k in ('vx','vy','c','d','w')]
                    if all(math.isfinite(v) for v in values):
                        launch = values
            self.start = now
            self.current = dict(version=16, id=datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'-'+uuid4().hex[:5],
                source=source, shot=shot._asdict() if shot else None, raw=raw._asdict() if raw else None,
                planned_force=inp.get("planned_force"), release_params=inp.get("release_params"), launch=launch, charging_seen=self.charging, release_confirmed=self.release, meter=inp.get('power_value'),
                game_force=snap.get('g_shot_force') if math.isfinite(snap.get('g_shot_force',0.0)) else None,
                aim_samples=[dict(ms=round((t-now)*1000),**v) for t,v in self.aim],
                scale=scale,frames=[])
            self.aim.clear()
            self.charging = False
        if self.current:
            flags = snap.get('g_balls') or []
            points = [(i,x,y) for i,x,y in pos if i>=len(flags) or flags[i].get('active',True)]
            tick = snap.get('tick') if source[1].startswith('Q') else None
            # Do not include ball respots or the next rack in measured travel.
            if not moving and self.current.get('stopped_tick') is not None:
                return
            if not moving:
                self.current['stopped_tick'] = tick if tick is not None else -1
            else:
                self.current.pop('stopped_tick',None)
            frame = dict(ms=round((now-self.start)*1000),tick=tick,balls=points)
            frames = self.current['frames']
            if not frames or tick is None or tick!=frames[-1]['tick'] or points!=frames[-1]['balls']:
                frames.append(frame)

    def finish(self,complete):
        if self.current:
            data,self.current = self.current,None
            data['complete'] = complete
            self.status = '正在对照本杆'
            self.pool.submit(self.save,data)

    def save(self,data):
        from shot_report import render
        try:
            path = self.root/data['id']
            write_json(path.with_suffix('.json'),data)
            plan = data.get("shot")
            if plan and plan.get("params"):
                try:
                    from native_flight import Engine
                    engine = Engine()
                    try:
                        data["native_prediction"] = engine.run(plan["positions"],plan["force"],plan["params"])
                        frame = data["frames"][0]
                        if data["launch"] and frame["tick"]==0:
                            data["native_replay"] = engine.run(frame["balls"],0,launch=data["launch"])
                    finally:
                        engine.close()
                except Exception as exc:
                    data["native_error"] = str(exc)[:120]
            sample = analyse(data)
            data.pop("native_prediction",None)
            data.pop("native_replay",None)
            data["calibration_sample"] = sample
            write_json(path.with_suffix('.json'),data)
            if sample:
                self.samples = (self.samples+[sample])[-60:]
                self.model = calibration(self.samples)
                write_json(self.root/'calibration_v13.json',dict(samples=self.samples,model=self.model))
            html = render(data)
            path.with_suffix('.html').write_text(html,encoding='utf8')
            (self.root/'latest.html').write_text(html,encoding='utf8')
            self.last = path.with_suffix('.html')
            s = data['summary']
            first = s.get('first_error')
            if s.get("pocket_mismatch"):
                self.status = "上杆进袋不符 " + ",".join(map(str,s["pocket_mismatch"]))
                return
            self.status = (f"上杆 #{first['ball']} 在 {first['ms']}ms 偏差达 5px" if first else
                           '上杆未记录到 ≥5px 偏差' if s.get('errors') else '上杆仅记录实测')
        except Exception as exc:
            self.status = '记录失败 '+str(exc)[:42]
            import traceback
            (self.root/'error.txt').write_text(traceback.format_exc(),encoding='utf8')

    def close(self):
        self.finish(False)
        self.pool.shutdown(wait=True)
