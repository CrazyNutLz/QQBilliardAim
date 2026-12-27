# QQBilliardAim

Windows 桌球轨迹可视化工具。移动鼠标预览母球和目标球的路线，击球后保留预测线，等球停稳再刷新。逐杆报告按时间对比预测和实测球位。

## 逆向与验证文档

- [研究路线与手册](docs/README.md) · 从输入事件到球位采样，按问题查找代码和证据。
- [物理引擎逆向报告](docs/physics.md) · 状态布局、常量、摩擦、碰撞、进袋和积分顺序。
- [瞄准、力度与旋转](docs/input.md) · 坐标换算、字段语义、击点与仰角。
- [离线复现与排错](docs/validation.md) · 六组合成输入、编译命令、误差阈值和报告读法。
- [v11 碰撞核查](docs/v11-audit.md) · [v13 原生对照](docs/v13-native.md)

## 离线演示

使用 64 位 Windows 和带 Tk 的 64 位 Python 3.11。在仓库根目录运行以下命令。

~~~powershell
python -m pip install -r requirements.txt
python tools/live_overlay_app.py --demo --auto-close 15000
~~~

演示使用合成球位，15 秒后退出。也可以双击 Run_Offline_Demo.bat。演示无需游戏文件或管理员权限。

## 练习模式

运行 Run_QQBilliardAim.bat 会请求管理员权限。实时模式依赖特定版本的 Windows 客户端，会读取本机球局状态，并在用户触发时向游戏窗口发送鼠标消息。请仅在获准的练习环境使用，遵守游戏规则。仓库不含游戏客户端、游戏资源、预编译程序或个人球局记录。

| 操作 | 功能 |
| --- | --- |
| 移动鼠标 | 瞄准并预览线路 |
| 滚轮 | 每格调整 2 个百分点 |
| Shift + 滚轮 | 每格调整 1 个百分点 |
| F8 | 按当前瞄点开始蓄力，力度接近目标时自动松杆 |
| Esc 或右键 | 取消蓄力 |
| 鼠标左键 | 手动蓄力 |

F8 仅在游戏前台、球静止且鼠标位于台面时启用。回车默认留给聊天。力度计更新频率和操作延迟会影响实际力度。默认预览采用快速模型，原生计算完成后会标记“原生”。

实时运行会把瞄点、球位、力度及回放报告写入本地 work 目录。分享记录前请检查内容。

## 可选组件

- C 加速模块需要 Zig 0.13。运行 tools/build_flight.ps1 可从 research/flight.c 编译。缺少该模块时可使用 Python 计算。
- 原生对照助手依赖用户自行提供的匹配版本客户端及其依赖。助手会检查本地 samples/PocketRPG/PocketClient.dll 的 SHA-256，仅加载代码中指定的版本。缺少助手或客户端文件时仍可使用快算。

使用 .NET Framework 的 C# 编译器构建 32 位助手。

~~~powershell
& "$env:WINDIR\Microsoft.NET\Framework\v4.0.30319\csc.exe" /nologo /unsafe /optimize /platform:x86 /main:NativeFlight /out:research\NativeFlight.exe tools\PhysicsOracle.cs tools\NativeFlight.cs
~~~

## 验证

在 Windows 上运行以下测试。输入测试会临时注册 F8，使用独立窗口和合成力度数据，不向游戏发送操作。

~~~powershell
python -X utf8 tools/verify_overlay.py
python -X utf8 tools/verify_plan16.py
~~~

编译 C 加速模块后，可再运行 tools/verify_sweep.py 和 tools/verify_shot_hold.py 检查连续预览与出杆后锁线。
