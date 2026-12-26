"""Isolated 32-bit simulation of this project's pinned local client build."""
import math
from pathlib import Path
import struct
import subprocess
import sys
import threading

from aim_solver import POCKETS
from live_trajectory import TrajResult
from taqiu_physics import SNOOKER, f32

ROOT = Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[1]
HELPER = Path(getattr(sys, '_MEIPASS', Path(__file__).parent)) / 'NativeFlight.exe'
DLL = ROOT / 'samples/PocketRPG/PocketClient.dll'


def packet(positions, speed, params, launch):
    payload = bytearray([len(positions)])
    for i,x,y in positions:
        payload.extend(struct.pack('<Bff', i,x,y))
    payload.extend(struct.pack('<5fi', 0 if launch else speed, *params))
    if launch:
        payload.extend(struct.pack('<5f', *launch))
    return payload


class Engine:
    def __init__(self):
        self.proc = subprocess.Popen([str(HELPER), str(DLL)], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)

    def close(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(.3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdout.close()

    def run(self, positions, force, params=(0,0,0,0,0), launch=None, exact=True):
        raw = packet(positions, f32(f32(force)*SNOOKER.max_speed), params, launch)
        if exact:
            raw[0] |= 128
        timer = threading.Timer(10, self.proc.kill)
        timer.start()
        try:
            self.proc.stdin.write(raw)
            self.proc.stdin.flush()
            size, = struct.unpack('<I', self.proc.stdout.read(4))
            if not 28 <= size <= 15000000:
                raise ValueError('Invalid native response')
            buf = self.proc.stdout.read(size)
            if len(buf)!=size:
                raise EOFError('Incomplete native response')
        finally:
            timer.cancel()
        return decode(positions,buf,1 if exact else 4)


def decode(positions,buf,interval):
    velocity = struct.unpack_from('<5f',buf)
    duration, stopped = struct.unpack_from('<ii',buf,len(buf)-8)
    if not all(map(math.isfinite,velocity)) or not 0<duration<=60000:
        raise ValueError('Invalid simulation')
    tracks = {i:[(0,x,y)] for i,x,y in positions}
    events,pockets = [],[]
    first = None
    for tick,flag,x,y in struct.iter_unpack('<HBff',memoryview(buf)[20:-8]):
        i=flag&127
        track=tracks[i]
        if not (abs(x)<3 and abs(y)<2 and 0<tick<=duration):
            raise ValueError('Invalid native position')
        if tick-track[-1][0]>interval:
            track.append((tick-interval,*track[-1][1:]))
        if i and first is None:
            first=dict(ball=i,time_ms=tick,cue_point=tracks[0][-1][1:])
            events.append(dict(type='ball',balls=[0,i],time_ms=tick))
        track.append((tick,x,y))
        if flag&128:
            pocket=min(POCKETS,key=lambda p: (p.x-x)**2+(p.y-y)**2)
            pockets.append(dict(ball=i,position=(x,y),pocket=pocket.name,time_ms=tick))
            events.append(dict(type='pocket',**pockets[-1]))
    events.append(dict(type='stop',time_ms=duration,reason='all_stopped' if stopped else 'max_ms'))
    return dict(paths=tracks,duration=duration,first_contact=first,events=events,pocketed=pockets,
                engine='PocketClient', velocity=velocity)


def display(plan):
    paths={}
    for i,track in plan['paths'].items():
        if i and len(track)==1:
            continue
        # Thin straight sections for the overlay, retaining sharp changes.
        points=[track[0][1:]]
        for a,b,c in zip(track,track[1:],track[2:]):
            if (b[0]%32==0 or abs(a[1]+c[1]-2*b[1])+abs(a[2]+c[2]-2*b[2])>.00025):
                points.append(b[1:])
        points.append(track[-1][1:])
        paths[i]=points
    r=TrajResult(paths[0],paths,plan['first_contact'],plan['events'],plan['pocketed'],
                 {i:t[-1][1:] for i,t in plan['paths'].items()},plan['duration'])
    r.native=True
    r.velocity=plan['velocity']
    return r
