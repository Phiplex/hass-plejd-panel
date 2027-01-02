"""Plejd mesh messages in words and byte by byte, and who is who on the mesh.

SHARED FILE. An identical copy is used by two integrations:
    pyplejd-ble-log     custom_components/pyplejd_ble_log/plejd_words.py
    hass-plejd-panel    custom_components/plejd_panel/plejd_words.py
so that both explain a message the same way. Change it in pyplejd-ble-log, raise SHARED_VERSION, and copy the file
unchanged to hass-plejd-panel. Both repos' tests check the file against the fingerprint of its SHARED_VERSION, so a
copy that differs, or a change without a new version and fingerprint, makes the tests fail.

A message is: address (1 byte), version (1), type (1), command (2, high byte first), data.
What is known comes from pyplejd (thomasloven/pyplejd) unless marked as a guess. Names marked "from another project,
not confirmed" come from 8408323/ha-plejd (from the Plejd app).

The site data is private to hass-plejd/pyplejd and may change with an update, so unknown things are shown by number
instead of raising.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

SHARED_VERSION = 1

# ---- what is known ------------------------------------------------------------------------------

CMD_ASK_BUTTONS = 0x0015  # ask the buttons to report again ("re-arm")
CMD_BUTTON = 0x0016
CMD_CLOCK = 0x001B
CMD_SCENE = 0x0021
CMD_ORDER = 0x0097
CMD_LEVEL = 0x0098
CMD_LEVEL_2 = 0x00C8
CMD_SENSOR = 0x0420
LEVEL_COMMANDS = (CMD_LEVEL, CMD_LEVEL_2)

TYPE_READ = 0x02  # a read request: its data says what is asked for, not a state

# Names pyplejd has (and the clock, which it sends).
COMMANDS = {
    CMD_ASK_BUTTONS: "ask for buttons",
    CMD_BUTTON: "button",
    CMD_CLOCK: "clock",
    CMD_SCENE: "scene",
    CMD_ORDER: "on/off order",
    CMD_LEVEL: "state and level",
    CMD_LEVEL_2: "state and level",
    0x0101: "colour temperature",
    CMD_SENSOR: "sensor data / output command",
    0x0434: "ambient light",
    0x045C: "thermostat setpoint",
    0x045F: "thermostat mode",
    0x0461: "thermostat duty",
    0x047E: "thermostat mode reset",
}
# Names from another project (8408323/ha-plejd, from the Plejd app), not confirmed.
GUESSED = {
    0x0000: "device type",
    0x0003: "MAC address",
    0x0004: "firmware",
    0x001D: "crash reason",
    0x002B: "fault flags",
    0x0195: "input state and level",
    0x0306: "blind level",
    0x045B: "thermostat temperature",
}
UNCONFIRMED = "name from another project, not confirmed"
KNOWN = sorted({*COMMANDS, *GUESSED})  # command numbers with a name

# The data blocks of sensor data (command 0x0420), by type.
BLOCKS = {1: "white balance", 3: "source", 6: "light level (lux)", 7: "window control", 16: "channel",
          22: "battery", 24: "tilt"}
# Values of a data block that pyplejd explains; other values of these blocks are not understood.
BLOCK_VALUES = {3: {1: "manual", 3: "motion", 8: "app"}, 6: {1: "below the limit", 2: "above the limit"}}
BLOCK_SOURCE, SOURCE_MOTION = 3, 3

TYPES = {0x00: " (write)", 0x01: " (ack)", TYPE_READ: ": read request", 0x03: ": reply to a read request",
         0x10: " (no reply wanted)"}

# Start of a device's model name -> what that is, for devices that have no name.
MODELS = {"WPH": "Wireless button", "WRT": "Rotary button", "WSW": "Weather sensor", "WMS": "Motion sensor",
          "GWY": "Gateway"}
SCHEDULE_SCENE_TYPES = ("TimeEventScene", "AstroEventScene")
_SHAPE_ERRORS = (AttributeError, KeyError, TypeError, ValueError)


def unknown(command: int | None) -> bool:
    return command is not None and command not in KNOWN


def command_name(command: int) -> str:
    if command in COMMANDS:
        return COMMANDS[command]
    if command in GUESSED:
        return f"{GUESSED[command]} ({UNCONFIRMED})"
    return "meaning not known"


def parts(data: bytes) -> tuple[int, int, bytes]:
    """Address, command and data of a message (at least 5 bytes long)."""
    return data[0], int.from_bytes(data[3:5], "big"), data[5:]


def block_at(data: bytes) -> tuple[int, int, int] | None:
    """The sensor data block that starts `data`: (type, where its value starts, value size); None if cut short.

    Header bits: FSSSTTTT. F flag, S value size - 1, T type; type 15 means 15 + the next byte."""
    head = data[0]
    number, start = head & 0x0F, 1
    if number == 0x0F and len(data) > 1:
        number, start = 0x0F + data[1], 2
    size = ((head >> 4) & 0x7) + 1
    if len(data) < start + size:
        return None
    return number, start, size


def is_motion(payload: bytes) -> bool:
    """Whether sensor data says motion: a "source" block whose value is 3, as pyplejd reads it."""
    while payload:
        found = block_at(payload)
        if found is None:
            return False
        number, start, size = found
        if number == BLOCK_SOURCE and payload[start] == SOURCE_MOTION:
            return True
        payload = payload[start + size :]
    return False


def _scene_type(scene: dict[str, Any]) -> str:
    """Who made the scene: "CreatedByUser", or the kind of schedule it belongs to."""
    try:
        return json.loads(scene.get("settings") or "{}").get("SceneType") or ""
    except _SHAPE_ERRORS:
        return ""


# ---- who is who ---------------------------------------------------------------------------------


class AddressBook:
    """Who is who on the mesh, from hass-plejd's site data and Home Assistant's names."""

    def __init__(self, names: dict[str, str]) -> None:
        self.names = names  # unique_id (without ":press") -> name in Home Assistant
        self.groups: dict[str, set[int]] = {}  # output unique_id -> addresses it listens to
        self.outputs: dict[int, str] = {}  # own address -> output unique_id
        self.inputs: dict[int, str] = {}  # group address -> input unique_id
        self.buttons: dict[tuple[int, int], tuple[str, int | None]] = {}  # (device address, input) -> uid, group
        self.rooms: dict[int, str] = {}
        self.titles: dict[str, str] = {}  # deviceId -> title
        self.homes: dict[str, str] = {}  # deviceId -> Plejd room
        self.scenes: dict[int, tuple[str, set[int]]] = {}  # scene index -> name, addresses of its outputs
        self.schedules: set[int] = set()  # scene numbers that belong to a schedule
        self.devices: dict[int, str] = {}  # device address -> name, or what kind of device it is

    def add(self, raw: dict[str, Any]) -> None:
        self.titles.update({d["deviceId"]: d.get("title") or "" for d in raw.get("devices") or []})
        for device_id, outputs in (raw.get("outputAddress") or {}).items():
            for o, address in outputs.items():
                uid = f"{device_id}:O:{o}"
                self.outputs[address] = uid
                self.groups.setdefault(uid, set()).add(address)
        for device_id, outputs in (raw.get("outputGroups") or {}).items():
            for o, listed in outputs.items():
                self.groups.setdefault(f"{device_id}:O:{o}", set()).update(listed)
        for device_id, device_address in (raw.get("deviceAddress") or {}).items():
            for number, address in (raw.get("inputAddress") or {}).get(device_id, {}).items():
                uid = f"{device_id}:I:{number}"
                group = None if address == 255 else address
                self.buttons[(device_address, int(number))] = (uid, group)
                if group is not None:
                    self.inputs[group] = uid
        titles = {r.get("roomId"): r.get("title") for r in raw.get("rooms") or []}
        for device in raw.get("devices") or []:
            if room := titles.get(device.get("roomId")):
                self.homes[device["deviceId"]] = room
        for room_id, address in (raw.get("roomAddress") or {}).items():
            self.rooms[address] = titles.get(room_id) or "?"
        for scene in raw.get("scenes") or []:
            index = (raw.get("sceneIndex") or {}).get(scene.get("sceneId"))
            if index is None:
                continue
            lamps: set[int] = set()
            for step in raw.get("sceneSteps") or []:
                if isinstance(step, dict) and step.get("sceneId") == scene.get("sceneId"):
                    for address, uid in self.outputs.items():
                        if uid.startswith(f"{step.get('deviceId')}:O:") and step.get("output") in (None, int(uid[-1])):
                            lamps.add(address)
            self.scenes[index] = (f"“{scene.get('title')}”", lamps)
            if _scene_type(scene) in SCHEDULE_SCENE_TYPES:
                self.schedules.add(index)
        self._add_devices(raw)

    def _add_devices(self, raw: dict[str, Any]) -> None:
        models: dict[str, str] = {}
        for device in [*(raw.get("plejdDevices") or []), *(raw.get("gateways") or [])]:
            if not isinstance(device, dict):
                continue
            firmware = next((v for v in (device.get("firmwareObject"), device.get("firmware"))
                             if isinstance(v, dict)), {})
            models[device.get("deviceId")] = firmware.get("notes") or ""
        gateways = {g.get("deviceId") for g in raw.get("gateways") or [] if isinstance(g, dict)}
        for device_id, address in (raw.get("deviceAddress") or {}).items():
            model = models.get(device_id) or ("GWY-01" if device_id in gateways else "")
            name = self.titles.get(device_id) or self._from_inputs(device_id)
            if name and " · " not in name and (room := self.homes.get(device_id)):
                name = f"{name} · {room}"
            if not name:
                kind = MODELS.get(model[:3], "Device")
                name = f"{kind} ({model})" if model else "Device without a name"
            self.devices[address] = name

    def _from_inputs(self, device_id: str) -> str:
        """A device without outputs has its name on its inputs: "Name 2 · Room" -> "Name · Room"."""
        for uid, name in sorted(self.names.items()):
            if uid.startswith(f"{device_id}:I:"):
                return re.sub(r" \d+(?= · |$)", "", name)
        return ""

    def _name(self, uid: str) -> str:
        if uid in self.names:
            return self.names[uid]
        device_id, kind, number = uid.split(":")
        title = self.titles.get(device_id) or "unnamed device"
        name = f"{title} input {int(number) + 1}" if kind == "I" else title
        room = self.homes.get(device_id)
        return f"{name} · {room}" if room else name

    def listens(self, uid: str) -> set[int]:
        """The addresses an output listens to: its own, its rooms' and its inputs' groups."""
        return self.groups.get(uid, set())

    def lookup(self, address: int) -> tuple[str, str]:
        """What kind of address it is ("output", "room", "group", "device" or "other") and its name."""
        outputs = [uid for uid, listed in self.groups.items() if address in listed]
        count = f"{len(outputs)} output{'' if len(outputs) == 1 else 's'}"
        if address in self.inputs and (len(outputs) != 1 or outputs[0] != self.outputs.get(address)):
            return "group", f"the group of {self._name(self.inputs[address])} ({count})"
        if address in self.outputs:
            return "output", self._name(self.outputs[address])
        if address in self.rooms:
            return "room", f"room {self.rooms[address]}"
        if address in self.inputs:
            return "device", self._name(self.inputs[address])
        if address in self.devices:
            return "device", self.devices[address]
        if outputs:
            return "group", f"group {address} ({count})"
        return "other", f"address {address} (not in site data)"

    def target(self, address: int) -> str:
        return self.lookup(address)[1]

    def sensor(self, address: int) -> str:
        """The sender of sensor data: the sensor's input rather than the lamps listening to it."""
        return self._name(self.inputs[address]) if address in self.inputs else self.target(address)

    def button(self, device_address: int, number: int) -> str:
        if found := self.buttons.get((device_address, number)):
            return self._name(found[0])
        where = self.devices.get(device_address, f"address {device_address}")
        return f"Input {number + 1} at {where}"

    def button_addresses(self, device_address: int, number: int) -> set[int]:
        group = self.buttons.get((device_address, number), ("", None))[1]
        return set() if group is None else {group}

    def scene(self, index: int) -> tuple[str, set[int]]:
        return self.scenes.get(index, (f"number {index}", set()))


# ---- a message as a sentence --------------------------------------------------------------------


def _capital(text: str) -> str:
    """First letter upper case, the rest as it is ("MAC address" stays so)."""
    return text[:1].upper() + text[1:]


def _small(text: str) -> str:
    """First letter lower case, to go on after other words; an abbreviation ("MAC address") stays as it is."""
    return text if text[:2].isupper() else text[:1].lower() + text[1:]


def _on_off(payload: bytes) -> str:
    return ("on" if payload[0] else "off") if payload else "?"


def describe(book: AddressBook, kind: str, data: bytes) -> str:
    """One message as a sentence. `kind`: "rx" received, "tx" sent by Home Assistant, "state" state check answer."""
    if kind == "state":
        if len(data) < 7:
            return "State check answer"
        level = int.from_bytes(data[5:7], "little")
        shown = f", {round(level * 100 / 65535)}%" if data[1] else ""
        return f"State check: {book.target(data[0])} is {'on' if data[1] else 'off'}{shown}"
    if len(data) < 5:
        return "Message too short to read"
    to, command, payload = parts(data)
    text = _sentence(book, kind, to, data[2], command, payload)
    return f"Home Assistant sends: {_small(text)}" if kind == "tx" else text


def _sentence(book: AddressBook, kind: str, to: int, type_: int, command: int, payload: bytes) -> str:
    state = _on_off(payload)
    who = "everyone" if to == 0 else book.target(to)
    if type_ == TYPE_READ:
        return f"Request to read {command_name(command)}, {who}"
    if command == CMD_ORDER:
        return f"Order to {who}: {state}"
    if command in LEVEL_COMMANDS:
        level = f", {round(payload[2] * 100 / 255)}%" if state == "on" and len(payload) > 2 else ""
        return f"Set {who}: {state}{level}" if kind == "tx" else f"{who} reports: {state}{level}"
    if command == CMD_BUTTON and len(payload) >= 2:
        action = "released" if len(payload) >= 3 and payload[-1] == 0 else "pressed"
        return f"{book.button(payload[0], payload[1])} {action}"
    if command == CMD_ASK_BUTTONS:
        return "Ask for buttons"
    if command == CMD_CLOCK:
        return f"Clock, {who}"
    if command == CMD_SCENE and payload:
        index, off = payload[0] & 0x7F, bool(payload[0] & 0x80)
        by = ""
        if to == 2 and len(payload) >= 4:
            by = {1: " (started by an input)", 2: " (started by a schedule)"}.get(payload[3], "")
        elif to == 0 and kind == "rx":
            by = " (probably from the Plejd app)"
        return f"Scene {book.scene(index)[0]}{' off' if off else ''}{by}"
    if command == CMD_SENSOR:
        return f"Output command to {who}" if kind == "tx" else f"Report from {book.sensor(to)}"
    if command in COMMANDS:
        return f"{_capital(COMMANDS[command])}, {who}"
    if command in GUESSED:
        return f"{_capital(GUESSED[command])}, {who} (0x{command:04x}, {UNCONFIRMED})"
    named = f" ({who.removeprefix(f'address {to} (').rstrip(')') if who.startswith(f'address {to} (') else who})"
    return f"Message of unknown type 0x{command:04x}, address {to}{named}"


# ---- a message byte by byte ---------------------------------------------------------------------


class _Bytes:
    """Reads a message from the front, writing down what each group of bytes means."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.rest = data
        self.fields: list[list[str]] = []  # [hex, meaning] or [hex, meaning, note drawn under it]
        self.bits: list[str] = []  # bytes read bit by bit
        self.unclear: list[int] = []  # positions of bytes that are not understood
        self.guessed: list[int] = []  # positions of bytes explained only by an unconfirmed guess

    def take(self, count: int, meaning: str, into: list[int] | None = None) -> None:
        """The next `count` bytes mean this. Nothing happens when the message has ended."""
        if not self.rest:
            return
        if into is not None:
            start = len(self.data) - len(self.rest)
            into.extend(range(start, start + len(self.rest[:count])))
        self.fields.append([self.rest[:count].hex(" "), meaning])
        self.rest = self.rest[count:]

    def note(self, back: int, text: str) -> None:
        """A note drawn under the field `back` places from the end."""
        self.fields[-back].append(text)

    def result(self) -> tuple[list[list[str]], list[str], list[int], list[int]]:
        return self.fields, self.bits, self.unclear, self.guessed


def _level_note(low_high: bytes) -> str:
    level = int.from_bytes(low_high, "little")  # low byte first
    return f"With decimals: 0x{level:04x} = {level} of 65535 = {level * 100 / 65535:.2f}%"


def anatomy(book: AddressBook, kind: str, data: bytes) -> tuple[list[list[str]], list[str], list[int], list[int]]:
    """Byte by byte as [hex, meaning] (some with a note to draw below), and notes about bytes read bit by bit.

    Then the positions (from 0) of the bytes that are not understood, and of those explained only by an unconfirmed
    guess."""
    read = _Bytes(data)
    if kind == "state":
        _state_answer(book, read)
        return read.result()
    if len(data) < 5:
        return [[data.hex(" "), "too short to read"]], [], list(range(len(data))), []

    to, command, payload = parts(data)
    read.take(1, _address_meaning(book, kind, to, command))
    read.take(1, "version")
    read.take(1, "message type" + TYPES.get(data[2], ""))
    read.take(2, f"command 0x{command:04x}: {command_name(command)}", read.guessed if command in GUESSED else None)

    if data[2] == TYPE_READ:
        pass  # a read request's data says what is asked for, not a state
    elif command == CMD_ORDER:
        read.take(1, f"state: {_on_off(payload)}")
    elif command in LEVEL_COMMANDS:
        _level(read, payload)
    elif command == CMD_BUTTON and len(payload) >= 2:
        _button(book, read, payload)
    elif command == CMD_SCENE and payload:
        _scene(book, read, to, payload)
    elif command == CMD_CLOCK and len(payload) >= 4 and kind == "rx":
        seconds = int.from_bytes(payload[:4], "little")
        read.take(4, f"time: {datetime.fromtimestamp(seconds, UTC):%Y-%m-%d %H:%M:%S} (the mesh's local time)")
    elif command == CMD_SENSOR and kind == "rx":
        _sensor_blocks(read)
    if read.rest:
        # every level report ends in a 00: marking that would mark them all, so it counts only if it ever differs
        spare = command in LEVEL_COMMANDS and data[2] != TYPE_READ and read.rest == b"\x00"
        read.take(len(read.rest), "meaning not known", None if spare else read.unclear)
    return read.result()


def _address_meaning(book: AddressBook, kind: str, to: int, command: int) -> str:
    if command == CMD_BUTTON and to == 0:
        address = "used by all button messages"
    elif command == CMD_SCENE and to in (0, 2):
        address = "used by scene messages"
    elif command == CMD_SENSOR and kind == "rx":
        address = book.sensor(to)
    else:
        address = "everyone" if to == 0 else book.target(to)
    known = not address.startswith(f"address {to} (")
    return f"address {to}: {address}" if known else address


def _state_answer(book: AddressBook, read: _Bytes) -> None:
    """A state check answer: 10 bytes per output, not a mesh message."""
    data = read.data
    if len(data) >= 7:
        name = book.target(data[0])
        read.take(1, name if name.startswith(f"address {data[0]} (") else f"address {data[0]}: {name}")
        read.take(1, "state: " + ("on" if data[1] else "off"))
        read.take(3, "meaning not known", read.unclear)
        read.take(1, "decimals of the level (not used by Home Assistant)")
        read.take(1, f"level, main part: {data[6]} of 255 = {round(data[6] * 100 / 255)}%")
        read.note(2, _level_note(data[5:7]))
    if read.rest:
        read.take(len(read.rest), "meaning not known", read.unclear)


def _level(read: _Bytes, payload: bytes) -> None:
    read.take(1, f"state: {_on_off(payload)}")
    read.take(1, "decimals of the level (not used by Home Assistant)")
    if read.rest:
        kept = "" if payload[0] else ", kept while off"
        main = read.rest[0]
        read.take(1, f"level, main part: {main} of 255 = {round(main * 100 / 255)}%{kept}")
    if len(payload) >= 3:
        read.note(2, _level_note(payload[1:3]))


def _button(book: AddressBook, read: _Bytes, payload: bytes) -> None:
    device = book.devices.get(payload[0])
    read.take(1, f"the button's device: address {payload[0]}" + (f", {device}" if device else ""))
    read.take(1, f"input number {payload[1]} ({book.button(payload[0], payload[1])})")
    if len(payload) >= 5:
        read.take(len(read.rest) - 1, "extra bytes from a wireless button (maybe battery)", read.guessed)
    if read.rest:
        read.take(1, "released" if read.rest[0] == 0 else "pressed")


def _scene(book: AddressBook, read: _Bytes, to: int, payload: bytes) -> None:
    scene, off = payload[0] & 0x7F, bool(payload[0] & 0x80)
    read.bits.append(
        f"{payload[0]:02x} = {payload[0]:08b}. Bit 7 = {int(off)}: {'off' if off else 'on'}. "
        f"Bits 0-6 = {scene}: scene number."
    )
    read.take(1, f"scene byte: {book.scene(scene)[0]}, {'off' if off else 'on'}")
    if members := book.scene(scene)[1]:
        read.bits.append("Outputs in the scene (from site data):")
        read.bits.extend(f"  {address}: {book.target(address)}" for address in sorted(members))
    else:
        read.bits.append("Outputs in the scene: not known from the site data.")
    if to == 2 and len(payload) >= 4:
        read.take(2, "unknown", read.unclear)
        started = {1: "an input", 2: "a schedule"}.get(read.rest[0], "not known") if read.rest else ""
        read.take(1, f"started by: {started}", read.unclear if started == "not known" else None)


def _sensor_blocks(read: _Bytes) -> None:
    """Sensor data: data blocks one after the other, each a header and a value."""
    while read.rest:
        found = block_at(read.rest)
        if found is None:
            break
        number, start, size = found
        head, value = read.rest[0], read.rest[start : start + size]
        name = BLOCKS.get(number, "meaning not known")
        read.bits.append(
            f"{head:02x} = {head:08b}. Bit 7 = {head >> 7}: flag. Bits 4-6 = {size - 1}: {size} data byte(s). "
            f"Bits 0-3 = {head & 0x0F}: " + (f"type {number}." if start == 1 else f"type is 15 + next byte = {number}.")
        )
        read.take(start, f"header of a data block, type {number}: {name}")
        amount = int.from_bytes(value, "big")
        said = BLOCK_VALUES.get(number, {}).get(amount)
        odd = number not in BLOCKS or (number in BLOCK_VALUES and said is None)
        read.take(size, f"{name}: value {amount}" + (f" ({said})" if said else ""), read.unclear if odd else None)


# ---- Home Assistant's side ----------------------------------------------------------------------

PLEJD = "plejd"  # thomasloven/hass-plejd


def entity_names(hass: HomeAssistant) -> dict[str, str]:
    """hass-plejd unique_id (without ":press") -> "name · room" as Home Assistant has them."""
    names = {}
    for entry in er.async_get(hass).entities.values():
        if entry.platform != PLEJD or not (state := hass.states.get(entry.entity_id)):
            continue
        name = state.attributes.get("friendly_name") or entry.entity_id
        if entry.domain in ("light", "switch", "cover", "climate", "fan"):
            uid = entry.unique_id
        elif entry.unique_id.endswith(":press"):
            uid, name = entry.unique_id.removesuffix(":press"), name.removesuffix(" pressed")
        else:
            continue
        area_id = entry.area_id
        if not area_id and entry.device_id and (device := dr.async_get(hass).async_get(entry.device_id)):
            area_id = device.area_id
        area = ar.async_get(hass).async_get_area(area_id) if area_id else None
        names[uid] = f"{name} · {area.name}" if area else name
    return names


def address_book(hass: HomeAssistant, names: dict[str, str] | None = None) -> AddressBook:
    """The address book from every hass-plejd site. `names`: from entity_names(), or none for addresses only."""
    book = AddressBook(names or {})
    try:
        for site in hass.data.get(PLEJD, {}).values():
            book.add(site.manager.cloud._details_raw)
    except _SHAPE_ERRORS:
        pass  # whatever was read before the odd part is still useful
    return book
