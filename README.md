# Edge Agent Runtime

[![CI](https://github.com/gulu-123/edge-agent-runtime/actions/workflows/ci.yml/badge.svg)](https://github.com/gulu-123/edge-agent-runtime/actions/workflows/ci.yml)
[![ROS 2 Jazzy](https://img.shields.io/badge/ROS_2-Jazzy-22314E?logo=ros)](https://docs.ros.org/en/jazzy/)
[![C++17](https://img.shields.io/badge/C%2B%2B-17-00599C?logo=cplusplus)](adapters_ws/src/remote_camera_adapter)
[![RK3568 + OV5695](https://img.shields.io/badge/Hardware-RK3568_%2B_OV5695-2E7D32)](docs/validation.md)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

**从相机识别标记，到执行中的任务被取消，怎样沿着 ROS 2 调用链核对每一步？**

本仓库在[固定版本的上游运行时](https://github.com/Quchaosheng/embodied-agent-runtime/tree/93a30014b0a260c92a1d3593889afb6dec94e257)上验证两条路径。
一条接入 RK3568 和 OV5695，检查标记何时触发任务。另一条用软件仿真改变执行中的目标，测量从请求取消到设备确认停止的延迟。

**[下载 Edge Agent RT Demo](https://github.com/gulu-123/edge-agent-runtime/raw/refs/heads/main/demos/interrupt-lab/demo.html)** ·
[实验与复现](demos/interrupt-lab/README.md) · [真实视觉接入](docs/camera.md) · [验证记录](docs/validation.md)

## Edge Agent RT Demo

将 [demo.html](demos/interrupt-lab/demo.html) 保存到本地，用浏览器打开即可。回放数据已内嵌，无需 ROS 2、摄像头或网络。

1. 在 **执行回放** 选择「A 切换到 B」，点击「回放」。观察 STOP 如何指向旧命令，以及为什么收到停止确认后还要等工作流返回。
2. 在 **系统架构** 点击任一模块，查看职责、输入输出和源码归属。
3. 在 **性能对比** 选择「基线 · 25 ms 轮询」，回放最慢样本。观察时间花在发送 STOP 之前还是之后。

## 系统架构

![真实视觉和仿真客户端分别进入工作流，执行器和设备桥下发命令，虚拟设备返回结果，日志与 SQLite 保留证据](docs/architecture.svg)

两个入口分别运行，在 `ExecuteWorkflow` 汇合。**视觉路径验证触发与去重，执行中的目标切换由实验客户端注入。** 当前视觉策略在工作流运行期间忽略新标记。

| 层次 | 本仓库的实现与验证 | 上游提供的能力 |
| --- | --- | --- |
| 输入 | [GStreamer 与 SSH 中转](scripts/relay_live.py)、[C++ MJPEG 适配器](adapters_ws/src/remote_camera_adapter/src/main.cpp)、[生成 JPEG 回放](tests/replay_smoke.py) | ArUco 检测、连续帧确认、重复触发抑制 |
| 编排 | [实验客户端](demos/interrupt-lab/experiment.py)提交任务、指定 Goal 取消、核对 A 后再提交 B | 行为树、工作流管理、子 Action 取消 |
| 执行 | [取消状态复查补丁](demos/interrupt-lab/recheck.patch)，仅在实验副本启用 | 目标校验、命令分配、取消传播与超时处理 |
| 通信 | 视觉实验走 `vcan0`，中断实验走[本机数据报](demos/interrupt-lab/unix_transport.cpp) | CAN 协议编解码、设备桥、虚拟设备及状态反馈 |
| 观测 | [视觉结果核对](scripts/live_workflow.py)、[实验统计与回放生成](demos/interrupt-lab/report.py) | Runtime Monitor、阶段日志、TaskEvent 和 SQLite |

运行时固定在 [`93a3001`](config/upstream.json)。首次构建时下载到 `repo/`，实验构建只改动 `cache/interrupt-lab/` 中的副本。

## 正常执行时序

以摄像头识别 ID 10 为例。适配器解码 JPEG 后调用上游的 `process_frame(frame, false)`。
连续三帧确认后提交 `single_task/dock_a`。持续展示同一标记不会重复提交。

```mermaid
sequenceDiagram
    participant I as 视觉或仿真客户端
    participant W as 工作流编排
    participant T as 任务执行器
    participant D as 设备桥
    participant V as 虚拟设备
    participant H as 任务历史
    I->>W: ExecuteWorkflow · dock_a
    W->>T: ExecuteTask
    T->>D: ExecuteDeviceCommand
    D->>V: 0x100 命令帧
    V-->>D: 0x101 匹配的 ACK
    opt 中断实验的正常完成案例启用独立状态反馈
        V-->>D: 0x102 ACCEPTED → EXECUTING → COMPLETED
    end
    D-->>T: 设备结果
    par 工作流返回
        T-->>W: 任务终态
        W-->>I: 工作流结果
    and 历史记录
        T-->>H: TaskEvent 写入 SQLite
    end
```

视觉实验采用 ACK-only 模式，成功表示虚拟设备接收了命令。中断实验启用独立状态反馈，
只有观察到同一命令的 `EXECUTING`，才在正常打断案例中发出取消请求。下图的丢应答案例另有触发条件。

## 目标变化与取消传播

A 正在前往 `dock_a`，输入变为 B 的目标 `home`。客户端用 A 的 Goal UUID 请求取消。
STOP 有独立的命令号，帧参数指向 A 的原命令号。设备桥必须验证应答编号、结果码和设备模式。

```mermaid
sequenceDiagram
    participant C as 实验客户端
    participant W as 工作流编排
    participant T as 任务执行器
    participant D as 设备桥
    participant V as 虚拟设备
    C->>W: T0 · 请求取消 A
    W->>T: T1 · 取消子任务
    T->>D: 取消当前设备 Action
    D->>V: T2 · STOP 指向 A 的命令号
    alt 收到匹配的停止确认
        V-->>D: T3 · STOPPED
        D-->>T: CANCELED
        T-->>W: 子任务已取消
        W-->>C: CANCELED / 0
        Note over C,W: 核对 TaskEvent 和 SQLite，切换虚拟设备模式
        C->>W: 提交 B · home
    else STOP 应答缺失
        D-->>T: SAFE_STOP / 204
        T-->>W: 停止未确认
        W-->>C: 返回故障终态，结束本轮
    end
```

故障案例使用 `drop_stop_ack`，普通 ACK 和 STOP ACK 都会丢失。此时在等待普通 ACK 时取消，
不能推断设备已进入执行状态，也不能把超时返回当成停止确认。

## 延迟测量与优化

![一次目标切换中从客户端请求取消到设备桥验证停止应答经过 2.889 毫秒，工作流在 3.772 毫秒时返回](docs/latency.svg)

在一次切换中，STOP 编号 `32768` 指向旧命令 `27776`。设备桥在 **2.889 ms** 验证应答，
客户端在 **3.772 ms** 收到 A 的取消终态。切换虚拟设备模式后，客户端在 **260.755 ms** 提交 B。
这些是三个不同的时间点。

- **起点 T0** 取客户端调用 `cancel_goal_async()` 前的单调时间。
- **分段 T1、T2** 分别取执行器的 `cancel_requested` 和设备桥的 `can_stop_sent`。
- **终点 T3** 取设备桥验证匹配应答后的 `can_stop_acked`。总延迟为 `T3 − T0`，按任务 ID 和命令号核对。

以下是另外三组批量实验，每组 100 次。单位为毫秒，全部使用同一虚拟机的单调时钟和 AF_UNIX 数据报传输。

| 执行器与设备桥配置 | P50 | P95 | 最大值 | ≥ 1 秒 |
| --- | ---: | ---: | ---: | ---: |
| 上游执行器，25 ms 轮询 | 17.206 | 1017.090 | 1025.848 | 11 |
| 取消状态复查，25 ms 轮询 | 16.207 | 25.934 | 44.907 | 0 |
| 取消状态复查，5 ms 轮询 | 4.132 | 6.272 | 25.938 | 0 |

基线中，执行器收到取消到设备桥发出 STOP 的 P95 为 1015.774 ms，发出 STOP 到确认的 P95 为 0.206 ms。
一个可能的原因是工作线程被唤醒时，ROS 2 尚未更新取消状态。实验副本增加短时复查后，
本批次未再观察到一秒以上的样本。该对照没有逐线程证明因果关系，也不能给出实时上界。
[查看复查窗口、超时预算与预检结果](demos/interrupt-lab/README.md#300-次中断测量)。

## 真实板卡与软件验证

2026-11-13，使用讯为 RK3568（4 GB / 32 GB）、OV5695、Buildroot 与
Ubuntu 24.04 / ROS 2 Jazzy 虚拟机完成真实视觉实验：

| 检查 | 结果 |
|---|---|
| 单帧输入 | 1920×1080 NV12 转图片，识别 ID 10 并触发一次任务 |
| 连续输入 | 接收 693 帧，约 5.001 fps，输出 960×540 JPEG |
| 首次确认 | 连续三帧 ID 10，第 3 帧触发 |
| 重复触发抑制 | 触发后连续展示 370 帧，没有新增任务 |
| 移开后重新启用 | 连续无映射标记后，第 683 帧触发第二次 |
| 结果核对 | 两条终态任务、两条 SQLite 记录、两组匹配的 CAN 指令和响应 |
| 软件基线 | 上游 11 包构建与测试成功，七个虚拟 CAN E2E 场景通过 |

完整范围及首轮未通过记录见 [验证说明](docs/validation.md)。CI 的生成图像回放与真实摄像头实验分别标注。

## 快速开始

在已安装 ROS 2 Jazzy 的 Ubuntu 24.04 上，从仓库根目录构建。安装依赖时需要 sudo。

```bash
git clone https://github.com/gulu-123/edge-agent-runtime.git
cd edge-agent-runtime
bash scripts/install-deps.sh
bash scripts/build-test.sh
```

**中断演示** 默认无需硬件或 vcan0。看到 `EXECUTING` 后，在 20 秒内按回车请求切换到 B。

```bash
bash demos/interrupt-lab/build.sh
bash demos/interrupt-lab/run.sh --manual --recheck --poll 5
```

**视觉链路与上游 E2E** 使用虚拟 CAN。以下命令依次启用接口、跑上游七场景并回放生成图像。

```bash
bash scripts/setup-vcan.sh
bash scripts/demo.sh
source scripts/env.sh
python3 tests/replay_smoke.py
```

[板端、图片与连续流操作](docs/camera.md) · [批量实验和重新生成回放](demos/interrupt-lab/README.md#在-ubuntu-复现) · [常见问题](docs/troubleshooting.md)

## 文件组织

```text
adapters_ws/src/remote_camera_adapter/  自有 C++ 连续帧入口
demos/interrupt-lab/                   Edge Agent RT Demo，任务中断仿真与离线回放
scripts/                              安装、构建、图片、连续流及中转入口
config/                               固定上游版本与脱敏配置示例
tests/                                配置边界测试、生成 JPEG 集成回放
docs/                                 实验方法和结果摘要
tools/                                发布文件检查
repo/                                 自动下载的上游（忽略）
runs/ logs/ cache/                     本地运行结果与缓存（忽略）
```

详细实验记录保存在本地 `runs/`，个人连接配置位于 `config/local/`。公开回放只内嵌相对时间、任务简写、Goal 前缀、协议帧和统计数据。

## 验证边界与待补充项

硬件实验覆盖相机采集和传输，执行端使用虚拟设备。没有测量实体 CAN 总线、
电机停止距离、硬件急停或摄像头曝光至物理制动的端到端延迟。当前连续流不支持自动重连。

**第三阶段待补充**。以下项目尚未验证，不包含在本次回放和性能统计中。

- [ ] 多事件竞争与优先级仲裁
- [ ] 重复中断与停止幂等性
- [ ] 旧任务迟到响应与新任务隔离
- [ ] 输入抖动与误触发
- [ ] 不同 CPU 负载下的延迟分布及失败率

## 许可证

本仓库采用 [Apache License 2.0](LICENSE)。上游及其他依赖保留各自许可证，见
[NOTICE](NOTICE) 与 [第三方说明](THIRD_PARTY_NOTICES.md)。
