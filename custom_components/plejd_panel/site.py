"""Read-only access to the Plejd site data that hass-plejd holds in memory.

Together with plejd_words.py (who is who on the mesh, shared with pyplejd-ble-log) these are the only modules that
know the shape of the Plejd cloud data. It is private to hass-plejd/pyplejd and may change with an update, so every
function answers "unknown" rather than raising when the data is not as expected. hass-plejd fetches it when it starts
or reloads.
"""

from __future__ import annotations

import json
from typing import Any, NamedTuple

from homeassistant.core import HomeAssistant

from .const import HASS_PLEJD_DOMAIN
from .plejd_words import SCHEDULE_SCENE_TYPES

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
                    scheduled = scheduled or kind in SCHEDULE_SCENE_TYPES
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


def _listening(raw: dict[str, Any], address: int) -> set[str]:
    """The outputs that list this address among their groups."""
    return {f"{lamp_id}:O:{o}" for lamp_id, groups in raw["outputGroups"].items() for o, listed in groups.items()
            if address in listed}


def sensor_outputs(hass: HomeAssistant, unique_id: str) -> set[str]:
    """The outputs a Plejd motion sensor controls: those listing its mesh address among their groups."""
    outputs: set[str] = set()
    try:
        device_id, _, number = unique_id.split(":")
        for raw in _raw_sites(hass):
            address = raw["inputAddress"].get(device_id, {}).get(number)
            if address is None or address == 255:
                continue
            outputs.update(_listening(raw, address))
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
            if outputs := _listening(raw, address):
                return address, outputs
    except _SHAPE_ERRORS:
        return None
    return None
