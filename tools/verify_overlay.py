"""Windows offline regression checks for live_overlay_app and instant_guide."""
import math
import time
from concurrent.futures import CancelledError
from statistics import median

import live_overlay_app as app
from instant_guide import guide
from aim_solver import D, FAR_X, R
from live_trajectory import predict_shot


def main():
    overlay = app.NativeOverlay()
    for size in ((1400, 1050), (1000, 750), (1280, 720)):
        overlay.rect = (0, -1200, 78, *size)
        for pt in ((1.2, -.45), (-1.5, .71), (0, 0)):
            assert math.dist(pt, overlay.screen_to_norm(*overlay.map_xy(*pt))) < 1e-12
    # Screenshot reconstruction. Cue and dotted line in client pixels,
    # with a representative logical cursor consistent with the old 138.8 deg.
    rect = overlay.rect = (1, 1032, 246, 1400, 1050)
    surface = (1032, 292, 1400, 938)
    raw = dict(mouse_raw_x=198, mouse_raw_y=317)
    cue_xy = overlay.screen_to_norm(1032+572, 246+644)
    def direction(point):
        x, y = overlay.screen_to_norm(*point)
        return math.degrees(math.atan2(y-cue_xy[1], x-cue_xy[0]))
    old = direction((1032+198, 246+317))
    point, source = app.aim_cursor(rect, surface, (1032+347, 246+600), raw)
    assert source == "physical" and point == (1379, 846)
    fallback, source = app.aim_cursor(rect, surface, (50, 80), raw)
    assert source == "scaled_game"
    assert abs(old-138.8) < .1 and abs(direction(point)-169) < .3
    assert abs(direction(fallback)-169) < .3
    assert app.aim_cursor(rect, None, None, raw)[0] is None
    print("Reconstructed screenshot angles", old, direction(point), direction(fallback))
    # Captured simultaneous physical and logical cursor sample.
    raw = dict(mouse_raw_x=410, mouse_raw_y=236)
    measured = (1032+718, 246+464)
    previous = (rect, 410, 236, measured)
    check, src = app.aim_cursor(rect, surface, (0, 0), raw, previous)
    assert check == measured and src == "last_physical"
    assert app.aim_cursor(rect, surface, None, raw, (rect, 411, 236, measured))[1] == "scaled_game"
    layout = {0: (-1., 0.), 1: (.4, 0.), 2: (0., 0.), 3: (-1.2, 0.)}
    cue, target = guide(layout, (1., 0.), 2.)
    assert target[0] == layout[2] and abs(target[1][0] - (.4 - D)) < 1e-6
    assert guide(layout, (1., 0.), .1)[1] is None
    assert guide({0:(0., 0.)}, (1., 0.), 5.)[0][-1] == (FAR_X - R, 0.)
    errors = []
    angles = []
    for speed in (1., 1.5, 3., 5.6):
        for y in (0., .023, -.051, .072, -.088):
            pos = {0: (-1., 0.), 1: (0., y)}
            balls = [dict(index=i, x=x, y=y) for i, (x, y) in pos.items()]
            cue, target = guide(pos, (1., 0.), speed)
            fc = predict_shot(balls, (1., 0.), speed, max_ms=1500).first_contact
            assert fc and fc['ball'] == 1 and target
            errors.append(math.dist(fc['cue_point'], cue[-1]) * app.CAL_SX)
            def angle(a, b):
                return math.atan2(b[1]-a[1], b[0]-a[0])
            angles.append(abs(math.degrees(angle(*target) - angle(fc['cue_point'], fc['target_point']))))
    print('20 shots, median/max px and degrees:', median(errors), max(errors), median(angles), max(angles))
    assert max(errors) < 2.3 and max(angles) < 4
    try:
        predict_shot(balls, (1, 0), 2., cancelled=lambda: True)
    except CancelledError:
        pass
    else:
        raise AssertionError('cancel ignored')
    worker = app.TrajectoryWorker()
    for i in range(40):
        worker.submit(i, balls, (1., i/100), 5.)
    worker.submit(40, balls, (-1., 0.), 1.)
    deadline = time.monotonic() + 3
    while not worker.latest() and time.monotonic() < deadline:
        time.sleep(.01)
    token, result, err, *_ = worker.latest()
    assert token == 40 and not err and result.cue_path[1][0] < -1.
    worker.close()
    print('PASS')


if __name__ == '__main__':
    main()
