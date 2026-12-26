using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

// Native x86 oracle: loads the real PocketClient.dll, builds Q/G objects by hand,
// injects arbitrary ball states into Q's live state buffer and calls the original
// physics advance function FUN_10055730 (RVA 0x55730 / vtable slot +4).
partial class PhysicsOracle
{
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Ansi)]
    static extern IntPtr LoadLibraryA(string path);

    [UnmanagedFunctionPointer(CallingConvention.ThisCall)]
    delegate IntPtr CtorQ(IntPtr self);
    [UnmanagedFunctionPointer(CallingConvention.ThisCall)]
    delegate void SetTableType(IntPtr self, int type);
    [UnmanagedFunctionPointer(CallingConvention.ThisCall)]
    delegate IntPtr AdvanceFn(IntPtr self, int targetTicks, IntPtr outFlag);
    [UnmanagedFunctionPointer(CallingConvention.ThisCall)]
    delegate void FrictionFn(IntPtr self, float stateBits, float idxBits);

    static int R(int a) { return Marshal.ReadInt32(new IntPtr(a)); }
    static byte RB(int a) { return Marshal.ReadByte(new IntPtr(a)); }
    static void WB(int a, byte v) { Marshal.WriteByte(new IntPtr(a), v); }
    static float RF(int a) { return BitConverter.ToSingle(BitConverter.GetBytes(R(a)), 0); }
    static void W(int a, int v) { Marshal.WriteInt32(new IntPtr(a), v); }
    static void WF(int a, float v) { W(a, BitConverter.ToInt32(BitConverter.GetBytes(v), 0)); }
    static void P(string s) { Console.WriteLine(s); Console.Out.Flush(); }

    const int STATE_B = 0x2f4;
    static int[] OFF = { 0x004, 0x05c, 0x0b4, 0x10c, 0x164, 0x1bc, 0x214 };
    // per-ball offsets for x,y,c,d,w,vx,vy

    static int b, q, gi;

    static void InitWorld(string dll = null)
    {
        if (dll == null) dll = Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, @"..\..\samples\PocketRPG\PocketClient.dll"));
        Environment.CurrentDirectory = Path.GetDirectoryName(dll);
        IntPtr h = LoadLibraryA(dll);
        if (h == IntPtr.Zero) { P("LoadLibrary failed " + Marshal.GetLastWin32Error()); Environment.Exit(1); }
        b = h.ToInt32();
        IntPtr gm = Marshal.AllocHGlobal(0x2000);
        IntPtr qm = Marshal.AllocHGlobal(0x800);
        IntPtr hm = Marshal.AllocHGlobal(0x40);
        IntPtr sm = Marshal.AllocHGlobal(0x40);
        Marshal.Copy(new byte[0x2000], 0, gm, 0x2000);
        Marshal.Copy(new byte[0x800], 0, qm, 0x800);
        Marshal.Copy(new byte[0x40], 0, hm, 0x40);
        Marshal.Copy(new byte[0x40], 0, sm, 0x40);
        gi = gm.ToInt32(); q = qm.ToInt32();
        CtorQ cq = (CtorQ)Marshal.GetDelegateForFunctionPointer(new IntPtr(b + 0x5a5c0), typeof(CtorQ));
        cq(qm);
        W(b + 0xda51c, hm.ToInt32());
        W(hm.ToInt32() + 4, q);
        W(b + 0xda480, gi);
        W(gi, b + 0xbf7b4);
        W(gi + 0x2cc, hm.ToInt32());
        W(b + 0xda4d4, sm.ToInt32());
        SetTableType sett = (SetTableType)Marshal.GetDelegateForFunctionPointer(new IntPtr(b + 0x56cd0), typeof(SetTableType));
        sett(gm, 0x10);
        IntPtr rm = Marshal.AllocHGlobal(0x200);
        Marshal.Copy(new byte[0x200], 0, rm, 0x200);
        CtorQ cr = (CtorQ)Marshal.GetDelegateForFunctionPointer(new IntPtr(b + 0x58af0), typeof(CtorQ));
        cr(rm);   // recorder/rules manager R (global 0x100da4f8)
    }

    static void DumpStateB(string tag, bool all)
    {
        int s = q + STATE_B;
        P("STATE " + tag + " tick=" + R(s));
        for (int i = 0; i < 22; i++)
        {
            if (!all && RB(gi + 0x24 + i * 0x20) == 0) continue;
            float x = RF(s + OFF[0] + 4 * i), y = RF(s + OFF[1] + 4 * i);
            float c = RF(s + OFF[2] + 4 * i), d = RF(s + OFF[3] + 4 * i), w = RF(s + OFF[4] + 4 * i);
            float vx = RF(s + OFF[5] + 4 * i), vy = RF(s + OFF[6] + 4 * i);
            byte roll = RB(s + 0x26c + i);
            float ang = RF(s + 0x284 + 4 * i);
            P(String.Format(CultureInfo.InvariantCulture,
                "BALL {0} x={1:R} y={2:R} c={3:R} d={4:R} w={5:R} vx={6:R} vy={7:R} roll={8} ang={9:R}",
                i, x, y, c, d, w, vx, vy, roll, ang));
        }
    }

    static int Main(string[] args)
    {
        if (args.Length < 2) { P("usage: PhysicsOracle initfile ticks..."); return 2; }
        string initPath = Path.GetFullPath(args[0]);   // InitWorld changes the current directory
        InitWorld();
        // default deactivate all, then init file lines: idx x y vx vy c d w active
        for (int i = 0; i < 22; i++) WB(gi + 0x24 + i * 0x20, 0);
        foreach (string raw in File.ReadAllLines(initPath))
        {
            string line = raw.Trim();
            if (line.Length == 0 || line.StartsWith("#")) continue;
            string[] t = line.Split(new[] { ' ', '\t' }, StringSplitOptions.RemoveEmptyEntries);
            int idx = int.Parse(t[0], CultureInfo.InvariantCulture);
            float x = float.Parse(t[1], CultureInfo.InvariantCulture), y = float.Parse(t[2], CultureInfo.InvariantCulture);
            float vx = float.Parse(t[3], CultureInfo.InvariantCulture), vy = float.Parse(t[4], CultureInfo.InvariantCulture);
            float c = t.Length > 5 ? float.Parse(t[5], CultureInfo.InvariantCulture) : 0f;
            float d = t.Length > 6 ? float.Parse(t[6], CultureInfo.InvariantCulture) : 0f;
            float w = t.Length > 7 ? float.Parse(t[7], CultureInfo.InvariantCulture) : 0f;
            int act = t.Length > 8 ? int.Parse(t[8], CultureInfo.InvariantCulture) : 1;
            int s = q + STATE_B;
            WF(s + OFF[0] + 4 * idx, x); WF(s + OFF[1] + 4 * idx, y);
            WF(s + OFF[5] + 4 * idx, vx); WF(s + OFF[6] + 4 * idx, vy);
            WF(s + OFF[2] + 4 * idx, c); WF(s + OFF[3] + 4 * idx, d); WF(s + OFF[4] + 4 * idx, w);
            WB(gi + 0x24 + idx * 0x20, (byte)(act != 0 ? 1 : 0));
        }
        IntPtr flag = Marshal.AllocHGlobal(8);
        AdvanceFn adv = (AdvanceFn)Marshal.GetDelegateForFunctionPointer(new IntPtr(b + 0x55730), typeof(AdvanceFn));
        {
            var sb = new StringBuilder();
            for (int i = 0; i < 22; i++) sb.Append(RB(gi + 0x24 + i * 0x20));
            P("ACTIVE_FLAGS=" + sb.ToString() + " Gptr=0x" + R(b + 0xda480).ToString("X8") + " expected=0x" + gi.ToString("X8") + " R=0x" + R(b + 0xda4f8).ToString("X8") + " S=0x" + R(b + 0xda4d4).ToString("X8"));
        }
        DumpStateB("initial", true);
        P(String.Format(CultureInfo.InvariantCulture, "GLOBALS da41c={0:R} da400={1:R} da44c={2:R} da450={3:R} da454={4:R} ce740={5:R} ce7ec={6:R} ce7f0={7:R}",
            RF(b + 0xda41c), RF(b + 0xda400), RF(b + 0xda44c), RF(b + 0xda450), RF(b + 0xda454), RF(b + 0xce740), RF(b + 0xce7ec), RF(b + 0xce7f0)));
        if (Environment.GetEnvironmentVariable("ORACLE_FRICTION") == "1")
        {
            int s = q + STATE_B;
            FrictionFn fr = (FrictionFn)Marshal.GetDelegateForFunctionPointer(new IntPtr(b + 0x54fb0), typeof(FrictionFn));
            float sp = BitConverter.ToSingle(BitConverter.GetBytes(s), 0);
            float ip = BitConverter.ToSingle(BitConverter.GetBytes(0), 0);
            P("calling friction directly...");
            fr(new IntPtr(q), sp, ip);
            DumpStateB("after-friction", false);
            return 0;
        }
        for (int ai = 1; ai < args.Length; ai++)
        {
            string ts = args[ai];
            int tick = int.Parse(ts, CultureInfo.InvariantCulture);
            W(flag.ToInt32(), 0);
            adv(new IntPtr(q), tick, flag);
            DumpStateB("tick=" + tick + " stoppedFlag=" + R(flag.ToInt32()), false);
        }
        return 0;
    }
}
