// Compile as x86 with the local PhysicsOracle world builder. No live process handle.
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;

partial class PhysicsOracle {
    [UnmanagedFunctionPointer(CallingConvention.ThisCall)]
    delegate void Shoot(IntPtr table, float power, float side, float height, float x, float y, int angle);

    public static unsafe void Serve(string dll) {
        using (var sha = SHA256.Create())
        using (var file = File.OpenRead(dll)) {
            string hash = BitConverter.ToString(sha.ComputeHash(file)).Replace("-", "");
            if (hash != "C8B8BC65F5B37A17DAA6A86A2492669A709019D18C7C3696E790BB5EC547416A")
                throw new InvalidDataException("Unknown physics version");
        }
        InitWorld(dll);
        var step = (AdvanceFn)Marshal.GetDelegateForFunctionPointer(new IntPtr(b+0x55730),typeof(AdvanceFn));
        var shoot = (Shoot)Marshal.GetDelegateForFunctionPointer(new IntPtr(b+0x57d30),typeof(Shoot));
        var input = new BinaryReader(Console.OpenStandardInput());
        var output = new BinaryWriter(Console.OpenStandardOutput());
        var buffer = new MemoryStream();
        var writer = new BinaryWriter(buffer);
        var world = new byte[0x2000];
        var physics = new byte[0x800];
        Marshal.Copy((IntPtr)gi,world,0,world.Length);
        Marshal.Copy((IntPtr)q,physics,0,physics.Length);
        int s=q+STATE_B;
        float* x=(float*)(s+4), y=(float*)(s+0x5c);
        float[] lastX=new float[22], lastY=new float[22];
        bool[] active=new bool[22];
        for (;;) {
            int count = input.BaseStream.ReadByte();
            if(count<0) return;
            int interval = (count & 128)==0 ? 4 : 1;
            count &= 127;
            if(count<1 || count>22) throw new InvalidDataException();
            Marshal.Copy(world,0,(IntPtr)gi,world.Length);
            Marshal.Copy(physics,0,(IntPtr)q,physics.Length);
            Array.Clear(active,0,22);
            for(int i=0;i<22;i++) WB(gi+0x24+32*i,0);
            for(int j=0;j<count;j++) {
                int i=input.ReadByte();
                if(i>=22 || active[i]) throw new InvalidDataException();
                active[i]=true;
                lastX[i]=input.ReadSingle(); lastY[i]=input.ReadSingle();
                WF(gi+8+32*i,lastX[i]); WF(gi+12+32*i,lastY[i]);
                WB(gi+0x24+32*i,1);
            }
            if(!active[0]) throw new InvalidDataException();
            float power=input.ReadSingle(), ax=input.ReadSingle(), ay=input.ReadSingle();
            float side=input.ReadSingle(), height=input.ReadSingle();
            int elevation=input.ReadInt32();
            if(power>0) {
                shoot((IntPtr)gi,-power,side,height,ax,ay,elevation);
                for(int j=0;j<0x2dc;j+=4) *(int*)(s+j)=*(int*)(q+0x18+j);
            } else {
                for(int i=0;i<22;i++){x[i]=lastX[i];y[i]=lastY[i];}
                foreach(int k in new int[]{5,6,2,3,4}) WF(s+OFF[k],input.ReadSingle());
            }
            buffer.Position=0;
            foreach(int k in new int[]{5,6,2,3,4}) writer.Write(R(s+OFF[k]));
            int stop=0;
            for(int target=interval;target<=60000;target+=interval) {
                step((IntPtr)q,target,(IntPtr)(&stop));
                int tick=*(int*)s;
                for(int i=0;i<22;i++) {
                    if(!active[i]) continue;
                    bool sunk=*(byte*)(gi+0x24+32*i)==0;
                    if(!sunk && x[i]==lastX[i] && y[i]==lastY[i]) continue;
                    writer.Write((ushort)tick);writer.Write((byte)(sunk?128+i:i));
                    writer.Write(lastX[i]=x[i]);writer.Write(lastY[i]=y[i]);
                    if(sunk) active[i]=false;
                }
                if(stop!=0) break;
            }
            writer.Write(*(int*)s);writer.Write(stop);
            output.Write((int)buffer.Position);
            output.Write(buffer.GetBuffer(),0,(int)buffer.Position);
            output.Flush();
        }
    }
}
class NativeFlight {
    static int Main(string[] args) {
        try { PhysicsOracle.Serve(Path.GetFullPath(args[0])); return 0; }
        catch(Exception ex) { Console.Error.WriteLine(ex); return 1; }
    }
}
