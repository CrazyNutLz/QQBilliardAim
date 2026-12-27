# QQ 桌Q（2D 桌球）输入 / 瞄准 / 力度逆向子报告

- 日期：2026-12-24
- 样本：`samples/PocketRPG/PocketClient.dll`（ImageBase `0x10000000`，以下若写 RVA，则运行时地址 = 模块基址 + RVA）
- 上游：`samples/PocketRPG/PocketRPG.exe`

- 方法：用 Ghidra 12.2 对照调用点、常量读写与界面事件，再用合成球位验证转换公式。文中 `FUN_` 和 `DAT_` 为静态分析标签。原始工程与反编译文本未随仓库分发。
- 阅读顺序：[研究路线](README.md) → 本文 → [物理方程](physics.md) → [验证手册](validation.md)。

---

## 0. 给外部工具的直接结论

### 0.1 最确定的实时字段：力度计对象 `DAT_100d7f58`

**这是本次最明确、最值得先接的实时力度源。** 它不是物理对象，而是 `PocketClient.dll` 里一个约 `0x2c` 字节的**指针表+当前值对象**，由 `FUN_10027b40(ptr)` 构造并把指针写入全局槽 `0x100d7f58`（RVA `0xD7F58`）。旧版 `FUN_10027b30()` 仅 6 字节，就是 `return DAT_100d7f58;`，其调用者有 54 处左右，覆盖开球、取消、渲染、回放、训练 UI，说明是实时共享状态。

运行时读取链（32 位进程、只读内存即可）：

```text
PocketClient 基址 (base)
  powerObj = *(uint32_t*)(base + 0x0D7F58)        // 全局槽，不是对象内偏移
  若 powerObj == 0：尚未创建/已析构
  active   = *(uint8_t*) (powerObj + 0x04)        // 力度计是否正在运行/可选力
  value    = *(float*)   (powerObj + 0x0C)        // 当前扫动值；不是像素距离
  frozen   = *(uint8_t*) (powerObj + 0x20)        // 松手锁定后置 1（见 FUN_1003f690）
  spanMode = *(uint8_t*) (powerObj + 0x28)        // 0: [-120,-17]；1: [-120,-60] 短量程
  timeLast = *(uint32_t*)(powerObj + 0x08)        // 上次 timeGetTime
  durMs    = *(uint32_t*)(powerObj + 0x1C)        // 初值 500/300
  speedDiv = *(uint32_t*)(powerObj + 0x24)        // 初值 15
```

**归一化 current force（0..1）**由 `FUN_10028100(powerObj)` / `FUN_10028120(value)` 给出：

```c
// 反编译证据：candidates_round1.c / aim_input_object.c；常量从 DLL 数据段直接解码
if (*(uint8_t*)(powerObj + 0x04) == 0) return 0.0f;
float x = *(float*)(powerObj + 0x0C);
float f = (x - (-120.0f)) / ((-17.0f) - (-120.0f)); // (x+120)/103
if (fabsf(f) <= 0.01f) f = 0.02f;
return f;
```

- 常量地址：`0x100cd4a8 = -120.0f`，`0x100cd4a4 = -17.0f`，`0x100cd4a0 = -60.0f`；最小输出 `0.02f` 来自 `0x100beac8=0.01`、`0x100bed5c=0.02`。
- `FUN_10028170(this, force)` 是逆运算：`value = (-17 - (-120))*force + (-120) = 103*force - 120`。调用点只有回放相关 `FUN_100109a0`、`FUN_10025d00`，说明回放也会恢复该对象。
- **【高置信推断】**`active==1` 时，外部将 `value` 代入上式即可得到当前力度比例；若游戏切到短量程（`spanMode==1`，上限被夹到 `-60`），同一归一化公式的实际上限约为 `( -60 + 120 ) / 103 = 0.5825`。若 `active==0`，`FUN_10028100` 明确返回 `0.0`。
- **【实测/静态确定】扫动力度过程**：vtable `FUN_10027be0`（地址 `0x10027be0`）每帧更新 `value`：启动时由 `FUN_10028080(obj,1)` 把 `+0x0C` 设为 `-17`（正常）或 `-60`（短量程），把 `+0x18=1.0f, +0x1C=500`，并写当前时间到 `+0x08/+0x0C` 相关计时；每约 8ms 以上按 `elapsed * (+/-0.5) / 15` 改变 `value`，到边界后反向（`0x100cd4ac` 初始 `-0.5f`，每次反弹取反），到边界后重置 `+0x18=1.0f, +0x1C=300`。所以 `+0x0C` 是**来回扫的力度值**，不是固定几何角度：`-120..-17` 只是程序复用的数值区间。

**什么时候算“当前可选力度”**：

- **左键按下** `PocketClient.dll!0x1003f950`：进入可开球/可瞄准状态后，调用 `FUN_10028080(aimFx, 1)` 启动力度计（`+0x04=1`）；同时调用 `FUN_100032f0` 启动遥测、`FUN_100249d0(recorder,1)` 记录按下时鼠标球台坐标。
- **左键松开** `0x1003f690`：先 `if (FUN_10027b30()!=0 && *(uint8_t*)(powerObj+4)!=0)` 才继续；`FUN_10028100(powerObj)` 取当前归一化力度并存入录像帧；`FUN_10003340(force)` 写日志遥测的 raw；随后设 `*(uint8_t*)(powerObj+0x20)=1` 冻结该值。这里就是“松手瞬间力度”的现成读取窗口。
- `PocketClientCancelShotPower`（导出 VA `0x10008e20`）→ `FUN_1000cc00` 检查窗口属性 `PocketShotPowerCancel` → `FUN_10003310` 取消遥测 → `FUN_10028080(powerObj,0)` 关闭力度计。这进一步说明 `DAT_100d7f58` 就是力度 UI/状态对象。
- **【高置信推断】**`[Shot] ... raw=%.4f force=%.4f` 里的 `raw` 就是这个 `FUN_10028100` 输出，而非另一个物理输入结构。证据链：`0x1003f690` → `FUN_10003340(force)` 写 `_DAT_100d32d0`（日志结构 `param_1[0xC]`）；日志格式化 `FUN_100038f0` 正好从 `param_1[0xC]` 打印 `raw`。`force` 由回放 `FUN_100254e0` → `FUN_100033c0` 写 `DAT_100d32d4`，只在录像回放时出现，**不要把它当成战斗实时对象**。

### 0.2 最确定的实时鼠标原始输入

`PocketClientPlayMouse` 导出 VA `0x10008b30`，实际转发到 `FUN_10009580(trainingCtrl, event, x, y, packedClientPt)`：

```c
// event: 0=move, 1=left down, 2=left up, 3=left double-click（由 shell 0046f... 的 WM_MOUSEMOVE/WM_LBUTTONDOWN/WM_LBUTTONUP 分支确认）
// x,y: 调用方传入的客户区/窗口坐标（int）
DAT_100d5cf8 = x; // VA 0x100d5cf8, RVA 0xD5CF8
DAT_100d5cfc = y; // VA 0x100d5cfc, RVA 0xD5CFC
*(uint8_t*)(trainingCtrl + 0x7d) = (packedClientPt != NULL);
```

- `PocketRPG.exe` 的窗口过程在 `0x0046f...` 分支调用 `FUN_0046be60(this, event, x, y, lParam)`，`FUN_0046be60` 直接调用构造时 `GetProcAddress("PocketClientPlayMouse")` 得到的函数指针。它只转发，不维护力度值。
- 所以实时鼠标原始坐标可直接读 `base+0xD5CF8`（x）、`base+0xD5CFC`（y），无需注入/调用导出。

### 0.3 **不要误认**：`DAT_100d7f40` 不是力度开关，而是“母球击点/加塞偏移”小圆盘的有效标志

这个点很关键，否则工具会把桌面坐标误当力度：

- 对象指针全局槽：`base + 0x0D7F3C`（`DAT_100d7f3c`）；构造器 `FUN_10024110` 用两块矩形参数 `{0x2a0,0x181,0x30e,0x1d6}` 与 `{0x20,0x5e}`，以及 `radius=0x20` 初始化：

```text
aimPointObj + 0x04 = 0x2a0
aimPointObj + 0x08 = 0x181
aimPointObj + 0x0C = 0x30e
aimPointObj + 0x10 = 0x1d6
aimPointObj + 0x14 = 0x20
aimPointObj + 0x18 = 0x5e
aimPointObj + 0x1C = 0x20      // 半径参数；有效半径为 +0x1C - 2 = 30
aimPointObj + 0x20 = int dx    // 实时击点偏移，像素
aimPointObj + 0x24 = int dy
aimPointObj + 0x28 = uint8_t   // 100249d0 置位/10024a00 清除
aimPointObj + 0x29 = uint8_t   // 10024710 置位/清除
```

- 鼠标回调 `0x100245e0`（`aimPointObj` vtable `0x100beca0` 的 `+8` 入口）：
  - 若事件 `2`（左键松开）：`DAT_100d7f40 = 0`，返回。
  - 若事件 `0` 且 `DAT_100d7f40==0`：不更新。
  - 否则（`event=1` 或已激活时 `event=0`）：
    ```
    baseX = obj[0x14] + obj[0x04]        // 0x2c0
    baseY = obj[0x18] + obj[0x08]        // 0x1df
    若 trainingCtrl+0x118 == 1（缩放界面）：baseX += 0xD3; baseY += 0x87
    dx = mouseX - baseX; dy = mouseY - baseY
    若 dx*dx + dy*dy <= (obj[0x1C]-2)^2：
        obj[0x20]=dx; obj[0x24]=dy; DAT_100d7f40=1
    ```
  - `FUN_100246b0` 归一化：`nx = dx/obj[0x1C] * 0.5f`，`ny = dy/obj[0x1C] * (dy<0 ? 0.8f : 0.7f)`（常量 `0x100bec94=0.5`、`0x100bec98=0.8`、`0x100bec9c=0.7`）。
  - `FUN_1003f690` 把这个 `nx/ny` 以及原始 `dx/dy` 交给 `FUN_10025310(recorder,...)` 存档，`FUN_1005a2e0` 才是击球点→`C,D,w` 的旋转入口（物理报告 §4）。因此它**更像母球击球点/高低杆/加塞的二维偏移**，不是力度，也不是击球方向。

---

## 1. 瞄准方向：当前最可靠的静态定位

### 1.1 训练对象的 `+0x88`：训练/回放瞄准角，不能直接当实战方向

- `trainingCtrl = DAT_100d5cec = *(uint32_t*)(base + 0x0D5CEC)`，由 `CreateClient()`（`0x100084a0`）`operator_new(0x2a8)` 后 `FUN_10008e50` 构造；`ReleaseClient()` 清零。
- `FUN_1000a250(trainingCtrl, &angle)`：
  ```c
  if (!FUN_1000a1c0(trainingCtrl)) return 0;
  *(uint32_t*)out = *(uint32_t*)(trainingCtrl + 0x88); // float
  return 1;
  ```
  `FUN_1000a1c0` 要求 `*(uint8_t*)(trainingCtrl+0x70)!=0`、`*(int*)(+0x1F4)==0` 等训练预览条件。`+0x88` 的唯一写入是重训回放 `FUN_1000a5a0` 从录像帧 `frame[0x19C]` 读取并经 `FUN_10028120`/线性映射写回，范围同样是 `-120..-17`（训练再现角）。
- 它只被 `FUN_10027e10` 用于训练预览扇形绘制。**结论：`trainingCtrl+0x88` 是训练回放/预览角度，不是实战当前瞄准的稳定字段。**

### 1.2 实战实时瞄准：每帧在 `FUN_10039a00` 由“当前鼠标 + 母球坐标”重新计算，结果写入调用者对象 `this+0x0C..0x18`

静态确定部分（`FUN_10039a00 @ 0x10039a00`）：

1. 通过 `FUN_10039970(hwnd, clientPt, rawPt)`（内部 `GetCursorPos`/`ScreenToClient`）取当前鼠标；要求主窗口可见、启用、非最小化、无鼠标捕获。
2. 通过 `trainingCtrl+0x98` 的虚拟接口 `vtable+0x10` 检查当前是否可瞄/可操作，`vtable+0x1C` 取母球位置（训练对象 `+0x98` 在 `FUN_10008e50` 里由 `FUN_10058580()` 创建，是 G/Q 物理/游戏包装接口）。
3. `FUN_10009410(trainingCtrl, ...)` 把原始鼠标像素按客户区/渲染缩放归一化；再 `FUN_1001C310` 转到球台坐标；比例常数 `0x100ce7f8=3.569f`, `0x100cddac=1.0f`（换算）；`FUN_10039d10` 对方向向量求长度/角度；最后调用 `FUN_1003cf00(this, x1,y1,x2,y2)`：
   ```text
   this + 0x0C = x1   // float 鼠标/瞄点球台坐标 x
   this + 0x10 = y1
   this + 0x14 = x2   // float 预测线终点 x
   this + 0x18 = y2
   ```
   然后 `FUN_10024a00(recorder, x2, y2)` 把终点写入录像器 `DAT_100d7f4c+0x20/+0x24`。

4. **调用约定更正**。旧稿把 `0x10041D3E` 取出的 `[ESI+0x0C]` 误认为瞄准对象。对照调用点时，前面装入 ECX 的 `[EBP+0x64]` 才是方法接收者，随后压栈的是窗口句柄。不能用窗口句柄解释瞄点字段。

### 1.3 当前实现如何取得瞄点

事件处理器 `FUN_10009580` 在训练控制器中保存逻辑坐标的两个浮点值（`+0x74` 和 `+0x78`）。松手流程经 `FUN_10009490` 使用这组数值。回放分支另有数据源。读取时排除回放、非匹配布局及越界坐标。将候选点投回游戏绘图区，与当前光标相差超过 6 像素时，回退到光标换算。6 像素是应用侧的检查阈值。

已验证布局的绘图区宽高为 W、H，左上角为 L、T。屏幕坐标为 X、Y。`f32` 表示舍入到 IEEE 754 单精度。

~~~text
u = f32((X - L) * 800 / W)
v = f32((Y - T) * 536 / H)
x = f32((u - 400) * f32(3.34) / 754)
y = f32((218 - v) * f32(3.34) / 754)
direction = normalize((x, y) - cue_center)
~~~

这套映射用于出杆方向。球圈绘制有独立的图像标定。把显示标定反用于瞄准，会在短瞄距时放大角度误差。参见 [aim_table_point 与 input_point](../research/shot_tracking.py)。

- `FUN_1003f690` 中还存在 **`FUN_10025310(recorder, power, nx, ny, ...)` 的录像帧**：`recorder = DAT_100d7f4c`，其 `+0x2C` 起始存的是松手瞬间力度、`+0x34` 存击点归一化 x、`+0x38` 存击点归一化 y、`+0x40/+0x44` 存原始击点 dx/dy；只适合做“刚刚发生的一杆”回放/对标，不是按住时的实时力度。

---

## 2. 从力度到初速

### 2.1 物理端公式（确定）

`G = *(uint32_t*)(base + 0x0DA480)`；`Q = *(uint32_t*)(*(uint32_t*)(base + 0x0DA51C) + 4)`。

`FUN_10057d30(G, param1, param2, param3, param4, param5, param6)`（`0x10057d30`，调用者只有内部 C 包装 `0x10058850`，被外壳接口表使用）：

- `param1` 作为有符号 float 初速幅值（实为负值），若 `param1 < -5.6f` 则钳到 `-5.6f`（`_DAT_100ce7ec=5.6f`）；调用 `FUN_10057940` 由 `param4,param5` 求方向角。
- 投影前写 Q 状态 A（`Q+0x18`）：
  ```text
  Q+0x1D4 = cos(theta) * param1       // 状态 A 的 vx
  Q+0x22C = -sin(theta) * param1      // 状态 A 的 vy
  ```
- 写 G 的当前击球参数：
  ```text
  G+0x2D0 float = -param1 / 5.6f      // 力度归一化比例
  G+0x2D4 float = param2
  G+0x2D8 float = param3
  G+0x2DC float = param4
  G+0x2E0 float = param5
  ```
- 再把状态 A `0x2DC` 字节复制到 `G+0x2E4` 的当前状态副本，并重写球位副本。

**因此击球已设定后，外部可直接读**：

```text
G = *(uint32_t*)(base + 0x0DA480)
force_phys = *(float*)(G + 0x2D0)        // = -param1 / 5.6，满力约 1.0
initial_speed = 5.6f * force_phys   // 仰角投影前
```

Q 状态 A 初速在 `Q+0x18+0x1BC` (`Q+0x1D4`) 与 `Q+0x18+0x214` (`Q+0x22C`)；进入状态 B 后看 `Q+0x2F4+0x1BC`、`Q+0x2F4+0x214`。注意 y 轴正方向朝屏幕上方，所以 `vy` 符号与屏幕像素 y 相反。`G+0x2D0` 只在 `FUN_10057d30` 被调用后有效，**不是松手前蓄力值**。

### 2.2 复核力度、击点与仰角

`G+0x2D0` 反映已设定的力度。平杆时用速度模长除以 5.6 与它比较。目标滑块、力度计采样和松手后确认值分别记录，避免把目标值当作实测值。短量程保留相同分母。

记 `s` 为投影前速率，`(dx,dy)` 为单位方向，`a` 为仰角，`nx,ny` 为 §0.3 的归一化击点。下面是 [sweep_launch](../research/shot_tracking.py) 的等价表达式，三角函数使用弧度。

~~~text
s = force * 5.6
k = 5 * s / 0.093023874
h = nx * sin(a) if a > π/12 else 0
z = nx * cos(a) if a > π/12 else nx
(vx, vy) = s * cos(a) * (dx, dy)
C = k * (-dy * ny - dx * h)
D = k * ( dx * ny - dy * h)
w = k * z
~~~

旧报告把系数写成 10。当前样本使用 5，分母是球的直径。上式是连续预览的快速实现。离线原生对照另由客户端生成初态，避免用同一份近似公式验证自身。实际验证覆盖范围见 [v13 核查](v13-native.md)。

## 3. 外壳 `PocketRPG.exe` 与 `PocketClient.dll` 的职责

- **鼠标接收/力度 UI 的共享状态在 `PocketClient.dll`**：外壳构造 `0046bc00` 只 `GetProcAddress("PocketClientPlayMouse")` 并保存到对象 `+0x50`；窗口过程把 `WM_MOUSEMOVE→event 0`、`WM_LBUTTONDOWN→1`、`WM_LBUTTONUP→2` 送给 `PocketClientPlayMouse`。外壳本身没有可见的独立力度变量；`PocketShotPowerCancel` 等属性由外壳设置，`PocketClient!FUN_1000cc00` 通过 `GetPropA` 查询。
- **取消力度**：`PocketClientCancelShotPower` 导出 VA `0x10008e20` → `FUN_1000cc00` → `FUN_10028080(powerObj,0)`。
- **外壳只调用 PocketClient 的接口表**：`0x10058850` 是 `FUN_10057d30` 的裸 C 转发桩（读取栈上 6 个参数），`0x10058880→FUN_10057be0`；这两个不是 PE 导出，而是接口表函数，正常外部只读工具不能保证有稳定导出可调用。

### 3.1 导出函数原型与外部只读可用性

| 导出 VA | 名称 | 原型（Ghidra 反推） | 实际作用/只读可用性 |
|---:|---|---|---|
| `0x10008a80` | `PocketClientCanEnableTraining` | `int f(void)` | 查 `DAT_100d5cec` 是否可开训练；返回 0/1。有状态副作用，别当只读探针。 |
| `0x10008ad0` | `PocketClientCanStepTrainingShot` | `int f(int)` | 训练回放步进检查。 |
| `0x10008b00` | `PocketClientStepTrainingShot` | `int f(int)` | 训练录像步进（`FUN_1000a5a0`），不是实战射击。 |
| `0x10008b30` | `PocketClientPlayMouse` | `void f(int event,int x,int y,uint32 packedClientPt)` | 写 `DAT_100d5cf8/cfc` 并转发 UI 事件；外部只读不需要调用。 |
| `0x10008b70` | `PocketClientGetNativeTrainingCursor` | `int f(uint32 out[2])` | `FUN_1000c7c0(training,out,1)`，返回原生训练光标像素（写 out[0]/out[1]），非实时鼠标。 |
| `0x10008ba0` | `PocketClientGetTrainingShotCursor` | `int f(uint32 out[2])` | 同上但参数 0，返回训练击球光标；不是力度。 |
| `0x10008bd0` | `PocketClientRerackTraining` | `int f(void)` | 仅重置训练。 |
| `0x10008bf0` | `PocketClientCanToggleTrainingSnookerRespot` | `int f(void)` | 仅斯诺克训练复位。 |
| `0x10008c10` | `PocketClientChatWheel` | `int f(int,int,int)` | 聊天轮盘，不相关。 |
| `0x10008c70` | `PocketClientIsShotActive` | `int f(void)` | 查 shot 是否活动（多状态组合，非力度）。 |
| `0x10008d30` | `PocketClientIsPlacingFreeBall` | `int f(void)` | 自由球摆放。 |
| `0x10008df0` | `PocketClientSnapshotShot` | `int f(byte*)` | 写截图/日志缓冲并触发队列，不相关。 |
| `0x10008e20` | `PocketClientCancelShotPower` | `int f(void)` | 取消力度计/遥测；有副作用。 |
| `0x1000af50` | `PocketClientShouldShowTrainingDragHint` | `int f(void)` | 训练提示。 |
| `0x1000b000` | `PocketClientTrainingDragMouse` | `int f(float a,float b,float c)` | 训练摆放/拖动，仅转发到 `FUN_1000c1f0`；不是实战力度。 |

> 结论：这组训练导出是薄包装，不能代替读取实时输入对象。外部只读工具应直接读指针/字段，不要假设需要注入或调用导出。

---

## 4. 验证方案

1. 只改变力度。对固定中心击球场景记录归一化力度和初速模长，单独检查最小值、最大值和短量程上限。
2. 只改变瞄点。固定白球，选取绘图区中心和边缘的点，比较球台坐标下的方向角，角差折回到 ±180°。
3. 只改变击点和仰角。记录 `vx,vy,C,D,w`，分别核对平动速度与旋转。把仰角 15° 和 16° 放在相邻测试中，检查分支边界。
4. 用 [验证手册](validation.md) 的切球和带旋转切球对照，检验漏掉旋转后误差如何传播。未取得出杆向量时只报告轨迹差异，不断言其原因。

## 5. 不确定性/不要误用的字段

| 候选 | 判断 |
|---|---|
| `base+0x0D7F58 → +0x0C` | **当前力度扫动值（最确定）**；归一化后为 `current_force01`。 |
| `base+0x0D7F58 → +0x04` | 力度计 active，不是是否击球。 |
| `base+0xD7F3C → +0x20/+0x24` | **击球点/加塞偏移**（像素）；不是力度，不是瞄准角度。 |
| `base+0xD7F40` | 上述击点小圆盘有效标志，不是力度。 |
| `trainingCtrl+0x88` | 训练回放/预览角度（`-120..-17`），不是正常实战实时瞄准。 |
| `base+0xDA480 → +0x2D0` | 物理已设定的 `force=-param1/5.6`，只在 `0x10057d30` 后有效，适合动态标定；不是按下前的力度。 |
| `[Shot]` 的 `raw/force` 日志全局（`0x100d32d0/0x100d32d4`） | `raw` 从松开瞬间力度计取；`force` 由回放 `100254e0` 写入，**不是独立的实时内存输入**。 |
| `base+0xDA1EC` (`DAT_100da1ec`) | `FUN_1003d860` 构造的球/场景渲染对象；其 vtable 方法处理桌面点击事件（事件 0/1/2/3），不是力度对象。 |
