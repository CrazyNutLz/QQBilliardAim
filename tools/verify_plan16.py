"""Local F8 and wheel test. No input is sent to the game or desktop."""
from unittest.mock import Mock,patch
import ctypes as c
import statistics
import tkinter as tk
import table_input as ti
import enter_charge as sc

def check():
    user=Mock()
    user.GetAsyncKeyState.return_value=0
    user.GetForegroundWindow.return_value=10
    ctx=(10,20,(100,50,1400,938))
    anchor=(601,402)
    hit=Mock(return_value=(30,(600,400),1234))
    keys=set()
    root=tk.Tk()
    root.withdraw()
    root.update()
    with patch.object(sc,'user',user),patch.object(sc,'down',side_effect=keys.__contains__),patch.object(sc,'hit_target',hit),patch.object(sc,'belongs',return_value=True):
        def ready():
            ctl=sc.PlannedCharge()
            ctl.enabled=True
            ctl.arm(ctx,False)
            ctl.aim=anchor
            ctl.percent=50
            user.PostMessageW.reset_mock()
            return ctl
        def sent():
            return [call.args[1] for call in user.PostMessageW.call_args_list]
        ctl=ready()
        inputs=ti.TableInput(ctl)
        try:
            inputs.enable(True)
            assert inputs.mouse and inputs.hot,inputs.error
            keys.add(13)
            ctl.poll()
            assert not sent()
            keys.clear()
            ctl.wheel(-60,False)
            assert ctl.percent==50
            ctl.wheel(-60,False)
            assert ctl.percent==48
            ctl.wheel(120,True)
            assert ctl.percent==49
            ctl.wheel(-12000,False)
            assert ctl.percent==2
            ctl.wheel(12000,False)
            assert ctl.percent==100
            def data(handle,kind,pkt,size,header):
                raw=pkt._obj
                raw.header.kind=0
                raw.buttons=0x400
                raw.delta=-120
                return c.sizeof(raw)
            with patch.object(ti.u,'GetRawInputData',side_effect=data):
                inputs.message(inputs.hwnd,0xff,0,0)
            assert ctl.percent==98
            ctl.percent=50
            ctl.arm(ctx,False)
            ti.u.PostMessageW(ti.w.HWND(inputs.hwnd),0x312,1,0x770000)
            root.update()
            assert ctl.pending
            ctl.poll()
            ctl.request()
            ctl.wheel(120,False)
            assert ctl.percent==50 and sent()==[0x201]
            ctl.arm(ctx,True)
            for force in (1.,.62,.51,.503,.49):
                ctl.meter(force)
            assert sent()==[0x201,0x202]
            assert all(a.args[3]==(501|(352<<16)) for a in user.PostMessageW.call_args_list)
        finally:
            inputs.close()
            root.destroy()
        for reason in ['escape','right','focus','timeout','jump','disabled','stale','outside']:
            ctl=ready()
            ctl.request()
            ctl.poll()
            ctl.arm(ctx,True)
            ctl.meter(1.)
            if reason=='escape': keys.add(27)
            if reason=='right': keys.add(2)
            if reason=='focus': user.GetForegroundWindow.return_value=11
            if reason=='outside': hit.return_value=None
            if reason=='timeout': ctl.started-=5
            if reason=='disabled': ctl.enabled=False
            if reason=='stale': ctl.updated-=1
            if reason=='jump': ctl.meter(.38)
            ctl.poll()
            ctl.meter(.50)
            assert sent()==[0x201,0x204,0x205],(reason,sent())
            keys.clear()
            hit.return_value=(30,(600,400),1234)
            user.GetForegroundWindow.return_value=10
        print('PASS: Win32 hotkey registration, raw wheel, Enter ignored, single release, original anchor and eight cancel cases')
        errors=[]
        samples=[[1.0]*4+[max(.02,1-step*i/10000) for i in range(1,10000//step+1)]
                 for step in (65,80,95,100,110,125,140,155)]
        for seq in samples:
            for pct in range(2,101,2):
                if min(seq)>pct/100:
                    continue
                ctl=ready()
                ctl.percent=pct
                ctl.request()
                ctl.poll()
                ctl.arm(ctx,True)
                for val in seq:
                    ctl.meter(val)
                    if ctl.goal is None:
                        break
                if ctl.last_goal:
                    errors.append(abs(val*100-pct))
        assert errors and max(errors)<=2
        print(len(samples),'synthetic traces,',len(errors),'simulated releases, median/max pp',statistics.median(errors),max(errors))

if __name__=='__main__':
    check()
