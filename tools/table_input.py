"""Table-scoped F8 hotkey and raw vertical wheel deltas on our own Win32 window."""
import ctypes as c
from ctypes import wintypes as w
from enter_charge import down

u=c.WinDLL('user32',use_last_error=True)
LRESULT=c.c_ssize_t
PROC=c.WINFUNCTYPE(LRESULT,w.HWND,w.UINT,w.WPARAM,w.LPARAM)
class Device(c.Structure):
    _fields_=[('page',w.USHORT),('usage',w.USHORT),('flags',w.DWORD),('target',w.HWND)]

class Header(c.Structure):
    _fields_=[('kind',w.DWORD),('size',w.DWORD),('device',w.HANDLE),('param',w.WPARAM)]

class Mouse(c.Structure):
    _fields_=[('header',Header),('flags',w.USHORT),('pad',w.USHORT),
              ('buttons',w.USHORT),('delta',c.c_short),('raw',w.DWORD),
              ('x',w.LONG),('y',w.LONG),('extra',w.DWORD)]

for name,result,args in (
    ('CreateWindowExW',w.HWND,[w.DWORD,w.LPCWSTR,w.LPCWSTR,w.DWORD,c.c_int,c.c_int,c.c_int,c.c_int,w.HWND,w.HMENU,w.HINSTANCE,c.c_void_p]),
    ('SetWindowLongPtrW',LRESULT,[w.HWND,c.c_int,LRESULT]),
    ('CallWindowProcW',LRESULT,[LRESULT,w.HWND,w.UINT,w.WPARAM,w.LPARAM]),
    ('RegisterHotKey',w.BOOL,[w.HWND,c.c_int,w.UINT,w.UINT]),
    ('UnregisterHotKey',w.BOOL,[w.HWND,c.c_int]),
    ('RegisterRawInputDevices',w.BOOL,[c.POINTER(Device),w.UINT,w.UINT]),
    ('GetRawInputData',w.UINT,[w.HANDLE,w.UINT,c.c_void_p,c.POINTER(w.UINT),w.UINT]),
    ('DestroyWindow',w.BOOL,[w.HWND]),
):
    fn=getattr(u,name)
    fn.argtypes,fn.restype=args,result


class TableInput:
    def __init__(self,control):
        self.control=control
        self.enabled=self.hot=self.mouse=False
        self.error=''
        self.callback=PROC(self.message)
        self.hwnd=u.CreateWindowExW(0,'STATIC','TableInput',0,0,0,0,0,w.HWND(-3),None,None,None)
        if not self.hwnd:
            raise c.WinError(c.get_last_error())
        self.old=u.SetWindowLongPtrW(self.hwnd,-4,c.cast(self.callback,c.c_void_p).value)
        if not self.old:
            u.DestroyWindow(self.hwnd)
            raise c.WinError(c.get_last_error())

    def enable(self,enabled):
        if enabled==self.enabled:
            return
        self.enabled=enabled
        self.error=''
        if enabled:
            self.hot=bool(u.RegisterHotKey(self.hwnd,1,0x4000,0x77)) # MOD_NOREPEAT, VK_F8
            device=Device(1,2,0x100,self.hwnd)
            self.mouse=bool(u.RegisterRawInputDevices(c.byref(device),1,c.sizeof(device)))
            if not self.hot:
                self.error='F8 已被占用'
            if not self.mouse:
                self.error+=' 滚轮不可用，请用滑块'
        else:
            if self.hot:
                u.UnregisterHotKey(self.hwnd,1)
            if self.mouse:
                device=Device(1,2,1,None)
                u.RegisterRawInputDevices(c.byref(device),1,c.sizeof(device))
            self.hot=self.mouse=False

    def message(self,hwnd,msg,wp,lp):
        if self.enabled and msg==0x312 and wp==1 and self.hot:
            self.control.request()
            return 0
        if self.enabled and msg==0xff and self.mouse:
            packet=Mouse()
            size=w.UINT(c.sizeof(packet))
            n=u.GetRawInputData(lp,0x10000003,c.byref(packet),c.byref(size),c.sizeof(Header))
            if n==c.sizeof(packet) and packet.header.kind==0 and packet.buttons & 0x400:
                self.control.wheel(packet.delta,down(0x10))
        return u.CallWindowProcW(self.old,hwnd,msg,wp,lp)

    def close(self):
        self.enable(False)
        if self.hwnd:
            u.SetWindowLongPtrW(self.hwnd,-4,self.old)
            u.DestroyWindow(self.hwnd)
            self.hwnd=None
