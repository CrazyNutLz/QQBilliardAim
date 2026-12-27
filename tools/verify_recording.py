"""Compare the production accelerated trajectory against the offline client oracle."""
import json
import math
from pathlib import Path
import tempfile

from verify_physics import ROOT, load_init, run_native
from shot_log import MAX, analyse, calibration, ShotLog
from shot_report import render
from shot_tracking import Shot


def native_case(label):
    path = ROOT/'docs'/'fixtures'/('audit_'+label+'.txt')
    rows=load_init(path)
    _,x,y,vx,vy,c,d,w=rows[0]
    speed=math.hypot(vx,vy)
    shot=Shot(tuple((i,x,y) for i,x,y,*_ in rows),(vx/speed,vy/speed),min(1.,speed/MAX))
    ticks=list(range(1,8001,16))
    native=run_native(dict(file=path.name,ticks=ticks))
    frames=[dict(tick=t, ms=t-1,balls=[(i,b['x'],b['y']) for i,b in native[t].items()]) for t in ticks]
    data=dict(id='离线 DLL 对照 · '+label,frames=frames,complete=True,shot=shot._asdict(),
              raw=shot._asdict(),launch=[vx,vy,c,d,w],scale=(392.432,392.468),
              charging_seen=False,release_confirmed=False)
    analyse(data)
    summary=data['summary']
    print(label,summary['pocket_mismatch'],max(e['peak_px'] for e in summary['replay_errors'].values()),
          max(e['peak_px'] for e in summary['errors'].values()))
    assert max(e['peak_px'] for e in summary['replay_errors'].values()) < 1.5
    assert not summary['pocket_mismatch']
    return data


def check_recording(data):
    with tempfile.TemporaryDirectory() as tmp:
        rec=ShotLog(tmp)
        shot=Shot(**data['raw'])
        start=shot.positions
        launch=dict(zip(('vx','vy','c','d','w'),data['launch']),x=start[0][1],y=start[0][2])
        snap={'input':dict(power_active=True,power_frozen=False),'state_a':[launch]}
        for n in range(2):
            snap['input']['power_frozen']=False
            rec.observe((1,'Q'),snap,start,shot,shot,False,False,0.,data['scale'])
            snap['input']['power_frozen']=True
            for f in data['frames']:
                snap['tick']=f['tick']
                rec.observe((1,'Q'),snap,f['balls'],shot,shot,True,True,f['ms']/1000,data['scale'])
            rec.observe((1,'Q'),snap,start,shot,shot,False,False,9.,data['scale'])
        rec.close()
        assert len(list(Path(tmp).glob('2*.json')))==2 and rec.last.exists(),rec.status
        assert len(rec.samples)==2
        assert json.loads(rec.last.with_suffix('.json').read_text(encoding='utf8'))['summary']['clock']=='physics'
    consistent=[dict(gain=.93,angle=.3)]*12
    assert calibration(consistent[:11])['gain']==1
    assert calibration(consistent)['gain']==.93 and calibration(consistent)['angle']==.3
    assert calibration(consistent[:8]+[dict(gain=1.,angle=0.)]*4)['gain']==1


if __name__=='__main__':
    (ROOT/'work'/'reports').mkdir(parents=True,exist_ok=True)
    for label in ('break','cut','spin'):
        data=native_case(label)
        if label in ('break','spin'):
            (ROOT/'work'/'reports'/('oracle_'+label+'.html')).write_text(render(data),encoding='utf8')
        if label=='cut':
            check_recording(data)
    print('PASS')
