"""Fast-forward drills: virtual clock over real UDP SIP."""

import asyncio
import time

import pytest

from app.drill import (
    MODE_FAST_FORWARD,
    Drill,
    PhoneSpec,
    _CallerProtocol,
)
from app.planner import ExtensionRing, make_plan


def make_ff_drill(
    specs: list[PhoneSpec],
    limit: int,
    capacity: int,
    **kwargs,
) -> Drill:
    plan = make_plan(
        [ExtensionRing(spec.extension, spec.ring_seconds) for spec in specs],
        limit,
        capacity,
    )
    return Drill(
        drill_id="ff",
        specs=specs,
        plan=plan,
        mode=MODE_FAST_FORWARD,
        **kwargs,
    )


async def wait_done(drill: Drill, timeout: float = 10.0) -> None:
    await asyncio.wait_for(drill.done.wait(), timeout=timeout)


async def test_long_ring_no_answer_completes_in_seconds_wall_clock() -> None:
    # The headline acceptance case: 600s of ringing decided within 5 wall
    # seconds, with the extension still recorded as ringing for 600 drill s.
    drill = make_ff_drill(
        [
            PhoneSpec("101", 600, "no_answer"),
            PhoneSpec("102", 30, "no_answer"),
        ],
        limit=700,
        capacity=2,
    )
    wall = time.monotonic()
    await drill.start()
    try:
        await wait_done(drill)
        wall_elapsed = time.monotonic() - wall
        snap = drill.snapshot()
        assert snap["status"] == "no_answer"
        assert snap["mode"] == "fast_forward"
        assert wall_elapsed < 5.0
        assert snap["wall_elapsed_seconds"] < 5.0
        # Virtual clock ran the full schedule.
        assert snap["elapsed_seconds"] == 601
        phones = {item["extension"]: item for item in snap["extensions"]}
        assert phones["101"]["ring_seconds_observed"] == 600
        assert phones["102"]["ring_seconds_observed"] == 30
        # Every signaling timestamp is a drill second, never wall clock.
        at = {entry["at_seconds"] for entry in snap["signaling"]}
        assert at <= {0.0, 30.0, 600.0}
        # Real UDP still carried the full cancel handshake.
        sent = [
            entry
            for entry in snap["signaling"]
            if entry["direction"] == "sent"
        ]
        cancels = [e for e in sent if e["start_line"].startswith("CANCEL")]
        acks = [e for e in sent if e["start_line"].startswith("ACK")]
        assert {e["extension"] for e in cancels} == {"101", "102"}
        assert {e["extension"] for e in acks} == {"101", "102"}
    finally:
        await drill.stop()


async def test_due_answer_same_second_takes_precedence_over_dial() -> None:
    # lane A: 101 rings 0-10 and answers at second 5
    # lane B: 102 rings 0-5, then 103 would be dialed at second 5
    # At second 5 the answer must be processed first and 103 never dialed.
    drill = make_ff_drill(
        [
            PhoneSpec("101", 10, "answer", 5),
            PhoneSpec("102", 5, "no_answer"),
            PhoneSpec("103", 8, "no_answer"),
        ],
        limit=30,
        capacity=2,
    )
    await drill.start()
    try:
        await wait_done(drill)
        snap = drill.snapshot()
        assert snap["status"] == "connected"
        assert snap["connected_extension"] == "101"
        phones = {item["extension"]: item for item in snap["extensions"]}
        assert phones["101"]["ring_seconds_observed"] == 5
        assert phones["101"]["still_in_call"] is True
        assert phones["103"]["dialed"] is False
        assert phones["103"]["leg_state"] == "skipped"
        # 102 was ringing concurrently and gets cancelled at the answer.
        assert phones["102"]["dialed"] is True
        sent = [
            entry
            for entry in snap["signaling"]
            if entry["direction"] == "sent"
        ]
        assert not any(entry["extension"] == "103" for entry in sent)
        assert any(
            entry["extension"] == "102"
            and entry["start_line"].startswith("CANCEL")
            for entry in sent
        )
        # The answer and its ACK share the answer's virtual second.
        answer_trace = [
            entry
            for entry in snap["signaling"]
            if entry["extension"] == "101"
            and (entry["start_line"].startswith("SIP/2.0 200")
                 or entry["start_line"].startswith("ACK"))
        ]
        assert {entry["at_seconds"] for entry in answer_trace} == {5.0}
    finally:
        await drill.stop()


async def test_receive_timeout_marks_drill_failed() -> None:
    drill = make_ff_drill(
        [
            PhoneSpec("101", 5, "no_answer"),
            PhoneSpec("102", 5, "no_answer"),
        ],
        limit=10,
        capacity=2,
        receive_timeout=0.3,
    )
    original = _CallerProtocol.datagram_received
    # Inbound loss: the phones still send, the caller never receives.
    _CallerProtocol.datagram_received = lambda self, data, addr: None
    await drill.start()
    try:
        await wait_done(drill)
        snap = drill.snapshot()
        assert snap["status"] == "failed"
        assert snap["failure_reason"]
        assert "receive timeout" in snap["failure_reason"]
    finally:
        _CallerProtocol.datagram_received = original
        await drill.stop()


async def test_fast_forward_hangup_sends_bye_and_ends() -> None:
    drill = make_ff_drill(
        [
            PhoneSpec("101", 8, "answer", 2),
            PhoneSpec("102", 6, "no_answer"),
        ],
        limit=20,
        capacity=2,
    )
    await drill.start()
    try:
        await wait_done(drill)
        snap = drill.snapshot()
        assert snap["status"] == "connected"
        assert await drill.hangup() is True
        after = drill.snapshot()
        assert after["status"] == "ended"
        assert all(not item["still_in_call"] for item in after["extensions"])
        assert any(
            entry["start_line"].startswith("BYE")
            for entry in after["signaling"]
            if entry["direction"] == "sent"
        )
    finally:
        await drill.stop()


async def test_answer_on_cancel_race_still_acked_and_byed() -> None:
    drill = make_ff_drill(
        [
            PhoneSpec("201", 10, "answer", 1),
            PhoneSpec("202", 6, "answer_on_cancel"),
        ],
        limit=20,
        capacity=2,
    )
    await drill.start()
    try:
        await wait_done(drill)
        snap = drill.snapshot()
        assert snap["status"] == "connected"
        assert snap["connected_extension"] == "201"
        phones = {item["extension"]: item for item in snap["extensions"]}
        assert phones["202"]["answered"] is True
        assert phones["202"]["still_in_call"] is False
        order = [
            entry["start_line"].split()[0]
            for entry in snap["signaling"]
            if entry["direction"] == "sent"
            and entry["extension"] == "202"
        ]
        assert order.index("CANCEL") < order.index("ACK") < order.index("BYE")
    finally:
        await drill.stop()


async def test_virtual_clock_does_not_advance_before_second_settles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drill = make_ff_drill(
        [
            PhoneSpec("301", 3, "no_answer"),
            PhoneSpec("302", 2, "no_answer"),
        ],
        limit=10,
        capacity=2,
    )
    seen: list[float] = []
    original = drill._drain

    async def spy(description, ready):
        seen.append(drill.virtual_time)
        return await original(description, ready)

    monkeypatch.setattr(drill, "_drain", spy)
    await drill.start()
    try:
        await wait_done(drill)
        # Every wait happens while the clock is parked on an integer second;
        # the clock only moves on after the current second's packets settle.
        assert seen
        assert all(value == int(value) for value in seen)
        assert drill.snapshot()["status"] == "no_answer"
    finally:
        await drill.stop()
