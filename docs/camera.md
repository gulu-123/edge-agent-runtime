# 真实视觉接入与 JPEG 回放

[返回项目首页](../README.md) · [验证记录](validation.md) · [常见问题](troubleshooting.md)

板端推送图像，中转端转发字节，Ubuntu 端完成检测和任务执行。以下步骤只用于视觉链路。
如果只想验证运行中的取消请求，见 [Edge Agent RT Demo](../demos/interrupt-lab/README.md)。

## 环境

- 运行端：Ubuntu 24.04、ROS 2 Jazzy、Python 3.10+、C++17、Linux `vcan`。
- 板端：可正常预览的 OV5695 驱动、GStreamer 的 `v4l2src/videorate/videoscale/jpegenc/fdsink`、SSH 服务。
- 中转端：Python 3.10+ 与 OpenSSH 客户端，支持 Windows，也可在 Linux 使用。
- 运行端可以是 VMware Linux 虚拟机，实时输入通过现有 SSH 连接传输。

本版保留板端 Buildroot。运行端的 ROS 2 Jazzy 需要单独安装，下面的脚本不负责刷机或安装 ROS 本体。

## 构建与上游 E2E

在 Ubuntu 运行端执行：

```bash
git clone https://github.com/gulu-123/edge-agent-runtime.git
cd edge-agent-runtime
bash scripts/install-deps.sh
bash scripts/build-test.sh
bash scripts/setup-vcan.sh
bash scripts/demo.sh
```

`install-deps.sh` 使用 sudo 安装依赖，通过官方 rosdistro 的 Git 副本建立本地 rosdep 索引。
`build-test.sh` 构建和测试固定版本的上游，再构建本仓库适配器。编译并行度默认 2，可通过
`CMAKE_BUILD_PARALLEL_LEVEL` 调整。脚本不会重置已有的不同版本上游 checkout。

进入开发环境：

```bash
source scripts/env.sh
```

### 用图片触发任务

```bash
bash scripts/run-image.sh /absolute/path/to/marker-photo.png
```

图片使用 `DICT_4X4_50`。上游默认映射为 ID 10 → `single_task/dock_a`、
ID 20 → `ready_then_task/home`。未配置 ID 可以被检测，但不触发任务。

### 连续视觉验收

1. 确认板子可取图。默认采集 `/dev/video1`，它必须实际对应可用的 ISP 输出，按自己的板卡调整配置。
2. 在中转端分别确认能用现有 SSH 密钥登录板子和运行端，并核实已保存的主机指纹。
3. 将本仓库放到中转端，复制配置示例并填写自己的连接信息：

```bash
mkdir -p config/local
cp config/relay.example.json config/local/relay.local.json
```

4. 在中转端运行：

```bash
python scripts/relay_live.py --config config/local/relay.local.json
```

Windows PowerShell 也可使用：

```powershell
powershell -File .\scripts\start-live.ps1
```

5. 使用手机屏幕或纸张展示 **DICT_4X4_50、ID 10**：
   - 放入并保持至少 5 秒：产生第一次任务，持续展示不重复触发。
   - 完全移开至少 3 秒：等待无映射标记的连续帧。
   - 再放回并保持至少 5 秒：产生第二次任务，验收自动结束。

该入口是有时限的两次展示实验，默认最长约五分钟，其验收预期固定为 ID 10 与 `dock_a`。
底层的 ID 20 映射仍可用，但不属于这个验收场景。`run-live.sh` 是接收端，需要 MJPEG stdin，
不单独作为摄像头启动器使用。

### 无摄像头回放

Linux 已启用 `vcan0` 并构建完成后：

```bash
source scripts/env.sh
python3 tests/replay_smoke.py
```

回放在内存中生成标记图像，验证同一输入适配器和任务链路，不代表实体相机测试。


## 运行记录

每次视觉验证在 `runs/<时间戳>/` 保存阶段日志、TaskEvent、CAN 报文和 SQLite。
连续流还会记录帧号、标记 ID 和提交标志。中转端的连接配置只保存在 `config/local/`。
