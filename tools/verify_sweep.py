"""Offline verification of the power sweep, filtering and collision-free accelerator."""
import math
import random
import statistics
import time
import live_overlay_app as app
from shot_tracking import Shot, Forecast, AimFilter
from fast_flight import Flight
from live_trajectory import predict_shot
from aim_solver import FAR_X, FAR_Y


def check_filter():
    f = AimFilter()
    anchor = (200, 380)
    f.update(0, anchor, False, 3, 0.)
    for i in range(120):
        p = (200 + i%5-2, 380 + (i*3)%5-2)
        assert f.update(0, p, True, 3, i/60) == anchor
    assert f.update(0, (205,380), True, 3, 2.1) == anchor
    assert f.update(0, (205,380), True, 3, 2.16) == (205,380)
    assert f.update(0, (350,280), True, 3, 2.17) == (350,280)
    assert f.update(0, (351,280), True, 0, 2.18) == (351,280)
    assert f.update(0, (352,280), False, 3, 2.19) == (352,280)


def check_sweep():
    worker = app.TrajectoryWorker()
    forecast = Forecast(worker)
    case = app._demo_fixture()
    pos = tuple((b['index'],b['x'],b['y']) for b in case['balls'])
    def key(force, direction=(1.,0.)):
        return 1,'Q',Shot(pos,direction,force)
    try:
        forecast.update(key(.1), True, time.perf_counter())
        deadline = time.perf_counter()+4
        while worker.latest() is None and time.perf_counter()<deadline:
            time.sleep(.005)
        times = []
        for i in range(60):
            time.sleep(.016)
            r = forecast.update(key(.4+.01*i), True, time.perf_counter())
            if r:
                assert not r[2] and r[1].events[-1]['reason']=='all_stopped'
                times.append(r[3])
        print('Sweep full frames:',len(times),'/60; median simulation ms:',round(statistics.median(times),2))
        assert len(times) >= 30
        assert forecast.update(key(.52, (.8,.6)), True, time.perf_counter()) is None
        final = key(.75, (.8,.6))
        assert forecast.update(final, False, time.perf_counter()) is None
        deadline = time.perf_counter()+2
        while time.perf_counter()<deadline:
            result = forecast.update(final, False, time.perf_counter())
            if result:
                assert result[0] == final and result[1].events[-1]['reason']=='all_stopped'
                return
            time.sleep(.005)
        raise AssertionError('No release result')
    finally:
        worker.close()


def check_trajectories():
    assert Flight.available
    rng=random.Random(492)
    one = [dict(x=0.,y=0.)]
    cases=[(app._demo_fixture()['balls'],(1,0),5.6), (one,(1,0),5.6),
           (one,(0,1),2.), (one,(FAR_X,FAR_Y),3.), ([dict(x=-.7,y=.815)],(1,0),1.)]
    for _ in range(32):
        angle=rng.uniform(-math.pi,math.pi)
        cases.append(([dict(x=-1.,y=.18),dict(x=0.,y=-.013),dict(x=1.,y=.5)],
                      (math.cos(angle),math.sin(angle)),rng.uniform(.1,5.6)))
    for i,(balls,d,v) in enumerate(cases):
        opts = dict(max_ms=60000,sample_every_ms=32,pocket_mouth=True)
        fast=predict_shot(balls,d,v,accelerate=True,**opts)
        slow=predict_shot(balls,d,v,**opts)
        assert fast.events==slow.events and fast.final_positions==slow.final_positions, i
        assert fast.events[-1]['reason']=='all_stopped'
        assert all(path[-1]==fast.final_positions[idx] for idx,path in fast.ball_paths.items())
        if i==1:
            assert fast.duration_ms>4500
        if i in (2,3):
            assert len(fast.pocketed)==1
        if i==4:
            assert not any(e['pocket']=='上中' for e in fast.pocketed)
    print(len(cases),'event and final-position comparisons passed')


if __name__ == '__main__':
    check_filter()
    check_sweep()
    check_trajectories()
