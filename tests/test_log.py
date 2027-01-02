import json, types
import pytest
from homeassistant.helpers import area_registry as ar
from datetime import timedelta
from homeassistant.core import Context
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from custom_components.plejd_panel import activity, api, site
from custom_components.plejd_panel import plejd_words as words

def _scene(scene_id, title, kind):
    return {"sceneId": scene_id, "title": title, "settings": json.dumps({"SceneType": kind})}


# Made-up site data in the shape hass-plejd holds it.
SITE = {
    "scenes": [
        _scene("fade", "Fade Test", "TimeEventScene"),
        _scene("dusk", "Dusk", "AstroEventScene"),
        _scene("alloff", "All Off", "TimeEventScene"),
        _scene("mood", "Mood", "CreatedByUser"),
    ],
    "timeEvents": [{"sceneId": "fade", "fadeTime": 120}, {"sceneId": "alloff", "fadeTime": 0}],
    "astroEvents": [{"sceneId": "dusk", "fadeTime": 300}],
    "outputSettings": [],
}
SID = "fade"


async def setup(hass, end_only=False, lamps=("golv",), dimmable=None):
    reg = er.async_get(hass)
    steps = [{"sceneId": SID, "deviceId": n, "output": 0, "state": "On", "value": 255} for n in lamps]
    raw = {**SITE, "sceneSteps": steps}
    hass.data["plejd"] = {"x": types.SimpleNamespace(manager=types.SimpleNamespace(cloud=types.SimpleNamespace(_details_raw=raw)))}
    ids = {}
    for n in lamps:
        e = reg.async_get_or_create("light", "plejd", f"{n}:O:0", suggested_object_id=n)
        ids[n] = e.entity_id
        dim = dimmable is None or n in dimmable
        attrs = {"supported_color_modes": ["brightness" if dim else "onoff"]}
        hass.states.async_set(e.entity_id, "off", attrs)
    on = reg.async_get_or_create("event", "plejd", f"{SID}:activated", suggested_object_id="act", original_name="Fade Test activated")
    off = reg.async_get_or_create("event", "plejd", f"{SID}:deactivated", suggested_object_id="deact", original_name="Fade Test deactivated")
    for e in (on, off):
        hass.states.async_set(e.entity_id, "unknown")
    entry = MockConfigEntry(domain="plejd_panel", data={}, options={"fade_end_only": end_only})
    entry.add_to_hass(hass)
    log = activity.PlejdActivityLog(hass, entry)
    await log.async_load()
    log.async_start()
    return log, ids, on.entity_id, off.entity_id


def lamp(hass, entity_id, pct, context=None):
    attrs = {k: v for k, v in hass.states.get(entity_id).attributes.items() if k != "brightness"}
    if pct is None:
        hass.states.async_set(entity_id, "off", attrs, context=context)
    else:
        hass.states.async_set(entity_id, "on", {**attrs, "brightness": round(pct * 255 / 100)}, context=context)


async def wait(hass, freezer, seconds):
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def fire(hass, event, kind):
    hass.states.async_set(event, dt_util.utcnow().isoformat(), {"event_type": kind})
    await hass.async_block_till_done()


def rows(log):
    return [(e["type"], e["state"], e.get("from"), e.get("to"), e.get("brightness"), e["source"]["kind"]) for e in log.entries]


async def run(hass, freezer, log, ids, event, kind, steps):
    await fire(hass, event, kind)
    for after, name, pct in steps:
        await wait(hass, freezer, after)
        lamp(hass, ids[name], pct)
        await hass.async_block_till_done()


async def test_full_rows(hass, freezer):
    await wait(hass, freezer, 100)
    log, ids, on, off = await setup(hass)
    await run(hass, freezer, log, ids, on, "activated", [(0, "golv", 1), (10, "golv", 8), (10, "golv", 30), (60, "golv", 70), (41, "golv", 100)])
    assert not [e for e in log.entries if str(e["state"]).startswith("check")]
    await wait(hass, freezer, 25)
    assert all(e["source"]["name"] == "Fade Test (on)" for e in log.entries)
    assert rows(log)[:2] == [("state", "on", None, None, 1, "plejd_schedule"), ("dim", "on", 1, 100, None, "plejd_schedule")]
    assert log.entries[-1]["state"] == "check: 1 of 1 as expected", log.entries[-1]
    log.entries.clear()
    # off fade, as the user's lamp reports it
    await run(hass, freezer, log, ids, off, "deactivated", [(2, "golv", 0), (119, "golv", None)])
    await wait(hass, freezer, 25)
    assert rows(log)[:2] == [("dim", "on", 100, 0, None, "plejd_schedule"), ("state", "off", None, None, None, "plejd_schedule")], rows(log)
    assert log.entries[-1]["state"] == "check: 1 of 1 as expected"
    await log.async_stop()


async def test_end_only(hass, freezer):
    await wait(hass, freezer, 100)
    log, ids, on, off = await setup(hass, end_only=True, lamps=("golv", "tree"), dimmable={"golv"})
    await fire(hass, on, "activated")
    lamp(hass, ids["tree"], 100); lamp(hass, ids["golv"], 0); await hass.async_block_till_done()
    await wait(hass, freezer, 60); lamp(hass, ids["golv"], 50); await hass.async_block_till_done()
    await wait(hass, freezer, 60); lamp(hass, ids["golv"], 100); await hass.async_block_till_done()
    assert [e["entity_id"] for e in log.entries] == [ids["tree"]]  # not dimmable: logged at once
    await wait(hass, freezer, 25)
    golv = [e for e in log.entries if e["entity_id"] == ids["golv"]]
    assert [(e["state"], e["brightness"], e["source"]["kind"]) for e in golv] == [("on", 100, "plejd_schedule")]
    assert any(e["state"] == "check: 2 of 2 as expected" for e in log.entries), rows(log)
    log.entries.clear()
    await run(hass, freezer, log, ids, off, "deactivated", [(2, "golv", 0), (0, "tree", None), (119, "golv", None)])
    await wait(hass, freezer, 25)
    golv = [e for e in log.entries if e["entity_id"] == ids["golv"]]
    assert [(e["type"], e["state"], e["source"]["kind"]) for e in golv] == [("state", "off", "plejd_schedule")], rows(log)
    await log.async_stop()


async def test_interrupted(hass, freezer):
    await wait(hass, freezer, 100)
    log, ids, on, off = await setup(hass, lamps=("a", "b", "c", "d"))
    await wait(hass, freezer, 70)  # past the start-up quiet period
    await fire(hass, on, "activated")
    for n in ids:
        lamp(hass, ids[n], 1)
    await wait(hass, freezer, 30)
    for n in ids:
        lamp(hass, ids[n], 30)
    await hass.async_block_till_done()
    # a: switched off outside HA; b: set from HA
    lamp(hass, ids["a"], None)
    ctx = Context(user_id="u1")
    hass.bus.async_fire("call_service", {"domain": "light", "service": "turn_on"}, context=ctx)
    await hass.async_block_till_done()
    lamp(hass, ids["b"], 80, ctx)
    # c: button press with a level going the wrong way
    await wait(hass, freezer, 1)  # a press right after a's change would be taken as its cause
    btn = er.async_get(hass).async_get_or_create("event", "plejd", "btn:B:0", suggested_object_id="btn")
    hass.states.async_set(btn.entity_id, "unknown")
    await fire(hass, btn.entity_id, "press")
    lamp(hass, ids["c"], 10)
    await wait(hass, freezer, 30)
    # d keeps fading, although a button somewhere was pressed
    await fire(hass, btn.entity_id, "press")
    lamp(hass, ids["d"], 100)
    await wait(hass, freezer, 90)
    last = {e["entity_id"]: e for e in log.entries if not str(e["state"]).startswith("check")}
    assert last[ids["a"]]["source"]["kind"] == "external" and last[ids["a"]]["state"] == "off"
    assert last[ids["b"]]["source"]["kind"] == "user"
    assert last[ids["c"]]["source"]["kind"] == "plejd_input"
    assert last[ids["d"]]["source"]["kind"] == "plejd_schedule" and last[ids["d"]]["to"] == 100
    assert log.entries[-1]["state"] == "check: 1 of 1 as expected", log.entries[-1]
    await log.async_stop()


async def test_schedules_from_site_data(hass, freezer):
    log, *_ = await setup(hass)
    assert site.schedule_of(hass, "fade") == (True, 120)
    assert site.schedule_of(hass, "dusk") == (True, 300)
    assert site.schedule_of(hass, "alloff") == (True, 0)
    assert site.schedule_of(hass, "mood") == (False, 0)
    await log.async_stop()


async def test_options_flow(hass):
    entry = MockConfigEntry(domain="plejd_panel", data={})
    entry.add_to_hass(hass)
    from custom_components.plejd_panel.config_flow import PlejdPanelConfigFlow
    flow = PlejdPanelConfigFlow.async_get_options_flow(entry)
    flow.hass, flow.handler = hass, entry.entry_id
    form = await flow.async_step_init()
    assert form["step_id"] == "init"
    done = await flow.async_step_init({"fade_end_only": True})
    assert done["data"] == {"fade_end_only": True}


async def test_level_that_ends_where_it_began(hass, freezer):
    """A lamp already on at the target: the level leaves it and comes back."""
    await wait(hass, freezer, 100)
    log, ids, on, off = await setup(hass)
    lamp(hass, ids["golv"], 100)
    await wait(hass, freezer, 100)
    log.entries.clear()
    await run(hass, freezer, log, ids, on, "activated", [(75, "golv", 40), (40, "golv", 100)])
    await wait(hass, freezer, 60)
    golv = [e for e in log.entries if e["entity_id"] == ids["golv"]]
    assert [(e["type"], e["state"], e["brightness"], "from" in e, "to" in e) for e in golv] == [("state", "on", 100, False, False)], golv
    await log.async_stop()


async def test_second_report_after_on(hass, freezer):
    await wait(hass, freezer, 100)
    log, ids, on, off = await setup(hass)
    await wait(hass, freezer, 70)
    btn = er.async_get(hass).async_get_or_create("event", "plejd", "btn:B:0", suggested_object_id="btn")
    hass.states.async_set(btn.entity_id, "unknown")
    await fire(hass, btn.entity_id, "press")
    lamp(hass, ids["golv"], 1)
    await wait(hass, freezer, 2)
    lamp(hass, ids["golv"], 80)
    await hass.async_block_till_done()
    assert [(e["type"], e["source"]["kind"]) for e in log.entries] == [("state", "plejd_input"), ("dim", "plejd_input")], rows(log)
    await wait(hass, freezer, 20)
    lamp(hass, ids["golv"], 30)
    await hass.async_block_till_done()
    assert log.entries[-1]["source"]["kind"] == "external"
    await log.async_stop()


async def test_end_only_keeps_fade_when_interrupted(hass, freezer):
    await wait(hass, freezer, 100)
    log, ids, on, off = await setup(hass, end_only=True)
    await wait(hass, freezer, 70)
    await run(hass, freezer, log, ids, on, "activated", [(1, "golv", 1), (30, "golv", 40), (10, "golv", None)])
    assert [(e["state"], e.get("brightness"), e["source"]["kind"]) for e in log.entries] == [
        ("on", 40, "plejd_schedule"), ("off", None, "external")], rows(log)
    await log.async_stop()


async def test_check_timer_and_reload(hass, freezer):
    await wait(hass, freezer, 100)
    log, ids, on, off = await setup(hass, end_only=True)
    await run(hass, freezer, log, ids, on, "activated", [(1, "golv", 50)])
    await log.async_stop()  # unloaded mid-fade: the end-only row is still written
    assert [(e["state"], e["brightness"]) for e in log.entries] == [("on", 50)]


# Timers measured on real hardware: 1 min runs 16-21 s long, 2 and 3 min within 5 s.
@pytest.mark.parametrize(
    ("timeout", "elapsed", "labelled"),
    [
        (60, 44, False), (60, 46, True), (60, 76, True), (60, 81, True), (60, 89, True), (60, 92, False),
        (120, 122, True), (120, 138, False), (180, 185, True), (180, 198, False),
    ],
)
async def test_trigger_timer_margin(hass, freezer, timeout, elapsed, labelled):
    log, ids, _on, _off = await setup(hass)
    raw = hass.data["plejd"]["x"].manager.cloud._details_raw
    raw["outputSettings"] = [
        {"deviceId": "golv", "output": 0, "proximityTimer": {"dayMode": {"active": True, "timeout": timeout}}}
    ]
    await wait(hass, freezer, 100)
    log.async_trigger({"name": "Hall", "kind": "motion", "lights": [ids["golv"]]})
    lamp(hass, ids["golv"], 80)
    await hass.async_block_till_done()
    await wait(hass, freezer, elapsed)
    lamp(hass, ids["golv"], None)
    await hass.async_block_till_done()
    assert (log.entries[-1]["source"]["kind"] == "trigger_nomotion") is labelled
    await log.async_stop()


@pytest.mark.parametrize(
    ("button_type", "expected"),
    [
        # the lamp goes on after the press, off after the release, then on after another release
        ("PushButton", ["plejd_input", "external", "plejd_input"]),
        ("Toggle", ["plejd_input", "plejd_input", "plejd_input"]),
        ("WatchDog", ["plejd_input", "plejd_input", "external"]),
    ],
)
async def test_input_types(hass, freezer, button_type, expected):
    await wait(hass, freezer, 100)
    log, ids, _on, _off = await setup(hass)
    hass.data["plejd"]["x"].manager.cloud._details_raw["inputSettings"] = [
        {"deviceId": "wall", "input": 0, "buttonType": button_type}
    ]
    button = er.async_get(hass).async_get_or_create("event", "plejd", "wall:I:0:press", suggested_object_id="wall").entity_id
    hass.states.async_set(button, "unknown")
    await wait(hass, freezer, 70)  # past the start-up quiet period
    for kind, pct in (("press", 100), ("release", None), ("release", 100)):
        await wait(hass, freezer, 6)
        await fire(hass, button, kind)
        await wait(hass, freezer, 0.1)
        lamp(hass, ids["golv"], pct)
        await hass.async_block_till_done()
        if pct and kind == "release":
            break
    assert [e["source"]["kind"] for e in log.entries] == expected, log.entries
    if button_type != "PushButton":
        assert log.entries[1]["source"]["name"].endswith("released")
    else:
        assert log.entries[2]["source"]["name"].endswith("(press message missed)")
    await log.async_stop()


async def _switch(hass, freezer, button_type):
    await wait(hass, freezer, 100)
    log, ids, _on, _off = await setup(hass)
    hass.data["plejd"]["x"].manager.cloud._details_raw["inputSettings"] = [
        {"deviceId": "wall", "input": 0, "buttonType": button_type}
    ]
    button = er.async_get(hass).async_get_or_create("event", "plejd", "wall:I:0:press", suggested_object_id="wall").entity_id
    hass.states.async_set(button, "unknown")
    await wait(hass, freezer, 70)  # past the start-up quiet period

    async def step(after, what):
        await wait(hass, freezer, after)
        if what in ("press", "release"):
            await fire(hass, button, what)
        else:
            lamp(hass, ids["golv"], 15 if what == "on" else None)
            await hass.async_block_till_done()

    return log, step


def sources(log):
    return [(e["state"], e["source"]["kind"], e["source"].get("name", "").split()[-1:]) for e in log.entries]


async def test_message_after_change_replayed(hass, freezer):
    """A standard switch as captured 2026-12-31 03:00:34-37: the second change got no message of its own."""
    log, step = await _switch(hass, freezer, "Toggle")
    for after, what in ((0, "on"), (0.1, "release"), (0.1, "off"), (0.54, "on"), (0.1, "release"), (1.8, "off"), (0.1, "press")):
        await step(after, what)
    assert sources(log) == [
        ("on", "plejd_input", ["released"]),
        ("off", "external", []),
        ("on", "plejd_input", ["released"]),
        ("off", "plejd_input", [log.entries[-1]["source"]["name"].split()[-1]]),
    ], log.entries
    assert not log.entries[-1]["source"]["name"].endswith("released")
    await log.async_stop()


async def test_on_off_switch_late_message(hass, freezer):
    log, step = await _switch(hass, freezer, "WatchDog")
    for after, what in ((0, "on"), (0.1, "press"), (5.5, "release"), (0.15, "off")):
        await step(after, what)
    assert [s[1] for s in sources(log)] == ["plejd_input", "plejd_input"], log.entries
    # a message well after an unexplained change does not claim it
    await step(10, "on")
    await step(2, "press")
    assert log.entries[-1]["source"]["kind"] == "external"
    await log.async_stop()


# ---- button links and mesh messages -----------------------------------------------------------


class Manager:
    def __init__(self, raw):
        self.cloud = types.SimpleNamespace(_details_raw=raw)
        self.seen = []

    async def lastdata_callback(self, data):
        self.seen.append(data.hex)


async def _linked(hass, freezer):
    """A wall button (address 26) that switches lamps a and b, but not c."""
    await wait(hass, freezer, 100)
    log, ids, on, off = await setup(hass, lamps=("a", "b", "c"))
    raw = hass.data["plejd"]["x"].manager.cloud._details_raw
    raw.update(
        inputSettings=[{"deviceId": "wall", "input": 0, "buttonType": "PushButton"}],
        inputAddress={"wall": {"0": 26}},
        deviceAddress={"wall": 16},
        outputAddress={"a": {"0": 11}, "b": {"0": 12}, "c": {"0": 13}},
        outputGroups={"a": {"0": [11, 26]}, "b": {"0": [12, 26]}, "c": {"0": [13]}},
        sceneIndex={SID: 1},
        devices=[{"deviceId": "wall", "title": "Wall"}],
    )
    manager = Manager(raw)
    hass.data["plejd"]["x"] = types.SimpleNamespace(manager=manager)
    button = er.async_get(hass).async_get_or_create("event", "plejd", "wall:I:0:press", suggested_object_id="wall").entity_id
    hass.states.async_set(button, "unknown")
    await wait(hass, freezer, 70)

    async def mesh(hexed):
        await manager.lastdata_callback(types.SimpleNamespace(hex=hexed))

    return log, ids, button, manager, mesh


def by_lamp(log, ids):
    names = {v: k for k, v in ids.items()}
    return [(names[e["entity_id"]], e["state"], e["source"]["kind"]) for e in log.entries]


async def test_button_credits_only_its_lamps_even_late(hass, freezer):
    log, ids, button, manager, mesh = await _linked(hass, freezer)
    await mesh("000110001610000" + "1")
    await fire(hass, button, "press")
    await mesh("1a0110009701")
    lamp(hass, ids["a"], 100); await hass.async_block_till_done()
    lamp(hass, ids["c"], 100); await hass.async_block_till_done()  # not on this button
    await wait(hass, freezer, 19)
    lamp(hass, ids["b"], 100); await hass.async_block_till_done()  # reports late
    assert by_lamp(log, ids) == [("a", "on", "plejd_input"), ("c", "on", "external"), ("b", "on", "plejd_input")]
    assert manager.seen, "hass-plejd still gets the messages"
    await log.async_stop()
    assert manager.lastdata_callback.__func__ is Manager.lastdata_callback


@pytest.mark.parametrize("between", ["0c0110009701", "020110002101000001", None])
async def test_late_report_needs_an_order_with_nothing_after(hass, freezer, between):
    log, ids, button, _, mesh = await _linked(hass, freezer)
    await fire(hass, button, "press")
    if between is not None:
        await mesh("1a0110009701")
    await wait(hass, freezer, 10)
    if between == "0c0110009701":
        await mesh(between)  # an order to lamp b itself
    elif between:
        await mesh(between)  # a scene
    lamp(hass, ids["b"], 100); await hass.async_block_till_done()
    assert by_lamp(log, ids) == [("b", "on", "external")]
    await log.async_stop()


async def test_change_against_the_order_is_not_the_button(hass, freezer):
    log, ids, button, _, mesh = await _linked(hass, freezer)
    lamp(hass, ids["a"], 100); await hass.async_block_till_done()
    log.entries.clear()
    await fire(hass, button, "press")
    await mesh("1a0110009701")
    lamp(hass, ids["a"], None); await hass.async_block_till_done()
    assert by_lamp(log, ids) == [("a", "off", "external")]
    await log.async_stop()


async def test_outside_row_keeps_messages_in_words(hass, freezer, hass_ws_client):
    log, ids, button, _, mesh = await _linked(hass, freezer)
    await mesh("0c0110009801feff00")  # another lamp's report: left out
    await mesh("010110001bd676366b01")  # clock: left out
    await mesh("0001100016100001")
    await mesh("1a0110009700")
    await mesh("020110002101000001")
    await wait(hass, freezer, 5)
    await mesh("0d0110009701")
    lamp(hass, ids["c"], 100); await hass.async_block_till_done()
    await mesh("0d0110009801feff00")
    await wait(hass, freezer, 3)
    row = log.entries[-1]
    assert row["source"]["kind"] == "external"
    hass.states.async_set(button, "unknown", {"friendly_name": "Wall input 1 pressed"})
    client = await hass_ws_client(hass)
    api.async_register(hass)
    hass.data["plejd_panel_activity"] = log
    await client.send_json_auto_id({"type": "plejd_panel/activity/list"})
    listed = (await client.receive_json())["result"]["entries"][0]
    assert listed["mesh"] == 5 and "uid" not in listed
    await client.send_json_auto_id({"type": "plejd_panel/activity/mesh", "t": row["t"], "entity_id": row["entity_id"]})
    assert len((await client.receive_json())["result"]["messages"]) == 5
    lines = log.messages(row["t"], row["entity_id"])
    reg = er.async_get(hass)
    area = ar.async_get(hass).async_create("Hall")
    reg.async_update_entity(ids["c"], area_id=area.id)
    assert log.messages(row["t"], row["entity_id"])[3]["text"] == "Order to light.c · Hall: on"
    reg.async_update_entity(ids["c"], area_id=None)
    assert [(x["text"], x["mine"]) for x in lines] == [
        ("Wall input 1 pressed", False),
        ("Order to the group of Wall input 1 (2 outputs): off", False),
        ("Scene “Fade Test” (started by an input)", True),  # the lamp is in the scene
        ("Order to light.c: on", True),
        ("light.c reports: on, 100%", True),
    ], lines
    assert lines[0]["offset"] == -5.0
    for line in lines:  # the byte view covers every byte of the message, in order
        assert "".join(h.replace(" ", "") for h, *_ in line["fields"]) == line["hex"]
    assert lines[2]["bits"][:2] == ["01 = 00000001. Bit 7 = 0: on. Bits 0-6 = 1: scene number.",
                                 "Outputs in the scene (from site data):"]
    assert lines[4]["fields"][-2] == ["ff", "level, main part: 255 of 255 = 100%"]
    await log.async_stop()


def test_sensor_data_is_split_into_blocks():
    fields, bits = words.anatomy(words.AddressBook({}), "rx", bytes.fromhex("b901100420030e3f0b005d01d91600001f07015c"))[:2]
    assert [h for h, _ in fields[4:]] == ["03", "0e", "3f 0b", "00 5d 01 d9", "16", "00 00", "1f 07", "01 5c"]
    assert len(bits) == 4


def test_level_bytes_are_one_number_low_byte_first():
    fields, bits = words.anatomy(words.AddressBook({}), "rx", bytes.fromhex("250110009801242500"))[:2]
    assert [f[0] for f in fields[5:7]] == ["24", "25"]
    assert fields[5][2] == "With decimals: 0x2524 = 9508 of 65535 = 14.51%" and bits == []


def test_read_reply_and_fault_flags_are_labelled():
    book = words.AddressBook({})
    fields = words.anatomy(book, "rx", bytes.fromhex("33010300381b00"))[0]
    assert fields[2] == ["03", "message type: reply to a read request"]
    text = words.describe(book, "rx", bytes.fromhex("000110002b"))
    assert text == "Fault flags, everyone (0x002b, name from another project, not confirmed)"


def test_names_from_site_data_include_the_room():
    book = words.AddressBook({})
    book.add({"devices": [{"deviceId": "D", "title": "Lamp", "roomId": "r"}], "rooms": [{"roomId": "r", "title": "Hall"}],
              "outputAddress": {"D": {"0": 7}}})
    assert book.target(7) == "Lamp · Hall"


async def test_missed_press_is_credited_from_the_release(hass, freezer):
    log, ids, button, _, mesh = await _linked(hass, freezer)
    await fire(hass, button, "release")  # the press never arrived
    await mesh("1a0110009701")
    await wait(hass, freezer, 1)
    lamp(hass, ids["a"], 100); await hass.async_block_till_done()
    lamp(hass, ids["c"], 100); await hass.async_block_till_done()  # not on this button
    assert by_lamp(log, ids) == [("a", "on", "plejd_input"), ("c", "on", "external")]
    await log.async_stop()


# ---- motion read from the sensor's messages ------------------------------------------------------

MOTION = bytes.fromhex("ad0110042003031f0700b10f08460601")  # address 173, as captured 2027-01-01


async def _motion(hass, freezer):
    await wait(hass, freezer, 100)
    log, ids, _on, _off = await setup(hass)
    raw = hass.data["plejd"]["x"].manager.cloud._details_raw
    raw["inputAddress"] = {"pir": {"0": 173}}
    raw["outputGroups"] = {"golv": {"0": [173]}}
    raw["outputSettings"] = [
        {"deviceId": "golv", "output": 0, "proximityTimer": {"dayMode": {"active": True, "timeout": 600}}}
    ]
    sensor = er.async_get(hass).async_get_or_create("binary_sensor", "plejd", "pir:M:0", suggested_object_id="pir").entity_id
    hass.states.async_set(sensor, "off", {"device_class": "motion"})
    await wait(hass, freezer, 70)  # past the start-up quiet period

    async def switch(after, pct):
        await wait(hass, freezer, after)
        lamp(hass, ids["golv"], pct)
        await hass.async_block_till_done()

    return log, sensor, switch


def kinds(log):
    return [e["source"]["kind"] for e in log.entries]


async def test_motion_message(hass, freezer):
    log, sensor, switch = await _motion(hass, freezer)
    log.mesh.note(MOTION)
    hass.states.async_set(sensor, "on", {"device_class": "motion"})
    await switch(11, 100)  # later than the 10 s of before
    assert kinds(log) == ["plejd_motion"], log.entries
    await switch(5, None)  # switched off by something else
    await wait(hass, freezer, 20)
    log.mesh.note(MOTION)  # Home Assistant still shows motion from the first message
    await switch(1, 100)
    assert kinds(log) == ["plejd_motion", "external", "plejd_motion"], log.entries
    await wait(hass, freezer, 20)
    log.mesh.note(MOTION)
    await switch(1, 50)  # a dim while someone moves about is not the motion's
    assert kinds(log)[-1] == "external", log.entries
    # the timer counts from the last message, although Home Assistant has not yet said "off"
    await switch(600, None)
    assert kinds(log)[-1] == "plejd_nomotion", log.entries
    await log.async_stop()


async def test_motion_remembered_after_restart(hass, freezer):
    log, _sensor, switch = await _motion(hass, freezer)
    log.mesh.note(MOTION)
    await switch(1, 100)
    await log.async_stop()
    again = activity.PlejdActivityLog(hass, hass.config_entries.async_entries("plejd_panel")[0])
    await again.async_load()
    again.async_start()
    await switch(599, None)
    assert kinds(again)[-1] == "plejd_nomotion", again.entries
    await again.async_stop()
