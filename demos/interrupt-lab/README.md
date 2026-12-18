# Edge Agent RT Demo

正在执行的 `dock_a` 任务收到新的 `home` 请求时，如何确认旧任务已停止？
本演示通过 ROS 2 Action 取消指定任务，再用协议帧、任务事件和 SQLite 历史记录核对结果。

**[下载单文件交互回放](https://github.com/gulu-123/edge-agent-runtime/raw/refs/heads/main/demos/interrupt-lab/demo.html)** ·
[查看回放文件](demo.html) · [测试程序](experiment.py) · [实验补丁](recheck.patch)

## 回放指南

将 `demo.html` 保存到本地，用浏览器打开。三个视图都可离线使用，打开源码链接时才需要联网。

| 视图 | 操作 | 看什么 |
| --- | --- | --- |
| 执行回放 | 选择「A 切换到 B」并点击「回放」，也可用滑块或点选事件 | 模块高亮、任务状态、协议帧和时间戳。选择「应答丢失」查看停止未确认时的终态 |
| 系统架构 | 选择相机、触发策略、实验客户端等模块 | 查看输入、输出、实现来源及源码。两条入口的区别见[架构图](../../docs/architecture.svg) |
| 性能对比 | 选择基线配置并点击「回放最慢样本」，或点击任意一根柱子 | 查看对应样本的取消传播过程，比较阶段耗时 |

界面默认定位到停止确认事件。路径高亮和状态机表示流程，实际时间来自日志。
普通命令使用 `0x100`，应答使用 `0x101`，独立状态使用 `0x102`。命令分派时间采用执行器
在发送设备 Action 前写入的 `can_receive`。设备桥的 `can_frame_sent` 在发送返回后才记录，
可能晚于客户端观察到的快速响应。收到 `EXECUTING` 的时刻由客户端记录。

## 一次任务切换

下表取自第三组的独立切换案例。时间以客户端调用 `cancel_goal_async()` 前的单调时钟读数为零点。

| 相对时间 | 观测事件 |
| ---: | --- |
| −120.119 ms | 虚拟设备已报告 A 处于 `EXECUTING`，命令号 27776 |
| 0 ms | 输入改为 B，客户端按 A 的 Goal UUID 请求取消 |
| +0.981 ms | 任务执行器记录 `cancel_requested` |
| +2.860 ms | 设备桥记录 `can_stop_sent`，STOP 编号 32768，参数指向命令 27776 |
| **+2.889 ms** | 设备桥核对 STOP 编号、返回码及 `STOPPED` 状态，记录 `can_stop_acked` |
| +3.772 ms | 客户端收到 A 的 `CANCELED/0` 终态 |
| +260.755 ms | 核对 A 的 TaskEvent 和 SQLite 后，提交 B |
| +384.107 ms | B 返回 `COMPLETED/0` |

切换策略由测试客户端实现。A 使用上游 `completion_never_finishes` 模式，
等待执行状态后才注入中断。为让 B 正常完成，测试程序在 A 取消后将虚拟设备重启为
`completion` 模式。因此提交 B 前的间隔包含测试环境切换耗时。

另一个故障案例使用 `drop_stop_ack`，同时丢弃普通 ACK 和停止 ACK。
此时在等待普通 ACK 期间请求取消，第三组在 505.282 ms 收到 `SAFE_STOP/204`。
停止未获确认，该案例单列，不计入成功中断的延迟分布。

## 300 次中断测量

每组在同一台 Ubuntu 24.04 虚拟机中串行执行 100 次。测试客户端在观测到
`EXECUTING` 后等待 30–150 ms 再注入停止请求，使用相同随机种子 42。
终点为设备桥验证 STOP 应答的时刻。按总耗时升序排列，P50 和 P95 取第 50 和第 95 个值。

| 执行器 | 设备桥接收轮询间隔 | P50 | P95 | 最大值 | ≥ 1 秒 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 上游基线 | 25 ms | 17.206 ms | 1017.090 ms | 1025.848 ms | 11/100 |
| 取消状态复查 | 25 ms | 16.207 ms | 25.934 ms | 44.907 ms | 0/100 |
| 取消状态复查 | 5 ms | 4.132 ms | 6.272 ms | 25.938 ms | 0/100 |

**长尾出现在什么地方？** 基线中从执行器收到取消到设备桥发出 STOP 的 P95 为
1015.774 ms，STOP 发出后到确认的 P95 为 0.206 ms。两个分段的分位数独立计算。

一个可能的原因是 Jazzy 在用户取消回调返回后才更新目标状态。上游执行器在回调中唤醒工作线程，
工作线程可能尚未观察到 `is_canceling()`，继而再次等待近一秒。
[实验补丁](recheck.patch)只在等待子任务终态期间被唤醒后，提供 20 ms 的复查窗口，
每次最多再等 1 ms，仍由 ROS 2 的取消状态决定是否下发取消。
对照结果支持这一推断，尚未通过逐线程跟踪确认所有慢样本的原因。
更短的设备桥轮询间隔可能增加 CPU 唤醒次数。

三组使用相同的 3000 ms 外层工作流取消确认预算、1000 ms 内层预算和 500 ms STOP 等待超时。
预检中，默认 1000 ms 外层预算曾返回 `SAFE_STOP/207`，随后下层才确认停止。
正式实验沿用本项目 CI 的外层预算，并保留全部慢样本。每种配置仅运行一批，数据不构成实时保证。

## 在 Ubuntu 复现

从仓库根目录运行。环境与[主项目](../../README.md)一致，使用 ROS 2 Jazzy、
Python 3、C++17、colcon 和 `patch`。已完成主项目构建时可跳过前两行。

```bash
bash scripts/install-deps.sh
bash scripts/build-test.sh
bash demos/interrupt-lab/build.sh
bash demos/interrupt-lab/run.sh --manual --recheck --poll 5
```

在 A 提示 `EXECUTING` 后 20 秒内按回车，发出切换到 B 的请求。默认采用本机
Unix 域数据报，不需要摄像头、实体控制器或 vcan0。保持本机 ROS 域 86 空闲。
可选的 `--vcan` 使用单独启用且无其他流量的虚拟 `vcan0`，该模式的结果应另行报告。

批量重测依次执行以下命令，每次记录输出中的 `RUN` 目录。

```bash
bash demos/interrupt-lab/run.sh --count 100
bash demos/interrupt-lab/run.sh --recheck --count 100
bash demos/interrupt-lab/run.sh --recheck --poll 5 --count 100
```

将三个输出目录按上述顺序传给 `python3 demos/interrupt-lab/report.py`，生成
`runs/interrupt-lab/demo.html`。脚本核对三组原始记录、命令身份、终态和分位数，
网页使用相对时间、任务简写、截短的 Goal UUID、协议帧和汇总统计。
完整 UUID 只用于运行时定向取消和本地核对。原始文件保留在本地 `runs/` 下。

## 代码来源与测量范围

[固定上游 93a3001](https://github.com/Quchaosheng/embodied-agent-runtime/tree/93a30014b0a260c92a1d3593889afb6dec94e257)
提供行为树、分层 Action、CAN 编解码、虚拟设备、阶段埋点和历史记录。
本目录提供切换与故障实验、[本机数据报适配](unix_transport.cpp)、执行器对照补丁和回放。
构建脚本只改动 `cache/interrupt-lab/` 中的副本，主项目的 `repo/` 保持原样。

这三组实验使用 AF_UNIX 传递 CAN 格式的协议帧。时间来自同一主机的单调时钟，
不包含键盘操作、视觉识别、内核 SocketCAN、实体 CAN 总线或电机制动时间。
