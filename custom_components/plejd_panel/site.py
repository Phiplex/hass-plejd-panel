"""Read-only access to the Plejd site data that hass-plejd holds in memory.

This is the only module that knows the shape of the Plejd cloud data. It is private to hass-plejd/pyplejd and may
change with an update, so every function answers "unknown" rather than raising when the data is not as expected.
hass-plejd fetches it when it starts or reloads.
"""

from __future__ import annotations

import json
from typing import Any, NamedTuple

from homeassistant.core import HomeAssistant

from .const import HASS_PLEJD_DOMAIN

_SCHEDULE_SCENE_TYPES = ("TimeEventScene", "AstroEventScene")
_SHAPE_ERRORS = (AttributeError, KeyError, TypeError, ValueError)


class Target(NamedTuple):
    """What a scene sets one output to."""

    state: str  # "on" or "off", "" if the data says neither
    value: Any  # level 0-255


class Timer(NamedTuple):
    """An output's Plejd no-motion timer."""

    timeout: int  # seconds without motion before the lamp dims or goes off
    warning: int  # seconds spent at the warning level before going off
    warning_level: int  # 0-255


def _raw_sites(hass: HomeAssistant):
    for site in hass.data.get(HASS_PLEJD_DOMAIN, {}).values():
        yield site.manager.cloud._details_raw


def scene_targets(hass: HomeAssistant, scene_id: str) -> tuple[dict[str, Target], dict[str, Target]] | None:
    """A scene's steps as (targets by unique_id, targets by unique_id prefix for steps without an output)."""
    exact: dict[str, Target] = {}
    loose: dict[str, Target] = {}
    try:
        for raw in _raw_sites(hass):
            for step in raw["sceneSteps"]:
                if step.get("sceneId") != scene_id or step.get("dirtyRemoved"):
                    continue
                state = str(step.get("state", "")).lower()
                target = Target(state if state in ("on", "off") else "", step.get("value"))
                if step.get("output") is None:
                    loose[f"{step['deviceId']}:O:"] = target
                else:
                    exact[f"{step['deviceId']}:O:{step['output']}"] = target
    except _SHAPE_ERRORS:
        return None
    return exact, loose


def schedule_of(hass: HomeAssistant, scene_id: str) -> tuple[bool, int]:
    """Whether a scene belongs to a schedule, and that schedule's fade time (dimtid) in seconds."""
    scheduled, fade = False, 0
    try:
        for raw in _raw_sites(hass):
            for scene in raw.get("scenes") or []:
                if scene.get("sceneId") == scene_id:
                    kind = json.loads(scene.get("settings") or "{}").get("SceneType")
                    scheduled = scheduled or kind in _SCHEDULE_SCENE_TYPES
            for event in [*(raw.get("timeEvents") or []), *(raw.get("astroEvents") or [])]:
                if event.get("sceneId") != scene_id or event.get("dirtyRemove"):
                    continue
                scheduled = True
                if isinstance(seconds := event.get("fadeTime"), int):
                    fade = max(fade, seconds)
    except _SHAPE_ERRORS:
        return False, 0
    return scheduled, fade


def motion_timers(hass: HomeAssistant, unique_id: str) -> list[Timer]:
    """An output's active no-motion timers (day and night mode)."""
    timers: list[Timer] = []
    try:
        for raw in _raw_sites(hass):
            for out in raw["outputSettings"]:
                if f"{out.get('deviceId')}:O:{out.get('output')}" != unique_id:
                    continue
                for mode in ("dayMode", "nightMode"):
                    t = (out.get("proximityTimer") or {}).get(mode) or {}
                    if t.get("active") and t.get("timeout"):
                        timers.append(Timer(t["timeout"], t.get("warningTime") or 0, t.get("warningLevel") or 0))
    except _SHAPE_ERRORS:
        return []
    return timers


def button_type(hass: HomeAssistant, unique_id: str) -> str:
    """The type of the input behind a button event ("<deviceId>:I:<input>:press"), "" if unknown."""
    try:
        device_id, _, number, *_ = unique_id.split(":")
        for raw in _raw_sites(hass):
            for setting in raw["inputSettings"]:
                if setting.get("deviceId") == device_id and setting.get("input") == int(number):
                    return str(setting.get("buttonType") or "")
    except _SHAPE_ERRORS:
        return ""
    return ""


def input_address(hass: HomeAssistant, unique_id: str) -> int | None:
    """The mesh address an input ("<deviceId>:<kind>:<input>") sends from; None if the data names none."""
    try:
        device_id, _, number, *_ = unique_id.split(":")
        for raw in _raw_sites(hass):
            address = raw["inputAddress"].get(device_id, {}).get(number)
            if address is not None and address != 255:
                return address
    except _SHAPE_ERRORS:
        return None
    return None


def sensor_outputs(hass: HomeAssistant, unique_id: str) -> set[str]:
    """The outputs a Plejd motion sensor controls: those listing its mesh address among their groups."""
    outputs: set[str] = set()
    try:
        device_id, _, number = unique_id.split(":")
        for raw in _raw_sites(hass):
            address = raw["inputAddress"].get(device_id, {}).get(number)
            if address is None or address == 255:
                continue
            for lamp_id, groups in raw["outputGroups"].items():
                outputs.update(f"{lamp_id}:O:{o}" for o, listed in groups.items() if address in listed)
    except _SHAPE_ERRORS:
        return set()
    return outputs


def button_link(hass: HomeAssistant, unique_id: str) -> tuple[int, set[str]] | None:
    """A button's group address and the outputs listening to it; None if the data names none."""
    try:
        device_id, _, number, *_ = unique_id.split(":")
        for raw in _raw_sites(hass):
            address = raw["inputAddress"].get(device_id, {}).get(number)
            if address is None or address == 255:
                continue
            outputs = {
                f"{lamp_id}:O:{o}"
                for lamp_id, groups in raw["outputGroups"].items()
                for o, listed in groups.items()
                if address in listed
            }
            if outputs:
                return address, outputs
    except _SHAPE_ERRORS:
        return None
    return None


class AddressBook:
    """Who is who on the mesh, for putting messages into words. Unknown things are shown by number."""

    def __init__(self, names: dict[str, str]) -> None:
        self.names = names  # unique_id (without ":press") -> name in Home Assistant
        self.groups: dict[str, set[int]] = {}  # output unique_id -> addresses it listens to
        self.outputs: dict[int, str] = {}  # own address -> output unique_id
        self.inputs: dict[int, str] = {}  # group address -> input unique_id
        self.buttons: dict[tuple[int, int], tuple[str, int | None]] = {}  # (device address, input) -> uid, group
        self.rooms: dict[int, str] = {}
        self.titles: dict[str, str] = {}  # deviceId -> title
        self.homes: dict[str, str] = {}  # deviceId -> Plejd room
        self.scenes: dict[int, tuple[str, set[int]]] = {}  # scene index -> name, addresses of its lamps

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

    def _name(self, uid: str) -> str:
        if uid in self.names:
            return self.names[uid]
        device_id, kind, number = uid.split(":")
        title = self.titles.get(device_id) or "unnamed device"
        name = f"{title} input {int(number) + 1}" if kind == "I" else title
        room = self.homes.get(device_id)
        return f"{name} · {room}" if room else name

    def listens(self, uid: str) -> set[int]:
        return self.groups.get(uid, set())

    def target(self, address: int) -> str:
        lamps = [uid for uid, listed in self.groups.items() if address in listed]
        if address in self.inputs and (len(lamps) != 1 or lamps[0] != self.outputs.get(address)):
            return f"the group of {self._name(self.inputs[address])} ({len(lamps)} light{'' if len(lamps) == 1 else 's'})"
        if address in self.outputs:
            return self._name(self.outputs[address])
        if address in self.rooms:
            return f"room {self.rooms[address]}"
        if address in self.inputs:
            return self._name(self.inputs[address])
        return f"group {address} ({len(lamps)} lights)" if lamps else f"address {address}"

    def sensor(self, address: int) -> str:
        """The sender of sensor data: the sensor's input rather than the lamps listening to it."""
        return self._name(self.inputs[address]) if address in self.inputs else self.target(address)

    def button(self, device_address: int, number: int) -> str:
        if found := self.buttons.get((device_address, number)):
            return self._name(found[0])
        return f"Input {number + 1} at address {device_address}"

    def button_addresses(self, device_address: int, number: int) -> set[int]:
        group = self.buttons.get((device_address, number), ("", None))[1]
        return set() if group is None else {group}

    def scene(self, index: int) -> tuple[str, set[int]]:
        return self.scenes.get(index, (f"number {index}", set()))


def address_book(hass: HomeAssistant, names: dict[str, str]) -> AddressBook:
    book = AddressBook(names)
    try:
        for raw in _raw_sites(hass):
            book.add(raw)
    except _SHAPE_ERRORS:
        pass  # whatever was read before the odd part is still useful
    return book
