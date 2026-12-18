"""Render an offline comparison of three complete runs and audit the raw traces."""

from pathlib import Path
import argparse, json, sqlite3, csv
from collections import defaultdict

root = Path(__file__).resolve().parent


def load(folder):
    def read(name):
        return [json.loads(x) for x in (folder / name).read_text(encoding="utf-8").splitlines()]

    data = json.loads((folder / "summary.json").read_text())
    rows = read("cases.jsonl")
    history = read("task_events.jsonl")
    frames = read("can.jsonl")
    stages = defaultdict(list)
    for event in read("stage_events.jsonl"):
        stages[event["trace_id"], event["stage"]].append(event)
    with sqlite3.connect((folder / "runtime.sqlite3").as_uri() + "?mode=ro", uri=True) as db:
        runs = db.execute("select task_id,target_id,outcome,error_code from task_runs").fetchall()
    assert sorted(runs) == sorted((x["task"], x["target"], x["outcome"], x["error"]) for x in rows)
    assert sorted(runs) == sorted(
        (x["task_id"], x["target_id"], x["outcome"], x["error_code"]) for x in history
    )
    assert len(set(x["task"] for x in rows)) == len(rows) == 105
    assert rows[0]["terminal_ns"] < rows[1]["submitted_ns"]
    for x in rows:
        if "stop_id" not in x:
            continue

        def mark(stage):
            (event,) = stages[x["task"], stage]
            return event

        assert mark("can_stop_sent")["timestamp_ns"] == x["stop_ns"]
        assert mark("cancel_requested")["timestamp_ns"] == x["cancel_ns"]
        assert x["trigger_ns"] <= x["cancel_ns"] <= x["stop_ns"]
        sid = x["stop_id"]
        wire = [d["frame"] for d in frames if d["id"] == sid]
        expected = [f"100#01{sid:04x}ff{x['command']:08x}"]
        if x["scenario"] == "loss":
            assert x["error"] == 204 and not stages[x["task"], "can_stop_acked"]
        else:
            expected.append(f"101#01{sid:04x}0003000000")
            assert x["executing_observed_ns"] < x["trigger_ns"] and x["outcome"] == 1
            assert mark("can_stop_acked")["timestamp_ns"] == x["ack_ns"] <= x["terminal_ns"]
            assert (x["ack_ns"] - x["trigger_ns"]) / 1e6 == x["trigger_to_ack_ms"]
        assert expected == wire
        x["frames"] = wire
    batch = [x for x in rows if x["scenario"] == "batch"]
    assert len(batch) == data["count"] == 100
    with (folder / "batch.csv").open() as f:
        assert [float(x["trigger_to_ack_ms"]) for x in csv.DictReader(f)] == [
            x["trigger_to_ack_ms"] for x in batch
        ]
    for k, m in data["metrics"].items():
        vals = sorted(x[k] for x in batch)
        assert (vals[49], vals[94], vals[-1]) == (m["p50"], m["p95"], m["maximum"])
    print(
        folder.name,
        data["metrics"]["trigger_to_ack_ms"],
        sum(r["trigger_to_ack_ms"] >= 1000 for r in batch),
    )
    assert (
        data["status"] == "PASS"
        and data["outer_cancel_ms"] == 3000
        and data["transport"] == "AF_UNIX"
    )
    assert (
        data["revision"]
        == json.loads((root.parents[1] / "config/upstream.json").read_text())["commit"]
    )
    assert [x["scenario"] for x in rows] == ["switch", "complete", "complete", "stop"] + [
        "batch"
    ] * 100 + ["loss"]
    assert rows[1]["target"] == "home" and rows[1]["outcome"] == 0
    # Keep only relative times and protocol evidence. B shares A's origin.
    public = []
    for i, x in enumerate(rows):
        origin = rows[0]["trigger_ns"] if i == 1 else x.get("trigger_ns", x["submitted_ns"])
        item = {
            k: x[k]
            for k in ("scenario", "command", "stop_id", "frames", "trigger_to_ack_ms")
            if k in x
        }
        for k in (
            "submitted_ns",
            "executing_observed_ns",
            "trigger_ns",
            "cancel_ns",
            "stop_ns",
            "ack_ns",
            "terminal_ns",
        ):
            if k in x:
                item[k] = x[k] - origin
        item["task"] = x["task"].split("-", 1)[1]
        public.append(item)
    return dict(
        meta={k: data[k] for k in ("metrics", "revision", "poll_ms", "transport")}, rows=public
    ), data.get("recheck", False)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Do not disable trace verification with -O")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs=3, type=Path, help="baseline, recheck 25 ms, recheck 5 ms")
    parser.add_argument(
        "--output", type=Path, default=root.parents[1] / "runs/interrupt-lab/demo.html"
    )
    args = parser.parse_args()
    checked = [load(k.resolve()) for k in args.folders]
    assert [(mode, g["meta"]["poll_ms"]) for g, mode in checked] == [
        (False, 25),
        (True, 25),
        (True, 5),
    ]
    template = (root / "demo.html").read_text(encoding="utf-8")
    marker = '<script type="application/json" id="measurements">\n'
    first = template.index(marker) + len(marker)
    last = template.index("</script>", first)
    data = (
        json.dumps([g for g, _ in checked], ensure_ascii=False, separators=(",", ":"))
        .replace("},{", "},\n{")
        .replace("<", "\\u003c")
    )
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(
        template[:first] + data + "\n" + template[last:], encoding="utf-8", newline="\n"
    )
    print(args.output)
