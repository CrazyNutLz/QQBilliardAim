"""Foreground-only Enter-to-shot control. No global mouse state is changed."""
import ctypes as c
from ctypes import wintypes as wt
import time

user = c.WinDLL("user32", use_last_error=True)
for name, result, args in (
    ("GetAsyncKeyState", c.c_short, [c.c_int]),
    ("GetForegroundWindow", wt.HWND, []),
    ("WindowFromPoint", wt.HWND, [wt.POINT]),
    ("GetAncestor", wt.HWND, [wt.HWND, wt.UINT]),
    ("GetWindowThreadProcessId", wt.DWORD, [wt.HWND,c.POINTER(wt.DWORD)]),
    ("GetCursorPos", wt.BOOL, [c.POINTER(wt.POINT)]),
    ("GetClientRect", wt.BOOL, [wt.HWND,c.POINTER(wt.RECT)]),
    ("ClientToScreen", wt.BOOL, [wt.HWND,c.POINTER(wt.POINT)]),
    ("IsWindowEnabled", wt.BOOL, [wt.HWND]),
    ("PostMessageW", wt.BOOL, [wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM]),
):
    fn=getattr(user,name)
    fn.restype,fn.argtypes=result,args


def down(key):
    return bool(user.GetAsyncKeyState(key) & 0x8000)


def belongs(hwnd,root,pid):
    owner=wt.DWORD()
    return bool(hwnd and user.GetWindowThreadProcessId(hwnd,c.byref(owner))
                and owner.value==pid and user.GetAncestor(hwnd,2)==root)


class ThreadInfo(c.Structure):
    _fields_ = [("cbSize",wt.DWORD),("flags",wt.DWORD),("active",wt.HWND),
                ("focus",wt.HWND),("capture",wt.HWND),("menu",wt.HWND),
                ("move",wt.HWND),("caret",wt.HWND),("rect",wt.RECT)]


def editing(root):
    info=ThreadInfo()
    info.cbSize=c.sizeof(info)
    thread=user.GetWindowThreadProcessId(root,None)
    if not thread or not user.GetGUIThreadInfo(thread,c.byref(info)):
        return True
    name=c.create_unicode_buffer(128)
    if info.focus:
        user.GetClassNameW(wt.HWND(info.focus),name,len(name))
    return bool((info.caret and info.flags & 1) or info.menu or "edit" in name.value.lower())


def hit_target(root,pid,surface):
    pt=wt.POINT()
    if not user.GetCursorPos(c.byref(pt)):
        return None
    left,top,w,h=surface
    x,y=pt.x-left,pt.y-top
    # Exclude rails, controls, chat and the spin dial.
    if not (.03*w<x<.97*w and .036*h<y<.78*h):
        return None
    hwnd=user.WindowFromPoint(pt)
    rect,origin=wt.RECT(),wt.POINT()
    if (not belongs(hwnd,root,pid) or not user.IsWindowEnabled(hwnd)
            or not user.GetClientRect(hwnd,c.byref(rect))
            or not user.ClientToScreen(hwnd,c.byref(origin))
            or (origin.x,origin.y,rect.right,rect.bottom)!=surface):
        return None
    return hwnd,(pt.x,pt.y),x|(y<<16)


VK_RETURN = 0x0D


class EnterCharge:
    def __init__(self):
        self.context=None
        self.target=None
        self.previous=down(VK_RETURN)
        self.anchor=None
        self.until=0.
        self.updated=0.
        self.error=''

    def arm(self,context,charging):
        self.context=context
        self.charging=charging
        self.updated=time.monotonic()

    def stop(self):
        self.context=None
        self.cancel()

    def cancel(self):
        if self.target:
            root,pid,_,hwnd,point=self.target
            # Use the game's cancel action. Never send a shot to another window.
            if belongs(hwnd,root,pid):
                user.PostMessageW(hwnd,0x204,2,point)
                user.PostMessageW(hwnd,0x205,0,point)
        self.target=self.anchor=None
        self.until=0.

    def poll(self):
        pressed=down(VK_RETURN)
        rising=pressed and not self.previous
        self.previous=pressed
        now=time.monotonic()
        if not self.target and now>=self.until:
            self.anchor=None
        if not self.target and not rising:
            return
        ctx=self.context
        if (not ctx or now-self.updated>.18 or user.GetForegroundWindow()!=ctx[0]
                or any(down(k) for k in (1,2,0x1b,0x10,0x11,0x12,0x5b,0x5c))):
            self.cancel()
            return
        hit=hit_target(*ctx)
        if self.target:
            root,pid,surface,hwnd,point=self.target
            if ctx!=(root,pid,surface) or not hit or hit[0]!=hwnd:
                self.cancel()
            elif not pressed:
                if not user.PostMessageW(hwnd,0x202,0,point):
                    self.error='松开失败，请右键取消'
                    self.cancel()
                    return
                self.target=None
                self.until=now+.2
            return
        if not hit or self.charging or self.anchor or editing(ctx[0]):
            return
        hwnd,anchor,point=hit
        if user.PostMessageW(hwnd,0x201,1,point):
            self.target=(*ctx,hwnd,point)
            self.anchor=anchor
            self.error=''
        else:
            self.error='游戏窗口未接收回车操作'


class PlannedCharge(EnterCharge):
    """Fire one shot on the first downward crossing of the selected meter value."""
    def __init__(self):
        super().__init__()
        self.manual=False
        self.enabled=False
        self.goal=None
        self.percent=100
        self.maximum=100
        self.remainder=0
        self.pending=None
        self.last_goal=None
        self.aim=None
        self.charging=False
        self.saw_meter=False

    def cancel(self):
        super().cancel()
        self.goal=self.pending=None
        self.saw_meter=False
        self.last_goal=None

    def available(self):
        ctx=self.context
        if (not self.enabled or not ctx or time.monotonic()-self.updated>.18
                or user.GetForegroundWindow()!=ctx[0] or self.charging or self.target
                or self.anchor or self.pending or any(down(k) for k in (1,2,27,17,18,91,92))):
            return None
        return hit_target(*ctx)

    def wheel(self,delta,fine):
        if not self.available():
            return
        self.remainder+=delta
        steps=int(self.remainder/120)
        self.remainder-=steps*120
        self.percent=max(2,min(self.maximum,self.percent+steps*(1 if fine else 2)))
        self.error=''

    def request(self):
        hit=self.available()
        if not hit or down(16):
            return
        if not self.aim or any(abs(a-b)>2 for a,b in zip(self.aim,hit[1])):
            self.error='请先稳住瞄点，再按 F8'
            return
        left,top,_,_=self.context[2]
        x,y=map(round,self.aim)
        point=(x-left)|((y-top)<<16)
        self.pending=(self.context,(hit[0],(x,y),point),self.percent,time.monotonic())

    def poll(self):
        now=time.monotonic()
        if self.pending:
            ctx,hit,pct,start=self.pending
            self.pending=None
            current=self.available()
            if ctx!=self.context or not current or hit[0]!=current[0] or now-start>.18:
                return
            hwnd,anchor,point=hit
            if not user.PostMessageW(hwnd,0x201,1,point):
                self.error='游戏未接收蓄力操作'
                return
            self.target=(*ctx,hwnd,point)
            self.anchor=anchor
            self.goal=pct/100
            self.started=now
            self.saw_meter=False
            self.last_goal=None
            self.error=''
        if self.goal is not None:
            if not self.valid(now):
                self.cancel()
            elif now-self.started>(4.6 if self.saw_meter else .85):
                self.error='力度计超时，已取消'
                self.cancel()
            return
        if self.manual or self.target:
            super().poll()
        else:
            self.previous=down(VK_RETURN)
            if now>=self.until:
                self.anchor=None

    def valid(self,now):
        if (not self.enabled or not self.context or self.context!=self.target[:3]
                or now-self.updated>.18 or user.GetForegroundWindow()!=self.context[0]
                or any(down(k) for k in (1,2,27,17,18,91,92))):
            return False
        hit=hit_target(*self.context)
        return bool(hit and hit[0]==self.target[3])

    def meter(self,force):
        if self.goal is None:
            return
        now=time.monotonic()
        if not self.valid(now) or now-self.started>4.6 or self.goal>self.maximum/100:
            self.cancel()
            return
        if not self.charging:
            if self.saw_meter:
                self.cancel()
            return
        if not self.saw_meter and force<self.maximum/100-.03:
            return
        self.saw_meter=True
        # The client normally moves by about one percentage point per update.
        if force>self.goal+.005:
            return
        if force<self.goal-.02:
            self.error='力度跳过目标，已取消'
            self.cancel()
            return
        _,_,_,hwnd,point=self.target
        if not user.PostMessageW(hwnd,0x202,0,point):
            self.error='松开失败，请右键取消'
            self.cancel()
            return
        self.last_goal=self.goal
        self.target=self.goal=None
        self.until=now+.35
        self.saw_meter=False
