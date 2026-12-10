"""Unified attachment motor: one set of keys drives both attachments."""
import ast
import asyncio
import time

import pytest

from app.code_generator import build_program
from app.controller import Controller, keys_to_attachments
from app.program_check import check_self_contained
from app.recorder import ALIGN_NOTE, Recorder, Sample
from app.route_model import ATTACH, Movement, Route
from hub import protocol as P
from tests.virtual_hub import VirtualHub
from tests.replay_observation import assert_attachment_path, observe_replay


# ---------------------------------------------------------------- keys
def test_either_key_pair_drives_both_attachments_the_same_way(settings):
    dps = int(1000 * 40 / 100)
    assert keys_to_attachments({"e"}, settings) == [dps, 0]          # off: independent
    settings.section("attachments")["unified"] = True
    for keys, expected in [({"e"}, dps), ({"x"}, dps), ({"q"}, -dps), ({"z"}, -dps),
                           ({"e", "x"}, dps), ({"q", "z"}, -dps), ({"q", "x"}, 0), ({"e", "q"}, 0),
                           (set(), 0)]:
        assert keys_to_attachments(keys, settings) == [expected, expected], keys


def test_setting_defaults_off_and_is_a_boolean(settings):
    assert settings.section("attachments")["unified"] is False
    with pytest.raises(ValueError, match="true or false"):
        settings.validated_update({"attachments": {"unified": "yes"}})


# ---------------------------------------------------------------- receiver
def test_receiver_runs_attachment_to_a_logical_position_and_acks(settings):
    assert P.PROTOCOL_VERSION >= 4  # P-position commands were introduced in protocol 4.
    assert P.cmd_align_attachment(7, 1, -120, 400) == "P 7 1 -120 400\n"
    hub = VirtualHub(settings)                       # both attachments inverted by default
    hub.config(0.0)
    hub.at(0.1, "Y 2\n")
    for k in range(3, 40):
        hub.at(0.1 + k * 0.05, P.cmd_heartbeat(k))   # the app keeps the watchdog fed
    hub.at(0.2, P.cmd_align_attachment(50, 1, 150, 400))
    hub.run(2.0)
    assert hub.acked(50, "P")
    assert abs(hub.telemetry()[-1][1].att2 - 150) <= 2           # logical frame
    assert abs(hub.physics.raw_position(3) + 150) <= 2           # physical: ATT_SIGN = -1
    assert hub.physics.attach[3]["vel"] == 0


def test_receiver_refuses_alignment_without_a_motor(settings):
    hub = VirtualHub(settings)
    motor = hub.runtime.modules["motor"]
    original = motor.relative_position

    def relative_position(p):
        if p == 3:                                   # port D unplugged
            raise OSError(19, "ENODEV")
        return original(p)
    motor.relative_position = relative_position
    hub.config(0.0)
    hub.at(0.2, P.cmd_align_attachment(9, 1, 100, 400))
    hub.run(0.6)
    assert not hub.acked(9, "P")
    assert any(line == "E no attachment 2" for _, line in hub.received)


def test_stop_cancels_an_alignment(settings):
    hub = VirtualHub(settings)
    hub.config(0.0)
    hub.at(0.2, P.cmd_align_attachment(5, 1, 900, 200))
    hub.at(0.4, P.cmd_stop(6))
    hub.run(1.0)
    assert hub.acked(6, "S") and not hub.acked(5, "P")
    assert hub.physics.attach[3]["vel"] == 0


# ---------------------------------------------------------------- recorder
def sample(t, att1, att2):
    return Sample(t, 0, 0, 0.0, 0.0, 0.0, (att1, att2), int(t * 100), int(t * 1000))


def test_recorder_writes_unified_moves_and_alignment_as_both_attachment_movements(settings):
    route = Route("u")
    rec = Recorder(route, settings)
    rec.start(sample(0.0, 0, 50))
    rec.on_alignment(sample(0.1, 0, 50), sample(0.5, 0, 1), 40)
    rec.on_attachment(0, True, 40, 0.6, signed_command=400, unified=True)
    for k, pos in enumerate([0, 40, 90, 130, 130, 130]):
        rec.on_sample(sample(0.6 + k * 0.1, pos, pos))
        if k == 3:
            rec.on_attachment(0, False, 40, 0.95, signed_command=0, unified=True)
    types = [m.type for m in route.movements]
    assert types == ["attachment_both", "attachment_both"]
    align, move = route.movements
    assert align.position == 0 and align.notes == ALIGN_NOTE and align.encoder["att_delta"] == -49
    assert move.position == 130 and move.port == "C" and move.notes != ALIGN_NOTE
    assert "attachment_both" in ATTACH and move.label == "Both attachments"


# ---------------------------------------------------------------- codegen + simulator
def unified_route():
    r = Route("Unified")
    r.add(Movement(type="attachment_both", port="C", position=0, speed=40, notes=ALIGN_NOTE))
    r.add(Movement(type="forward", distance_cm=5, speed=30))
    r.add(Movement(type="attachment_both", port="C", position=180, speed=40))
    return r


@pytest.mark.parametrize("signs", [(True, True), (False, True), (False, False)])
def test_export_runs_both_attachments_together_and_is_self_contained(settings, signs):
    settings.section("attachments").update(att1_inverted=signs[0], att2_inverted=signs[1])
    text = build_program(unified_route(), settings).text
    assert check_self_contained(text) == []
    tree = ast.parse(text)
    assert "attachments_together" in {n.name for n in tree.body if isinstance(n, ast.AsyncFunctionDef)}
    assert "if not await attachments_together(180, 40):" in text
    assert "Unified attachment motor" in text
    assert "motor.reset_relative_position(ATTACHMENT_1, 0)" in text or "attachment_startup(ATTACHMENT_1" in text
    observed = observe_replay(text, settings)
    for port, inverted in zip((2, 3), signs):
        assert_attachment_path(observed, port, [180], sign=-1 if inverted else 1)
    # Both shafts move concurrently, including opposite raw signs when one is inverted.
    assert any(all(30 < position * (-1 if inverted else 1) < 150
                   for position, inverted in zip(sample.attachments, signs)) for sample in observed.samples)


def test_export_lines_attachments_up_where_unified_mode_was_turned_on(settings):
    text = build_program(unified_route(), settings).text
    body = text[text.index("async def recorded_run"):]
    first = body.index("attachments_together(0, 40)")
    assert first < body.index("await drive(") < body.index("attachments_together(180, 40)")


def test_both_attachment_moves_follow_remapped_ports(settings):
    route = unified_route()
    settings.section("attachments").update(att1_port="A", att2_port="B")
    settings.section("hub").update(left_port="E", right_port="F")
    text = build_program(route, settings).text   # the recorded port letter does not matter
    assert "ATTACHMENT_1 = port.A" in text and "ATTACHMENT_2 = port.B" in text


# ---------------------------------------------------------------- controller (real-time simulator)
async def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(0.02)
    return False


async def hold(c, keys, secs):
    c.set_keys(keys)
    end = time.monotonic() + secs
    while time.monotonic() < end:
        await asyncio.sleep(0.05)
        c.keepalive()
    c.set_keys([])


@pytest.fixture
async def sim(settings, tmp_path):
    settings.path = tmp_path / "config.json"
    c = Controller(settings)
    await c.connect("sim")
    assert await wait_for(lambda: c.controls_enabled)
    yield c
    await c.disconnect()


async def test_turning_on_lines_attachment_2_up_with_attachment_1(sim):
    await hold(sim, ["e"], 0.4)                      # attachment 1 only
    assert await wait_for(lambda: sim.robot.telemetry.att1 > 80 and sim.last_att == [0, 0])
    await asyncio.sleep(0.2)
    t = sim.robot.telemetry
    assert abs(t.att2) <= 2 and t.att1 > 80
    result = await sim.set_unified(True)
    t = sim.robot.telemetry
    assert result["unified"] is True and abs(t.att2 - t.att1) <= 3
    assert sim.status_dict()["attachments"]["unified"] is True and not sim.aligning
    assert sim.settings.path.exists() and '"unified": true' in sim.settings.path.read_text()
    # Either key pair now moves both, the same way.
    start = sim.robot.telemetry
    await hold(sim, ["z"], 0.4)
    await asyncio.sleep(0.4)
    end = sim.robot.telemetry
    assert end.att1 < start.att1 - 60 and end.att2 < start.att2 - 60
    assert abs(end.att1 - end.att2) <= 12
    await sim.set_unified(False)
    before = sim.robot.telemetry
    await hold(sim, ["x"], 0.3)
    await asyncio.sleep(0.4)
    after = sim.robot.telemetry
    assert after.att2 > before.att2 + 40 and abs(after.att1 - before.att1) <= 3


async def test_unified_recording_stores_the_mode_and_one_movement(sim):
    await hold(sim, ["x"], 0.3)                      # attachment 2 away from attachment 1
    await asyncio.sleep(0.3)
    await sim.start_recording()                      # zeroes both: aligned
    await hold(sim, ["e"], 0.3)
    await asyncio.sleep(0.4)
    await sim.set_unified(True)                      # attachment 1 at ~+120, 2 at 0: aligns
    await hold(sim, ["q"], 0.3)
    await asyncio.sleep(0.6)
    sim.stop_recording()
    moves = sim.route.movements
    assert [m.type for m in moves] == ["attachment", "attachment_both", "attachment_both"]
    assert moves[1].notes == ALIGN_NOTE and abs(moves[1].position - moves[0].position) <= 2
    assert moves[2].position < moves[1].position
    assert sim.route.meta["unified_attachments"] is True
    program = build_program(sim.route, sim.settings).text
    observed = observe_replay(program, sim.settings)
    for port in (2, 3):
        assert_attachment_path(observed, port, [moves[1].position, moves[2].position], tolerance=4)
    assert abs(observed.before_return[2] - observed.before_return[3]) <= 4  # both inverted


async def test_missing_attachment_refuses_to_turn_on(sim, monkeypatch):
    real = sim._request_snapshot

    async def snapshot(robot):
        s = await real(robot)
        return s.__class__(**{**s.__dict__, "att": (s.att[0], P.NO_MOTOR)})
    monkeypatch.setattr(sim, "_request_snapshot", snapshot)
    with pytest.raises(ValueError, match=r"No motor found on attachment 2 \(port D\)"):
        await sim.set_unified(True)
    assert sim.settings.section("attachments")["unified"] is False and not sim.aligning


async def test_turning_on_needs_a_connection(settings):
    c = Controller(settings)
    with pytest.raises(ValueError, match="Connect"):
        await c.set_unified(True)
    assert (await c.set_unified(False)) == {"unified": False}


async def test_settings_dialog_cannot_flip_unified_while_connected(sim):
    with pytest.raises(ValueError, match="switch"):
        sim.save_settings({"attachments": {"unified": True}})


async def test_saved_setting_lines_up_again_on_connect(settings, tmp_path):
    settings.path = tmp_path / "config.json"
    settings.section("attachments")["unified"] = True
    c = Controller(settings)
    await c.connect("sim")
    try:
        assert await wait_for(lambda: c._unified_task is not None and c._unified_task.done(), timeout=5)
        assert c.settings.section("attachments")["unified"] is True
        await hold(c, ["e"], 0.3)
        await asyncio.sleep(0.4)
        t = c.robot.telemetry
        assert t.att1 > 40 and abs(t.att1 - t.att2) <= 12
    finally:
        await c.disconnect()
