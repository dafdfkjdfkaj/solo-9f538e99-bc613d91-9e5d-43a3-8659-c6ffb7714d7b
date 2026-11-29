"""Manual end-to-end check against a running service on :8000.

Runs two drills:
  * a fast-forward 600-second no-answer drill (must finish in a few wall s);
  * the original realtime mixed-behaviour drill (then hangs up if connected).
"""

import json
import os
import time
import urllib.request

BASE = os.environ.get("DRILL_BASE_URL", "http://127.0.0.1:8000")


def call(method: str, path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        BASE + path,
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    with urllib.request.urlopen(req) as resp:
        return json.load(resp)


def wait_terminal(drill_id: str, tries: int = 50, delay: float = 0.2) -> dict:
    snap = {}
    for _ in range(tries):
        time.sleep(delay)
        snap = call("GET", f"/api/drills/{drill_id}")
        if snap["status"] in ("connected", "no_answer", "failed", "ended"):
            break
    return snap


def print_snapshot(snap: dict) -> None:
    print(
        "mode:", snap.get("mode"),
        "status:", snap["status"],
        "connected:", snap["connected_extension"],
        "drill_seconds:", snap["elapsed_seconds"],
        "wall_seconds:", snap.get("wall_elapsed_seconds"),
    )
    if snap.get("failure_reason"):
        print("failure_reason:", snap["failure_reason"])
    for ext in snap["extensions"]:
        print(
            ext["extension"], ext["state"],
            "in_call=", ext["still_in_call"],
            "ring_observed=", ext["ring_seconds_observed"],
        )
    for entry in snap["signaling"]:
        print(
            entry["seq"], entry["at_seconds"], entry["direction"],
            entry["extension"], entry["start_line"],
        )


def fast_forward_case() -> None:
    print("== fast-forward: 600s ring, no answer ==")
    created = call(
        "POST",
        "/api/drills",
        {
            "extensions": [
                {"extension": "901", "ring_seconds": 600,
                 "behavior": "no_answer"},
                {"extension": "902", "ring_seconds": 20,
                 "behavior": "no_answer"},
            ],
            "total_limit_seconds": 700,
            "max_concurrent": 2,
            "mode": "fast_forward",
        },
    )
    snap = wait_terminal(created["drill_id"])
    print_snapshot(snap)
    assert snap["status"] == "no_answer"
    assert snap["wall_elapsed_seconds"] < 5
    phones = {item["extension"]: item for item in snap["extensions"]}
    assert phones["901"]["ring_seconds_observed"] == 600


def realtime_case() -> None:
    print("\n== realtime: mixed behaviours ==")
    created = call(
        "POST",
        "/api/drills",
        {
            "extensions": [
                {"extension": "101", "ring_seconds": 20,
                 "behavior": "answer", "answer_after_seconds": 8},
                {"extension": "102", "ring_seconds": 15, "behavior": "no_answer"},
                {"extension": "103", "ring_seconds": 10,
                 "behavior": "answer_on_cancel"},
            ],
            "total_limit_seconds": 60,
            "max_concurrent": 2,
            "mode": "realtime",
        },
    )
    snap = wait_terminal(created["drill_id"], tries=200, delay=0.5)
    print_snapshot(snap)
    if snap["status"] == "connected":
        final = call("POST", f"/api/drills/{created['drill_id']}/hangup")
        print("after hangup:", final["status"])


def main() -> None:
    fast_forward_case()
    realtime_case()


if __name__ == "__main__":
    main()
