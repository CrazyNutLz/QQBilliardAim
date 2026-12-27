# 离线验证与排错

以下命令从仓库根目录运行。第一组无需游戏文件。第二组使用本机已有的匹配版本，程序在独立进程里建立合成球桌，无需启动游戏或连接在线对局。

## 1. 先跑纯 Python 模型

使用 Windows、64 位 Python 3.11 和 Tk。安装依赖后可分别验证单球物理、几何求解与屏幕换算。

```powershell
python -m pip install -r requirements.txt
python -X utf8 research/taqiu_physics.py
python -X utf8 research/aim_solver.py --demo --simulate
python -X utf8 tools/verify_overlay.py
```

当前三球演示的首选路线指向右上角袋，约 22% 力度。白球在 1581 ms 首碰 2 号球，2 号球在 4953 ms 进入估计捕获圈。这是几何解算器的演示，实时预测采用[进袋触发线](v11-audit.md)。

## 2. 与指定版本的客户端物理模块对照

只使用自己有权使用的本地客户端。保留其原有依赖，放在本地 `samples/PocketRPG/` 目录。验证前检查 DLL 的 SHA-256，版本不匹配就停止。不同版本的物理常量、对象布局和函数入口可能变化。

```powershell
$dll = 'samples\PocketRPG\PocketClient.dll'
$expected = 'c8b8bc65f5b37a17daa6a86a2492669a709019d18c7c3696e790bb5ec547416a'
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $dll).Hash -ne $expected) {
    throw 'Client build mismatch'
}
New-Item -ItemType Directory -Path work\native -Force | Out-Null
$csc = "$env:WINDIR\Microsoft.NET\Framework\v4.0.30319\csc.exe"
& $csc /nologo /optimize /platform:x86 /out:work\native\PhysicsOracle.exe tools\PhysicsOracle.cs
if ($LASTEXITCODE -ne 0) { throw 'Oracle build failed' }
python -X utf8 tools/verify_physics.py
python -X utf8 tools/verify_recording.py
```

这里构建的是 [PhysicsOracle.exe](../tools/PhysicsOracle.cs)，按指定时刻输出原生状态。应用的常驻计算助手另见[首页构建说明](../README.md)。两者都使用 x86，因为所测模块是 32 位。测试不需要管理员权限。

### 逐字段比较

[verify_physics.py](../tools/verify_physics.py) 比较 x、y、C、D、w、vx、vy、碰库角和滚动标记。连续值按 `abs(native - python) / max(1, abs(native))` 计算，标记必须相同。本次运行的结果如下。

| 输入 | 比较字段总数 | 最大归一化误差 | 容限 |
| --- | ---: | ---: | ---: |
| [单球直撞库边](fixtures/case_single.txt) | 81 | 3.984e-8 | 2e-4 |
| [两球正碰](fixtures/case_bb.txt) | 90 | 4.558e-8 | 2e-4 |
| [斜撞与旋转反馈](fixtures/case_oblique.txt) | 45 | 2.075e-5 | 5e-4 |

输入文件每行按 `球号 x y vx vy C D w [active]` 排列。公开测试使用的球都处于活动状态，未列出的球不参与计算。单独查看某次碰撞时，可以只取相邻几个时刻。

```powershell
work\native\PhysicsOracle.exe docs\fixtures\case_bb.txt 118 119 120 130
```

### 逐条轨迹比较

[verify_recording.py](../tools/verify_recording.py) 从 1 ms 开始每隔 16 ms 取一次原生输出，最后一个请求时刻为 7985 ms。误差是两边仍可比较的同一球在同一时刻的球心距离，按默认窗口标定换算成像素。另行核对进袋球号。脚本要求实测初态回放峰值小于 1.5 px，且进袋集合一致。

| 输入 | 仅方向与速度峰值 | 补齐旋转后的峰值 |
| --- | ---: | ---: |
| [22 球连撞](fixtures/audit_break.txt) | 0.048 px | 0.048 px |
| [切球](fixtures/audit_cut.txt) | 0.018 px | 0.018 px |
| [相同切球加旋转](fixtures/audit_spin.txt) | 994.555 px | 0.066 px |

脚本生成两份本地交互报告。打开旋转例子，选择白球，点击表格里首次偏差达到 5 像素的时刻。勾选“实测初速重算”，比较橙色原生采样和蓝色回放。这里的初始旋转为 `(2, -3, 5)`，省略它会使碰撞后的路径明显改变。

```powershell
Start-Process -FilePath .\work\reports\oracle_spin.html
Start-Process -FilePath .\work\reports\oracle_break.html
```

## 3. 用自己的记录定位第一处分歧

| 观察结果 | 优先检查 |
| --- | --- |
| 第 0 帧已有整颗球的位置差 | 球号、活动标记、白球或彩球复位 |
| 白球未撞球就逐渐偏离 | 绘图区原点、方向角、初速与高低杆 |
| 第一颗目标球正确，连撞后明显分叉 | 递归处理次序、重叠分离与进袋移除 |
| 位置差只集中于少数采样帧 | 检查下一毫秒是否完全吻合，保留原时刻误差 |
| 目标力度与实际力度不同 | 先比较 `planned_force` 和 `game_force`，再看初速度 |
| 快算一致但无法显示原生结果 | 核对本地 DLL 版本、依赖、助手位数和输出路径 |

原始球局可能包含窗口位置和瞄点。仓库仅提供合成输入与汇总数据，不需要上传原始记录。更多诊断案例见 [v13 核查](v13-native.md)。

[返回手册](README.md)
