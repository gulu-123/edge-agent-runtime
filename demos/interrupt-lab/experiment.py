"""Replay with local datagrams or an explicitly selected idle vcan0. Every timestamp used for latency is CLOCK_MONOTONIC on one VM."""

import argparse
import csv
import json
import math
import os
from pathlib import Path
import random
import select
import socket
import sqlite3
import struct
import subprocess
import time
import uuid
import platform
import tempfile

import rclpy
from rclpy.action import ActionClient
from action_msgs.msg import GoalStatus
from diagnostic_msgs.msg import DiagnosticArray
from std_msgs.msg import Bool
from robot_task_interfaces.action import ExecuteWorkflow

now = time.monotonic_ns
root = Path(__file__).resolve().parents[2]
ws = root / "repo/ros2_ws"
overlay = root / "cache/interrupt-lab"
parser = argparse.ArgumentParser()
parser.add_argument("--count", type=int, default=100)
parser.add_argument("--poll", type=int, default=25)
parser.add_argument("--manual", action="store_true", help="press Enter to replace running A with B")
parser.add_argument(
    "--vcan",
    dest="local",
    action="store_false",
    help="use idle vcan0 instead of private Unix datagrams",
)
parser.add_argument("--recheck", action="store_true", help="use the experimental executor overlay")
args = parser.parse_args()
if not (1 <= args.count <= 500 and 1 <= args.poll <= 100):
    parser.error("invalid count or poll")
key = uuid.uuid4().hex[:8]
run = (root / "runs/interrupt-lab") / (time.strftime("%Y%m%d-%H%M%S") + "-" + key)
run.mkdir(parents=True)
print("RUN", run)
db = run / "runtime.sqlite3"
events = run / "task_events.jsonl"
stages = run / "stage_events.jsonl"
processes = []
rng = random.Random(42)


def verify(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def record(name, data):
    with (run / name).open("a") as f:
        print(json.dumps(data, ensure_ascii=False), file=f)


def read(path):
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def launch(pkg, *params, label=None):
    prefix = overlay if args.local and pkg in ("device_bridge", "virtual_can_device") else ws
    if args.recheck and pkg == "task_executor":
        prefix = overlay
    exe = prefix / "install" / pkg / "lib" / pkg / (pkg + "_node")
    with (run / ((label or pkg) + ".log")).open("ab") as log:
        p = subprocess.Popen([exe, "--ros-args", *params], stdout=log, stderr=log)
    processes.append(p)
    return p


def stop(p):
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=4)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
    processes.remove(p)


def wait(test, seconds, what):
    end = time.monotonic() + seconds
    while not test():
        verify(time.monotonic() < end, "Timeout: " + what)
        for p in processes:
            verify(p.poll() is None, f"Process exited: {p.args[0]}")
        rclpy.spin_once(node, timeout_sec=0.01)


def resolve(future):
    wait(future.done, 5, "ROS action")
    return future.result()


def device(mode):
    global virtual
    if virtual:
        stop(virtual)
        if args.local:
            (Path(os.environ["LAB_DGRAM"]) / "device").unlink(missing_ok=True)
    name = "virtual-" + mode + "-" + str(now())
    virtual = launch(
        "virtual_can_device",
        "-p",
        "interface_name:=vcan0",
        "-p",
        "mode:=" + mode,
        "-p",
        "delay_ms:=60",
        label=name,
    )
    wait(lambda: "Ready on vcan0" in (run / (name + ".log")).read_text(), 4, "virtual device")


def receive():
    frame, length, data = struct.unpack("=IB3x8s", bus.recv(16))
    stamp = now()
    verify(length == 8 and data[0] == 1 and frame in [0x100, 0x101, 0x102], "foreign frame")
    ident = int.from_bytes(data[1:3], "big")
    record("can.jsonl", dict(observed_ns=stamp, frame=f"{frame:X}#{data.hex()}", id=ident))
    return frame, ident, data[3], int.from_bytes(data[4:], "big")


def submit(name, target, kind):
    task = key + "-" + name
    goal = ExecuteWorkflow.Goal()
    goal.task_id = goal.request_id = task
    goal.workflow_id, goal.target_id = "single_task", target
    goal.allowed_duration.sec = 60 if args.manual else 5
    start = now()
    handle = resolve(client.send_goal_async(goal))
    verify(handle.accepted, f"{task} rejected")
    result = handle.get_result_async()
    row = dict(
        task=task,
        target=target,
        scenario=kind,
        submitted_ns=start,
        uuid=bytes(handle.goal_id.uuid).hex(),
    )
    frames = []
    until = time.monotonic() + 3
    while time.monotonic() < until:
        if not select.select([bus], [], [], 0.1)[0]:
            continue
        msg = receive()
        frames.append(msg)
        if kind == "loss" or (msg[0] == 0x102 and msg[2] == 1):
            break
    verify(
        frames and frames[0][0] == 0x100 and frames[0][2:] == (1, 42 if target == "dock_a" else 0),
        f"No matching application command: {frames}",
    )
    cmd = frames[0][1]
    row["command"] = cmd
    if kind != "loss":
        verify(
            [(i, j, k) for i, j, k, _ in frames]
            == [(256, cmd, 1), (257, cmd, 0), (258, cmd, 0), (258, cmd, 1)],
            f"Missing ACK/ACCEPTED/EXECUTING: {frames}",
        )
        row["executing_observed_ns"] = now()
    if kind != "batch":
        print(task, "WAIT_ACK" if kind == "loss" else "EXECUTING", "command_id", cmd)
    return handle, result, row


def close_task(result, row, expected):
    wrapped = resolve(result)
    row.update(
        terminal_ns=now(),
        outcome=wrapped.result.outcome,
        error=wrapped.result.error_code,
        status=wrapped.status,
        message=wrapped.result.message,
    )
    record("workflow.jsonl", row)
    verify((row["outcome"], row["error"], row["status"]) == expected, str(row))
    task = row["task"]
    with sqlite3.connect(db) as con:
        wait(
            lambda: con.execute(
                "SELECT target_id,outcome,error_code FROM task_runs WHERE task_id=?", (task,)
            ).fetchall()
            == [(row["target"], *expected[:2])],
            2,
            "SQLite terminal event",
        )
    hits = [e for e in read(events) if e["task_id"] == task]
    verify(
        len(hits) == 1
        and (hits[0]["target_id"], hits[0]["outcome"], hits[0]["error_code"])
        == (row["target"], *expected[:2]),
        f"TaskEvent mismatch: {task}",
    )
    tail = []
    while select.select([bus], [], [], 0)[0]:
        tail.append(receive())
    return tail


def completed(name, target):
    _, future, row = submit(name, target, "complete")
    frames = close_task(future, row, (0, 0, GoalStatus.STATUS_SUCCEEDED))
    verify(frames == [(258, row["command"], 2, 0)], f"Missing completion: {frames}")
    print(row["task"], "COMPLETED/0")
    record("cases.jsonl", row)
    return row


def interrupt(name, kind):
    handle, future, row = submit(name, "dock_a", kind)
    loss = kind == "loss"
    if args.manual and kind == "switch":
        print(
            "A is EXECUTING. Press Enter within 20 seconds to request B (home): ",
            end="",
            flush=True,
        )
        import sys

        if not select.select([sys.stdin], [], [], 20)[0] or not sys.stdin.readline():
            resolve(handle.cancel_goal_async())
            resolve(future)
            raise RuntimeError("No input, requested cancellation of A without submitting B")
    else:
        time.sleep(rng.uniform(0.03, 0.15) if kind == "batch" else 0.12)
    row["input"] = "home" if kind == "switch" else "STOP"
    row["trigger_ns"] = now()
    pending = handle.cancel_goal_async()
    record("trigger.jsonl", row)
    reply = resolve(pending)
    verify(
        reply.return_code == 0 and [g.goal_id for g in reply.goals_canceling] == [handle.goal_id],
        "Cancel not accepted for the active UUID",
    )
    tail = close_task(
        future,
        row,
        (2, 204, GoalStatus.STATUS_ABORTED) if loss else (1, 0, GoalStatus.STATUS_CANCELED),
    )
    task = row["task"]
    trace = [e for e in read(stages) if e["trace_id"] == task]
    verify(
        len({e["host_id"] for e in trace}) == 1
        and all(e["clock_id"] == "monotonic" for e in trace),
        "mixed clocks",
    )

    def mark(stage):
        hits = [e for e in trace if e["stage"] == stage]
        verify(len(hits) == 1, f"{task}: {stage} count {len(hits)}")
        return hits[0]

    verify(
        json.loads(mark("can_receive")["extra_json"])["command_id"] == row["command"], "wrong trace"
    )
    cancel = mark("cancel_requested")["timestamp_ns"]
    stop_event = mark("can_stop_sent")
    sent = stop_event["timestamp_ns"]
    ids = json.loads(stop_event["extra_json"])
    sid = ids["stop_command_id"]
    verify(ids["original_command_id"] == row["command"] and sid >= 32768, "STOP ID mismatch")
    frames = [(256, sid, 255, row["command"])]
    if not loss:
        frames.append((257, sid, 0, 3 << 24))
    verify(tail == frames, f"STOP wire evidence differs: {tail}")
    t0 = row["trigger_ns"]
    verify(t0 <= cancel <= sent <= row["terminal_ns"], "invalid time order")
    row.update(
        cancel_ns=cancel,
        stop_ns=sent,
        stop_id=sid,
        trigger_to_cancel_ms=(cancel - t0) / 1e6,
        cancel_to_stop_ms=(sent - cancel) / 1e6,
        trigger_to_stop_ms=(sent - t0) / 1e6,
        terminal_ms=(row["terminal_ns"] - t0) / 1e6,
    )
    if loss:
        verify(not any(e["stage"] == "can_stop_acked" for e in trace), "unexpected ACK")
        print(task, "SAFE_STOP/204 | no STOP ACK | terminal %.3f ms" % row["terminal_ms"])
    else:
        ack = mark("can_stop_acked")
        end = ack["timestamp_ns"]
        verify(
            json.loads(ack["extra_json"]) == ids and sent <= end <= row["terminal_ns"],
            "wrong STOP ACK",
        )
        row.update(
            ack_ns=end,
            stop_to_ack_ms=(end - sent) / 1e6,
            trigger_to_ack_ms=(end - t0) / 1e6,
            cancel_to_ack_ms=(end - cancel) / 1e6,
        )
        print(
            task,
            f"STOP #{sid} -> STOPPED -> CANCELED/0 | input to ACK {row['trigger_to_ack_ms']:.3f} ms",
        )
    record("cases.jsonl", row)
    return row


def statistics(rows):
    result = {}
    for metric in [k for k in rows[0] if k.endswith("_ms")]:
        values = sorted(x[metric] for x in rows)
        result[metric] = dict(
            p50=values[math.ceil(len(values) * 0.5) - 1],
            p95=values[math.ceil(len(values) * 0.95) - 1],
            maximum=max(values),
        )
    with (run / "batch.csv").open("w") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return result


def suite():
    global virtual
    virtual = None
    device("completion_never_finishes")
    stage = ["-p", f"stage_event_log_path:={stages}"]
    launch("runtime_history", "-p", f"database_path:={db}")
    launch(
        "runtime_monitor", "--params-file", ws / "src/runtime_monitor/config/runtime_monitor.yaml"
    )
    launch(
        "device_bridge",
        "--params-file",
        ws / "src/device_bridge/config/device_bridge.yaml",
        "-p",
        "completion_states_enabled:=true",
        "-p",
        f"receive_poll_ms:={args.poll}",
        *stage,
    )
    launch(
        "task_executor",
        "--params-file",
        ws / "src/task_executor/config/targets.yaml",
        "-p",
        f"task_event_capture_path:={events}",
        *stage,
    )
    launch("task_orchestrator", "-p", "cancel_timeout_ms:=3000")
    wait(lambda: all(ready.values()) and client.server_is_ready(), 25, "runtime ready")
    old = interrupt("switch-A", "switch")
    device("completion")
    new = completed("switch-B", "home")
    verify(new["submitted_ns"] > old["terminal_ns"], "overlapping A/B")
    if args.manual:
        return
    completed("normal", "dock_a")
    device("completion_never_finishes")
    interrupt("stop", "stop")
    rows = [interrupt(f"batch-{i+1:03}", "batch") for i in range(args.count)]
    metrics = statistics(rows)
    device("drop_stop_ack")
    interrupt("missing", "loss")
    verify(len(read(events)) == args.count + 5, "unexpected terminal event count")
    with sqlite3.connect(db) as conn:
        verify(
            conn.execute("SELECT count(*) FROM task_runs").fetchone()[0] == args.count + 5,
            "history count",
        )
    report = dict(
        status="PASS",
        count=len(rows),
        metrics=metrics,
        poll_ms=args.poll,
        recheck=args.recheck,
        kernel=platform.release(),
        outer_cancel_ms=3000,
        seed=42,
        transport="AF_UNIX" if args.local else "vcan0",
        revision=subprocess.check_output(
            ["git", "-C", str(ws), "rev-parse", "HEAD"], text=True
        ).strip(),
    )
    (run / "summary.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    if args.local:
        tmp = tempfile.TemporaryDirectory(prefix="interrupt-")
        os.environ["LAB_DGRAM"] = tmp.name
        bus = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        bus.bind(tmp.name + "/tap")
        print("Test transport: AF_UNIX datagrams, not SocketCAN")
    else:
        info = json.loads(subprocess.check_output(["ip", "-j", "-d", "link", "show", "vcan0"]))[0]
        verify(
            info["linkinfo"]["info_kind"] == "vcan" and "UP" in info["flags"],
            "active virtual CAN required",
        )
        bus = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
        bus.bind(("vcan0",))
        verify(not select.select([bus], [], [], 0.3)[0], "vcan0 is busy")
    rclpy.init(args=[])
    node = rclpy.create_node("interrupt_lab_" + key)
    client = ActionClient(node, ExecuteWorkflow, "execute_workflow")
    ready = dict(runtime=False, history=False)
    node.create_subscription(Bool, "/runtime/ready", lambda m: ready.update(runtime=m.data), 1)

    def diagnostics(msg):
        if any(s.name == "runtime/history" for s in msg.status):
            ready["history"] = True

    node.create_subscription(DiagnosticArray, "/diagnostics", diagnostics, 10)
    try:
        suite()
    finally:
        for p in processes[::-1]:
            stop(p)
        bus.close()
        if args.local:
            tmp.cleanup()
        client.destroy()
        node.destroy_node()
        rclpy.shutdown()
