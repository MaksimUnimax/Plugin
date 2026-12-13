"""Replay two authorized Ozon aggregates through the repository's isolated Starlark runner."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import subprocess


def main():
    parser = argparse.ArgumentParser()
    for name in ("reference", "observation", "jail", "runner"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    base = Path(__file__).resolve().parents[1]
    source = (base / "examples/ozon_active_watch.star").read_text()
    first, second = [json.loads(p.read_text()) for p in (args.reference, args.observation)]
    assert second["status"] == "PASS"
    assert first["at"] == second["reference_at"]
    assert datetime.fromisoformat(first["at"]) < datetime.fromisoformat(second["observed_at"])
    assert first["states"] == second["states"] and first["campaigns"] == second["campaigns"]
    active = first["states"]["CAMPAIGN_STATE_RUNNING"]
    assert active > 0
    # Archive replay only. Snapshot validity is relative to each original capture.
    def run(label, seq, minimum, expected, signal=False, **overrides):
        sample = first if seq == 1 else second
        data = dict(states=sample["states"], campaigns=sample["campaigns"], stream="archive-replay",
                    sequence=seq, minimum=minimum, fresh=True, complete=True)
        data.update(overrides)
        check = subprocess.run(
            [base / "runtime/starlark/run-trial.sh", args.jail, args.runner],
            input=json.dumps({"source": source, "input": data}), text=True,
            capture_output=True, timeout=15,
        )
        if check.returncode:
            raise RuntimeError((label, check.stdout[:300], check.stderr[:300]))
        out = json.loads(check.stdout)["result"]
        assert out["decision"] == expected and out["signal"] is signal, (label, out)
        if expected == "skip":
            assert "next" not in out
        else:
            assert out["next"] == dict(stream="archive-replay", sequence=seq, minimum=minimum, running=active)
        print(label, expected, signal, flush=True)
        return out.get("next")

    floor = active + 1
    print("Ozon", first["at"], second["observed_at"], "total", first["campaigns"], "running", active)
    run("first", 1, floor, "baseline")
    run("equal", 1, active, "baseline", notify_initial=True)
    state = run("opt-in", 1, floor, "initial_alert", True, notify_initial=True)
    updated = run("repeat-condition", 2, floor, "quiet", previous=state, notify_initial=True)
    run("duplicate", 2, floor, "skip", previous=updated)
    run("late", 1, floor, "skip", previous=updated)
    run("partial", 2, floor, "skip", previous=state, complete=False)
    run("expired", 2, floor, "skip", previous=state, fresh=False)
    run("changed-rule", 2, active, "skip", previous=state)
    run("other-stream", 2, floor, "skip", previous=state, stream="other-replay")


if __name__ == "__main__":
    main()
