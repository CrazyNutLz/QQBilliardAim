"""Offline Windows regression test. Keep the layered window off-screen."""
import statistics
import tempfile
from pathlib import Path
import time
from types import SimpleNamespace
from unittest.mock import patch

import live_overlay_app as app


def main():
    hold = app.ShotHold()
    start = ((0,-1.,0.), (1,0.,0.))
    end = ((0,-.2,0.), (1,1.,0.))
    hold.update(1, start, (1.,0.), .7, False, False, 0.)
    release = hold.update(1, start, (0.,1.), .69, False, True, .01)
    assert release.direction == (1.,0.) and release.force == .69
    assert hold.update(1, end, None, 0., True, True, .03) == release
    for t, moving in ((.05, False), (.20, False), (.22, True), (.23, False), (.46, False)):
        assert hold.update(1, end, (0.,1.), .3, moving, False, t) == release
        assert hold.held
    assert hold.update(1, end, (0.,1.), .3, False, False, .50).positions == end
    assert not hold.held
    assert hold.update(2, start, None, .5, True, True, .51) is None

    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    args = SimpleNamespace(interval=80, no_overlay=False, source='auto', pid=1, flip_dir=False,
                           fixture=None, auto_close=0)
    tmp = tempfile.TemporaryDirectory()
    with patch.object(app, "APP_DIR", Path(tmp.name)):
        ui = app.App(root, args)
    ui._save_live = lambda *args: None
    rect = (1,-5000,-5000,1400,1050)
    case = app._demo_fixture()
    pos = tuple((b['index'], b['x'], b['y']) for b in case['balls'])
    now = [0]
    frames = []
    draw = ui.overlay.draw
    def record(*args, **kw):
        t = time.perf_counter()
        draw(*args, **kw)
        frames.append((now[0], kw['shot'], kw['moving'], kw['traj'], (time.perf_counter()-t)*1000))
    ui.overlay.draw = record
    def read():
        n = now[0]
        # Cue stops before another ball, then one spurious all-zero frame.
        state = [{'vx':0.,'vy':0.} for _ in pos]
        if 8 <= n < 66 and n != 43:
            state[0 if n < 25 else 1]['vx'] = .0105
        layout = list(pos)
        layout[0] = (0,pos[0][1]+max(0,min(n,25)-7)*.02,0.)
        layout[1] = (1,pos[1][1]+max(0,min(n,65)-24)*.001,pos[1][2])
        inp = dict(power_active=True, power_frozen=n>=8, force01=.1+n*.08, power_value=-56.14)
        now[0] += 1
        return dict(pid=1, input=inp, state_b=state),layout,'Q'
    ui.read_live = read
    def cursor():
        return (-4400 + (now[0]-1)%3,-4500) if now[0] < 9 else (-4600, -4700+now[0])
    def check_done():
        if now[0] >= 100:
            ui.on_close()
        else:
            root.after(10, check_done)
    with patch.object(app,'game_window_rect',return_value=rect), patch.object(app,'find_game_windows',return_value=[rect]), patch.object(app,'playfield',return_value=rect[1:]), patch.object(app,'cursor_screen_pos',cursor):
        root.after(10,check_done)
        root.after(6000,ui.on_close)
        root.mainloop()
    held = [f for f in frames if 9 <= f[0] <= 70]
    preview = [f[1] for f in frames if f[0]<9]
    assert len(preview)==8 and all(p.direction==preview[0].direction for p in preview)
    assert all(abs(p.force-(.1+n*.08))<1e-6 for n,p in enumerate(preview))
    assert held and all(f[2] and f[1]==held[0][1] for f in held)
    assert abs(held[0][1].force-.62)<1e-6 and held[0][1].direction != preview[0].direction
    assert held[-1][3] is not None and held[-1][3].cue_path[0][0] < -1.2
    assert not frames[-1][2] and frames[-1][1] != frames[0][1]
    timings = sorted(x[4] for x in held)
    assert (Path(tmp.name)/"work/shots_log/latest.html").exists()
    import json
    saved=json.loads(next((Path(tmp.name)/"work/shots_log").glob("2*.json")).read_text(encoding="utf8"))
    assert saved["prediction"]["paths"] and saved["aim_samples"]
    tmp.cleanup()
    print('PASS: retained shot, completed forecast, slow object, zero frame, re-aim')
    print('22 balls, held overlay redraws:',len(held),'median/p95 ms:',round(statistics.median(timings),2),round(timings[int(len(timings)*.95)],2))


if __name__ == '__main__':
    main()
