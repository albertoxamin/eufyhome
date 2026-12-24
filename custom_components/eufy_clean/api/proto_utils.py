"""Protobuf utilities for decoding Eufy Clean API responses."""

from __future__ import annotations

import base64
import logging
from functools import lru_cache
from typing import Any

_LOGGER = logging.getLogger(__name__)


def _enum_phrase(name: str) -> str:
    """E7053_MACHINE_TILTED -> machine tilted."""
    body = name.split("_", 1)[1] if "_" in name else name
    return body.replace("_", " ").lower()


@lru_cache(maxsize=1)
def _fault_phrases() -> dict[int, str]:
    """Numeric fault codes from the app's error-code protobuf enums."""
    from ..proto.cloud import error_code_list_standard_pb2 as standard
    from ..proto.cloud import error_code_list_t2080_pb2 as t2080
    from ..proto.cloud import error_code_list_t2265_pb2 as t2265
    from ..proto.cloud import error_code_list_t2320_pb2 as t2320

    phrases: dict[int, str] = {}
    for module in (t2080, t2265, t2320, standard):
        for attr in dir(module):
            desc = getattr(getattr(module, attr), "DESCRIPTOR", None)
            if desc is None or desc.name not in ("ErrorCodeList", "PromptCodeList"):
                continue
            for number, value in desc.values_by_number.items():
                if number:
                    phrases[number] = _enum_phrase(value.name)
    return phrases


def explain_fault_code(code: int) -> str | None:
    """Return the app's phrase for a numeric error or warning, if known."""
    return _fault_phrases().get(int(code))


# Work status state mapping (from proto enum)
WORK_STATUS_STATE_MAP = {
    0: "standby",
    1: "sleep",
    2: "fault",
    3: "charging",
    4: "fast_mapping",
    5: "cleaning",
    6: "remote_ctrl",
    7: "go_home",
    8: "cruising",
}

GO_WASH_MODE_MAP = {
    0: "navigation_to_wash",
    1: "washing",
    2: "drying",
}

STATION_OPERATION_LABELS = {
    "idle": "Idle",
    "washing": "Washing mop",
    "drying": "Drying mop",
    "removing_scale": "Removing scale",
    "collecting_dust": "Emptying dust bin",
    "navigation_to_wash": "Going to wash",
}

# Work mode mapping (from proto enum)
WORK_MODE_MAP = {
    0: "auto",
    1: "select_room",
    2: "select_zone",
    3: "spot",
    4: "fast_mapping",
    5: "global_cruise",
    6: "zones_cruise",
    7: "point_cruise",
    8: "scene",
    9: "smart_follow",
}


def decode_varint(data: bytes, pos: int = 0) -> tuple[int, int]:
    """Decode a varint from bytes, return (value, new_position)."""
    result = 0
    shift = 0
    while pos < len(data):
        byte = data[pos]
        result |= (byte & 0x7F) << shift
        pos += 1
        if not (byte & 0x80):
            break
        shift += 7
    return result, pos


def decode_protobuf_field(data: bytes, pos: int = 0) -> tuple[int, int, Any, int]:
    """
    Decode a single protobuf field.
    Returns (field_number, wire_type, value, new_position).
    """
    if pos >= len(data):
        return None, None, None, pos

    tag, pos = decode_varint(data, pos)
    field_number = tag >> 3
    wire_type = tag & 0x07

    value = None

    if wire_type == 0:  # Varint
        value, pos = decode_varint(data, pos)
    elif wire_type == 1:  # 64-bit
        value = int.from_bytes(data[pos : pos + 8], "little")
        pos += 8
    elif wire_type == 2:  # Length-delimited
        length, pos = decode_varint(data, pos)
        value = data[pos : pos + length]
        pos += length
    elif wire_type == 5:  # 32-bit
        value = int.from_bytes(data[pos : pos + 4], "little")
        pos += 4

    return field_number, wire_type, value, pos


def decode_work_status(base64_value: str) -> dict[str, Any]:
    """
    Decode work status protobuf message.

    WorkStatus message structure:
    - field 1: Mode (message with field 1 as enum)
    - field 2: State (enum)
    - field 3: Charging (message)
    - field 6: Cleaning (message)
    - field 7: GoWash (message)
    - field 8: GoHome (message)
    """
    try:
        # Handle length-delimited format (first byte is length)
        data = base64.b64decode(base64_value)

        if len(data) == 0:
            return {"state": "unknown", "mode": "unknown"}

        # Check if first byte is the length (delimited format)
        if data[0] == len(data) - 1:
            data = data[1:]  # Skip the length byte

        result = {
            "state": "unknown",
            "mode": "unknown",
            "charging": None,
            "cleaning": None,
            "go_home": None,
            "go_wash": None,
            "go_wash_mode": None,
        }

        pos = 0
        while pos < len(data):
            field_num, wire_type, value, pos = decode_protobuf_field(data, pos)

            if field_num is None:
                break

            if field_num == 1 and wire_type == 2:  # Mode message
                # Decode nested Mode message
                mode_data = value
                if len(mode_data) >= 2:
                    # Field 1 in Mode is the enum value
                    _, _, mode_value, _ = decode_protobuf_field(mode_data, 0)
                    if mode_value is not None:
                        result["mode"] = WORK_MODE_MAP.get(
                            mode_value, f"mode_{mode_value}"
                        )

            elif field_num == 2 and wire_type == 0:  # State enum
                result["state"] = WORK_STATUS_STATE_MAP.get(value, f"state_{value}")

            elif field_num == 3 and wire_type == 2:  # Charging message
                result["charging"] = True

            elif field_num == 6 and wire_type == 2:  # Cleaning message
                result["cleaning"] = True

            elif field_num == 7 and wire_type == 2 and isinstance(value, bytes):
                result["go_wash"] = True
                wash_mode = _get_nested_varint(value, 2)
                if wash_mode is not None:
                    result["go_wash_mode"] = GO_WASH_MODE_MAP.get(
                        wash_mode, f"mode_{wash_mode}"
                    )

            elif field_num == 8 and wire_type == 2:  # GoHome message
                result["go_home"] = True

        return result

    except Exception as err:
        _LOGGER.debug("Error decoding work status: %s (value: %s)", err, base64_value)
        return {"state": "unknown", "mode": "unknown"}


def decode_error_code(base64_value: str) -> dict[str, Any]:
    """
    Decode error code protobuf message.

    ErrorCode message structure:
    - field 1: last_time (uint64)
    - field 2: error (repeated uint32)
    - field 3: warn (repeated uint32)
    """
    try:
        data = base64.b64decode(base64_value)

        if len(data) == 0:
            return {"errors": [], "warnings": [], "error_text": "none"}

        # Check if first byte is the length (delimited format)
        if data[0] == len(data) - 1:
            data = data[1:]

        result = {
            "errors": [],
            "warnings": [],
            "error_text": "none",
        }

        pos = 0
        while pos < len(data):
            field_num, wire_type, value, pos = decode_protobuf_field(data, pos)

            if field_num is None:
                break

            if field_num == 2:  # error field
                if wire_type == 0:  # Single varint
                    result["errors"].append(value)
                elif wire_type == 2:  # Packed repeated
                    # Decode packed varints
                    inner_pos = 0
                    while inner_pos < len(value):
                        err_val, inner_pos = decode_varint(value, inner_pos)
                        result["errors"].append(err_val)

            elif field_num == 3:  # warn field
                if wire_type == 0:  # Single varint
                    result["warnings"].append(value)
                elif wire_type == 2:  # Packed repeated
                    inner_pos = 0
                    while inner_pos < len(value):
                        warn_val, inner_pos = decode_varint(value, inner_pos)
                        result["warnings"].append(warn_val)

        # Generate error text
        if result["errors"]:
            result["error_text"] = f"error_{result['errors'][0]}"
        elif result["warnings"]:
            result["error_text"] = f"warning_{result['warnings'][0]}"
        else:
            result["error_text"] = "none"

        return result

    except Exception as err:
        _LOGGER.debug("Error decoding error code: %s (value: %s)", err, base64_value)
        return {"errors": [], "warnings": [], "error_text": "none"}


def decode_clean_speed(value: Any) -> str:
    """Decode clean speed value."""
    speed_map = {
        0: "quiet",
        1: "standard",
        2: "turbo",
        3: "max",
    }

    if isinstance(value, int):
        return speed_map.get(value, "standard")

    if isinstance(value, str):
        # Check if it's a single digit
        if len(value) == 1 and value.isdigit():
            return speed_map.get(int(value), "standard")

        # Check if it's base64 encoded
        try:
            if "=" in value or len(value) > 4:
                data = base64.b64decode(value)
                if len(data) >= 1:
                    # Try to extract speed value
                    if data[0] == len(data) - 1 and len(data) > 1:
                        data = data[1:]

                    pos = 0
                    while pos < len(data):
                        field_num, wire_type, field_value, pos = decode_protobuf_field(
                            data, pos
                        )
                        if field_num == 1 and wire_type == 0:
                            return speed_map.get(field_value, "standard")

                    # Fallback: use first byte
                    return speed_map.get(data[0], "standard")
        except Exception:
            pass

        # Return as lowercase string
        return value.lower()

    return "standard"


def is_base64_encoded(value: str) -> bool:
    """Check if a string appears to be base64 encoded."""
    if not isinstance(value, str):
        return False

    # Check for base64 characteristics
    if len(value) < 4:
        return False

    # Check for padding or typical base64 characters
    try:
        # If it decodes successfully and has non-printable chars, likely base64
        base64.b64decode(value)
        # Check if original string only has base64 chars
        import re

        if re.match(r"^[A-Za-z0-9+/]*={0,2}$", value):
            return True
    except Exception:
        pass

    return False


def encode_varint(value: int) -> bytes:
    """Encode an integer as a varint."""
    result = []
    while value > 127:
        result.append((value & 0x7F) | 0x80)
        value >>= 7
    result.append(value)
    return bytes(result)


def encode_protobuf_message(message: Any, has_length: bool = True) -> str:
    """Serialize a protobuf message to a base64 DPS value."""
    out = message.SerializeToString()
    if has_length:
        out = encode_varint(len(out)) + out
    return base64.b64encode(out).decode()


def encode_protobuf_field(field_number: int, wire_type: int, value: Any) -> bytes:
    """
    Encode a single protobuf field.
    wire_type: 0 = varint, 2 = length-delimited
    """
    tag = (field_number << 3) | wire_type
    result = encode_varint(tag)

    if wire_type == 0:  # Varint
        result += encode_varint(value)
    elif wire_type == 2:  # Length-delimited
        if isinstance(value, bytes):
            result += encode_varint(len(value))
            result += value
        elif isinstance(value, str):
            value_bytes = value.encode("utf-8")
            result += encode_varint(len(value_bytes))
            result += value_bytes

    return result


def encode_control_command(method: int, params: dict[str, Any] | None = None) -> str:
    """
    Encode a ModeCtrlRequest protobuf message.

    ModeCtrlRequest structure:
    - field 1: method (enum/varint)
    - field 2: seq (uint32) - optional
    - field 3: auto_clean (message) - for START_AUTO_CLEAN

    Methods:
    - 0: START_AUTO_CLEAN
    - 1: START_SELECT_ROOMS_CLEAN
    - 3: START_SPOT_CLEAN
    - 6: START_GOHOME
    - 12: STOP_TASK
    - 13: PAUSE_TASK
    - 14: RESUME_TASK
    """
    # Build the message
    message = b""

    # Field 1: method (varint)
    message += encode_protobuf_field(1, 0, method)

    # For START_AUTO_CLEAN, add auto_clean message with clean_times = 1
    if method == 0 and params:
        # AutoClean message: field 1 = clean_times
        auto_clean_msg = encode_protobuf_field(1, 0, params.get("clean_times", 1))
        message += encode_protobuf_field(3, 2, auto_clean_msg)

    # Add length prefix (delimited format)
    result = encode_varint(len(message)) + message

    return base64.b64encode(result).decode()


def encode_clean_speed_command(speed_index: int) -> str:
    """
    Encode a clean speed command.
    For novel API, this is just the speed index as a varint.
    """
    # Simple encoding - just the value
    return str(speed_index)


# Control method constants
CONTROL_START_AUTO_CLEAN = 0
CONTROL_START_SELECT_ROOMS_CLEAN = 1
CONTROL_START_SELECT_ZONES_CLEAN = 2
CONTROL_START_SPOT_CLEAN = 3
CONTROL_START_GOHOME = 6
CONTROL_STOP_TASK = 12
CONTROL_PAUSE_TASK = 13
CONTROL_RESUME_TASK = 14
CONTROL_START_SCENE_CLEAN = 24


SUCTION_LEVELS = {"quiet": 0, "standard": 1, "turbo": 2, "max": 3}
MOP_LEVELS = {"low": 0, "medium": 1, "high": 2}


def encode_rooms_custom_command(
    rooms: list[dict[str, Any]],
    map_id: int = 0,
) -> str:
    """Store per-room suction and mop, then a custom room clean can use them.

    Each room is ``{"id", "suction", "mop"}``. Suction is quiet, standard,
    turbo, or max. Mop is low, medium, or high.
    """
    from ..proto.cloud import map_edit_pb2

    req = map_edit_pb2.MapEditRequest()
    req.method = map_edit_pb2.MapEditRequest.SET_ROOMS_CUSTOM
    if map_id:
        req.map_id = int(map_id)
    custom = req.rooms_custom
    custom.custom_enable.value = True
    for order, room in enumerate(rooms, start=1):
        ranked = custom.rooms_order.rooms.add()
        ranked.id = int(room["id"])
        ranked.order = order
        parm = custom.rooms_parm.rooms.add()
        parm.id = int(room["id"])
        parm.custom.clean_type.value = {
            "vacuum": CLEAN_TYPE_SWEEP_ONLY,
            "mop": CLEAN_TYPE_MOP_ONLY,
            "both": CLEAN_TYPE_SWEEP_AND_MOP,
        }.get(str(room.get("kind") or "both"), CLEAN_TYPE_SWEEP_AND_MOP)
        parm.custom.fan.suction = SUCTION_LEVELS[str(room["suction"])]
        parm.custom.mop_mode.level = MOP_LEVELS[str(room["mop"])]
        parm.custom.clean_times = int(room.get("times") or 1)
    return encode_protobuf_message(req)


def encode_room_clean_command(
    room_ids: list[int],
    clean_times: int = 1,
    map_id: int = 0,
    releases: int = 0,
    customize: bool = False,
) -> str:
    """
    Encode a SelectRoomsClean command for cleaning specific rooms.

    ModeCtrlRequest with method = START_SELECT_ROOMS_CLEAN (1)
    SelectRoomsClean structure:
    - field 1: rooms (repeated Room message)
      - Room: field 1 = id, field 2 = order
    - field 2: clean_times
    """
    # Build SelectRoomsClean message
    select_rooms = b""

    # Field 1: rooms (repeated)
    for order, room_id in enumerate(room_ids):
        # Build Room message: field 1 = id, field 2 = order
        room_msg = encode_protobuf_field(1, 0, room_id)
        room_msg += encode_protobuf_field(2, 0, order + 1)
        select_rooms += encode_protobuf_field(1, 2, room_msg)

    # Field 2: clean_times
    select_rooms += encode_protobuf_field(2, 0, clean_times)
    if map_id:
        select_rooms += encode_protobuf_field(3, 0, int(map_id))
    if releases:
        select_rooms += encode_protobuf_field(4, 0, int(releases))
    if customize:
        select_rooms += encode_protobuf_field(5, 0, 1)

    # Build ModeCtrlRequest
    message = b""
    # Field 1: method = START_SELECT_ROOMS_CLEAN (1)
    message += encode_protobuf_field(1, 0, CONTROL_START_SELECT_ROOMS_CLEAN)
    # Field 4: select_rooms_clean
    message += encode_protobuf_field(4, 2, select_rooms)

    # Add length prefix (delimited format)
    result = encode_varint(len(message)) + message

    return base64.b64encode(result).decode()


def square_corners(x: int, y: int, size: int) -> list[tuple[int, int]]:
    """Four corners of an axis-aligned square, centre ``(x, y)``, side ``size``.

    Coordinates are map centimetres, the same frame as the robot pose.
    Order is p0..p3 around the square.
    """
    half = int(size) // 2
    return [
        (int(x) - half, int(y) - half),
        (int(x) + half, int(y) - half),
        (int(x) + half, int(y) + half),
        (int(x) - half, int(y) + half),
    ]


def _fill_quad(quad: Any, corners: list[tuple[int, int]]) -> None:
    points = (quad.p0, quad.p1, quad.p2, quad.p3)
    for point, (px, py) in zip(points, corners, strict=False):
        point.x = int(px)
        point.y = int(py)


def encode_zones_clean_command(
    quads: list[list[tuple[int, int]]],
    clean_times: int | list[int] = 1,
    map_id: int = 0,
    releases: int = 0,
) -> str:
    """Encode ModeCtrlRequest START_SELECT_ZONES_CLEAN for several quadrangles.

    ``quads`` is one list of corners per zone; the proto's ``zones`` field
    is repeated, so one command cleans them all in a single job.
    ``clean_times`` is one pass count for every zone, or one per zone.
    Corners are centimetres, p0..p3. map_id and releases come from the
    current floor; 0 leaves the proto default.
    """
    from ..proto.cloud import control_pb2

    if isinstance(clean_times, list):
        times = [int(value) for value in clean_times] or [1]
    else:
        times = [int(clean_times)]
    req = control_pb2.ModeCtrlRequest()
    req.method = CONTROL_START_SELECT_ZONES_CLEAN
    for index, corners in enumerate(quads):
        zone = req.select_zones_clean.zones.add()
        _fill_quad(zone.quadrangle, corners)
        zone.clean_times = times[index] if index < len(times) else times[-1]
    if map_id:
        req.select_zones_clean.map_id = int(map_id)
    if releases:
        req.select_zones_clean.releases = int(releases)
    return encode_protobuf_message(req)


def encode_zone_clean_command(
    corners: list[tuple[int, int]],
    clean_times: int = 1,
    map_id: int = 0,
    releases: int = 0,
) -> str:
    """Encode ModeCtrlRequest START_SELECT_ZONES_CLEAN for one quadrangle.

    Corners are centimetres, p0..p3. map_id and releases come from the
    current floor; 0 leaves the proto default.
    """
    return encode_zones_clean_command([corners], clean_times, map_id, releases)


def encode_square_clean_command(
    x: int,
    y: int,
    size: int,
    clean_times: int = 1,
    map_id: int = 0,
    releases: int = 0,
) -> str:
    """Encode a square zone clean. ``x`` and ``y`` are the centre in centimetres."""
    return encode_zone_clean_command(
        square_corners(x, y, size), clean_times, map_id, releases
    )


def encode_restricted_zones_command(
    virtual_walls: list[tuple[tuple[int, int], tuple[int, int]]],
    forbidden: list[list[tuple[int, int]]],
    ban_mop: list[list[tuple[int, int]]],
    map_id: int = 0,
    releases: int = 0,
) -> str:
    """Encode MapEditRequest SET_RESTRICTED_ZONES for the whole zone list.

    Virtual walls are copied through. No-go and no-mop replace the previous set.
    """
    from ..proto.cloud import map_edit_pb2

    req = map_edit_pb2.MapEditRequest()
    req.method = map_edit_pb2.MapEditRequest.SET_RESTRICTED_ZONES
    if map_id:
        req.map_id = int(map_id)
    zone = req.restricted_zone
    if map_id:
        zone.map_id = int(map_id)
    if releases:
        zone.releases = int(releases)
    for start, end in virtual_walls:
        line = zone.virtual_walls.add()
        line.p0.x, line.p0.y = int(start[0]), int(start[1])
        line.p1.x, line.p1.y = int(end[0]), int(end[1])
    for corners in forbidden:
        _fill_quad(zone.forbidden_zones.add(), corners)
    for corners in ban_mop:
        _fill_quad(zone.ban_mop_zones.add(), corners)
    return encode_protobuf_message(req)


def decode_scene_list(base64_value: str) -> list[dict[str, Any]]:
    """
    Decode SceneResponse protobuf from DPS SCENE_LIST (180).

    SceneResponse structure:
    - field 1: varint (version/type)
    - field 2: varint (config flag)
    - field 3: string (empty)
    - field 4: repeated Scene message
      - field 1: message { field 1: scene_id (varint, creation timestamp) }
      - field 3: enabled (varint, 1=active)
      - field 4: name (string, UTF-8)
      - field 5: varint (flag)

    Returns list of {"scene_id": int, "name": str, "enabled": bool}.
    """
    if not base64_value or not isinstance(base64_value, str):
        return []
    try:
        data = base64.b64decode(base64_value)
        if len(data) < 2:
            return []

        # Strip length prefix
        length, pos_after = decode_varint(data, 0)
        if 0 < length == len(data) - pos_after:
            data = data[pos_after:]

        scenes: list[dict[str, Any]] = []
        pos = 0
        while pos < len(data):
            field_num, wire_type, value, pos = decode_protobuf_field(data, pos)
            if field_num is None:
                break
            if field_num == 4 and wire_type == 2 and isinstance(value, bytes):
                scene = _decode_single_scene(value)
                if scene:
                    scenes.append(scene)

        return scenes
    except Exception as err:
        _LOGGER.debug("Error decoding scene list: %s", err)
        return []


def _decode_single_scene(data: bytes) -> dict[str, Any] | None:
    """Decode a single Scene message from the repeated field 4 entries."""
    scene_id = None
    name = ""
    enabled = True

    pos = 0
    while pos < len(data):
        field_num, wire_type, value, pos = decode_protobuf_field(data, pos)
        if field_num is None:
            break
        if field_num == 1 and wire_type == 2 and isinstance(value, bytes):
            # Nested message with field 1 = scene_id
            inner_fn, inner_wt, inner_val, _ = decode_protobuf_field(value, 0)
            if inner_fn == 1 and inner_wt == 0:
                scene_id = inner_val
        elif field_num == 3 and wire_type == 0:
            enabled = value != 0
        elif field_num == 4 and wire_type == 2 and isinstance(value, bytes):
            try:
                name = value.decode("utf-8")
            except UnicodeDecodeError:
                name = ""

    if scene_id is not None and name:
        return {"scene_id": scene_id, "name": name, "enabled": enabled}
    return None


def encode_scene_clean_command(scene_id: int) -> str:
    """
    Encode a ModeCtrlRequest to start a scene clean.

    ModeCtrlRequest structure:
    - field 1: method = START_SCENE_CLEAN (24)
    - field 14: SceneClean { field 1: scene_id }

    The oneof param fields are numbered sequentially (3-13 for methods 0-10,
    14 for SceneClean) regardless of the method enum value.
    """
    scene_clean_msg = encode_protobuf_field(1, 0, scene_id)

    message = b""
    message += encode_protobuf_field(1, 0, CONTROL_START_SCENE_CLEAN)
    message += encode_protobuf_field(14, 2, scene_clean_msg)

    result = encode_varint(len(message)) + message
    return base64.b64encode(result).decode()


def _dnd_clock(message: bytes) -> tuple[int | None, int | None]:
    """Read hour (field 1) and minute (field 2) from one Do Not Disturb time."""
    hour: int | None = None
    minute: int | None = None
    pos = 0
    while pos < len(message):
        field, _wire, value, pos = decode_protobuf_field(message, pos)
        if field is None:
            break
        if field == 1 and isinstance(value, int):
            hour = value
        elif field == 2 and isinstance(value, int):
            minute = value
    return hour, minute


def decode_dnd(base64_value: str) -> dict[str, Any]:
    """
    Decode DND (Do Not Disturb) protobuf from DPS 157.

    Structure:
    - field 2 (message):
      - field 1 (message): { field 1: enabled (varint, 1=on, 0=off) }
      - field 2 (message): { field 1: start_hour, field 2: start_minute }
      - field 3 (message): { field 1: end_hour, field 2: end_minute }

    A missing minute stays 0.
    """
    result = {
        "enabled": False,
        "start_hour": 22,
        "start_minute": 0,
        "end_hour": 8,
        "end_minute": 0,
    }
    if not base64_value or not isinstance(base64_value, str):
        return result
    try:
        data = base64.b64decode(base64_value)
        if len(data) < 2:
            return result

        # Strip length prefix
        length, pos_after = decode_varint(data, 0)
        if 0 < length == len(data) - pos_after:
            data = data[pos_after:]

        pos = 0
        while pos < len(data):
            field_num, wire_type, value, pos = decode_protobuf_field(data, pos)
            if field_num is None:
                break
            if field_num == 2 and wire_type == 2 and isinstance(value, bytes):
                # Parse the DND schedule message
                inner_pos = 0
                while inner_pos < len(value):
                    f, wt, v, inner_pos = decode_protobuf_field(value, inner_pos)
                    if f is None:
                        break
                    if f == 1 and wt == 2 and isinstance(v, bytes):
                        vf, _, vv, _ = decode_protobuf_field(v, 0)
                        if vf == 1:
                            result["enabled"] = vv != 0
                    elif f == 2 and wt == 2 and isinstance(v, bytes):
                        hour, minute = _dnd_clock(v)
                        if hour is not None:
                            result["start_hour"] = hour
                        if minute is not None:
                            result["start_minute"] = minute
                    elif f == 3 and wt == 2 and isinstance(v, bytes):
                        hour, minute = _dnd_clock(v)
                        if hour is not None:
                            result["end_hour"] = hour
                        if minute is not None:
                            result["end_minute"] = minute

        return result
    except Exception as err:
        _LOGGER.debug("Error decoding DND: %s", err)
        return result


def encode_dnd(
    enabled: bool,
    start_hour: int,
    end_hour: int,
    start_minute: int = 0,
    end_minute: int = 0,
) -> str:
    """
    Encode DND protobuf for DPS 157.

    Mirrors the decoded structure:
    field 1: empty string
    field 2 (message):
      field 1 (message): { field 1: enabled (0 or 1) }
      field 2 (message): { field 1: start_hour, field 2: start_minute }
      field 3 (message): { field 1: end_hour, field 2: end_minute }
    """
    enabled_msg = encode_protobuf_field(1, 0, 1 if enabled else 0)
    start_msg = encode_protobuf_field(1, 0, start_hour) + encode_protobuf_field(
        2, 0, start_minute
    )
    end_msg = encode_protobuf_field(1, 0, end_hour) + encode_protobuf_field(
        2, 0, end_minute
    )

    schedule = b""
    schedule += encode_protobuf_field(1, 2, enabled_msg)
    schedule += encode_protobuf_field(2, 2, start_msg)
    schedule += encode_protobuf_field(3, 2, end_msg)

    message = b""
    message += encode_protobuf_field(1, 2, b"")  # empty string field 1
    message += encode_protobuf_field(2, 2, schedule)

    result = encode_varint(len(message)) + message
    return base64.b64encode(result).decode()


def decode_cleaning_statistics(base64_value: str) -> dict[str, Any]:
    """
    Decode cleaning statistics protobuf from DPS 167.

    Structure:
    - field 1: { field 1: total_cleans, field 2: type_count }
    - field 2: { field 1: total_area, field 2: total_time_min, field 3: sessions }
    - field 3: { field 1: area2, field 2: time2, field 3: sessions2 }

    Returns {"total_cleans": int, "total_area": int, "total_time_min": int, "total_sessions": int}.
    """
    result = {
        "total_cleans": 0,
        "total_area": 0,
        "total_time_min": 0,
        "total_sessions": 0,
    }
    if not base64_value or not isinstance(base64_value, str):
        return result
    try:
        data = base64.b64decode(base64_value)
        if len(data) < 2:
            return result

        length, pos_after = decode_varint(data, 0)
        if 0 < length == len(data) - pos_after:
            data = data[pos_after:]

        pos = 0
        while pos < len(data):
            field_num, wire_type, value, pos = decode_protobuf_field(data, pos)
            if field_num is None:
                break
            if field_num == 1 and wire_type == 2 and isinstance(value, bytes):
                inner_pos = 0
                while inner_pos < len(value):
                    f, wt, v, inner_pos = decode_protobuf_field(value, inner_pos)
                    if f is None:
                        break
                    if f == 1 and wt == 0:
                        result["total_cleans"] = v
            elif field_num == 2 and wire_type == 2 and isinstance(value, bytes):
                inner_pos = 0
                while inner_pos < len(value):
                    f, wt, v, inner_pos = decode_protobuf_field(value, inner_pos)
                    if f is None:
                        break
                    if f == 1 and wt == 0:
                        result["total_area"] = v
                    elif f == 2 and wt == 0:
                        result["total_time_min"] = v
                    elif f == 3 and wt == 0:
                        result["total_sessions"] = v

        return result
    except Exception as err:
        _LOGGER.debug("Error decoding cleaning statistics: %s", err)
        return result


def decode_consumables(base64_value: str) -> dict[str, Any]:
    """
    Decode consumables/accessories protobuf from DPS 168.

    Structure (field 1 outer message):
    - field 1.1: rolling_brush usage hours
    - field 2.1: side_brush usage hours
    - field 3.1: filter usage hours
    - field 4.1: mop_pad usage hours
    - field 5.1: other_brush usage hours
    - field 6.1: sensor usage hours
    - field 7.1: runtime_hours (total device runtime)

    Returns dict with usage hours for each consumable.
    """
    field_map = {
        1: "rolling_brush",
        2: "side_brush",
        3: "filter",
        4: "mop_pad",
        5: "other_brush",
        6: "sensor",
        7: "runtime_hours",
    }
    result = dict.fromkeys(field_map.values(), 0)
    if not base64_value or not isinstance(base64_value, str):
        return result
    try:
        data = base64.b64decode(base64_value)
        if len(data) < 2:
            return result

        length, pos_after = decode_varint(data, 0)
        if 0 < length == len(data) - pos_after:
            data = data[pos_after:]

        pos = 0
        while pos < len(data):
            field_num, wire_type, value, pos = decode_protobuf_field(data, pos)
            if field_num is None:
                break
            # Outer field 1 contains the consumables message
            if field_num == 1 and wire_type == 2 and isinstance(value, bytes):
                inner_pos = 0
                while inner_pos < len(value):
                    f, wt, v, inner_pos = decode_protobuf_field(value, inner_pos)
                    if f is None:
                        break
                    if f in field_map:
                        if wt == 2 and isinstance(v, bytes):
                            # Nested message: { field 1: value }
                            vf, _, vv, _ = decode_protobuf_field(v, 0)
                            if vf == 1:
                                result[field_map[f]] = vv
                        elif wt == 0:
                            result[field_map[f]] = v
                break  # Only first field 1

        return result
    except Exception as err:
        _LOGGER.debug("Error decoding consumables: %s", err)
        return result


# Clean type constants
CLEAN_TYPE_SWEEP_ONLY = 0
CLEAN_TYPE_MOP_ONLY = 1
CLEAN_TYPE_SWEEP_AND_MOP = 2
CLEAN_TYPE_SWEEP_THEN_MOP = 3


def decode_clean_param(base64_value: str) -> dict[str, Any] | None:
    """
    Decode CleanParamRequest protobuf from DPS CLEANING_PARAMETERS (154).

    Returns dict with clean_type, mop_level, clean_extent, clean_times if present.
    Returns None if decoding fails. If clean_type or mop_level is present, device
    supports clean type (sweep/mop) selection.
    """
    if not base64_value or not isinstance(base64_value, str):
        return None
    try:
        data = base64.b64decode(base64_value)
        if len(data) < 2:
            return None
        result: dict[str, Any] = {}
        # Length prefix (varint) then message, or raw message
        length, pos_after_varint = decode_varint(data, 0)
        if pos_after_varint + length <= len(data):
            message = data[pos_after_varint : pos_after_varint + length]
        else:
            message = data
        pos = 0
        # Parse outer: field 1, type 2 = CleanParam bytes
        while pos < len(message):
            field_num, wire_type, value, pos = decode_protobuf_field(message, pos)
            if field_num is None:
                break
            if field_num == 1 and wire_type == 2 and isinstance(value, bytes):
                inner_pos = 0
                while inner_pos < len(value):
                    f, wt, v, inner_pos = decode_protobuf_field(value, inner_pos)
                    if f is None:
                        break
                    if f == 1 and wt == 0:
                        result["clean_type"] = v
                    elif f == 1 and wt == 2 and isinstance(v, bytes):
                        fi, _, vi, _ = decode_protobuf_field(v, 0)
                        result["clean_type"] = vi if fi == 1 else 0
                    elif f == 3 and wt == 2 and isinstance(v, bytes):
                        fi, _, vi, _ = decode_protobuf_field(v, 0)
                        result["clean_extent"] = vi if fi == 1 else 0
                    elif f == 4 and wt == 2 and isinstance(v, bytes):
                        mop_level = 0
                        mop_pos = 0
                        while mop_pos < len(v):
                            fi, _, vi, mop_pos = decode_protobuf_field(v, mop_pos)
                            if fi is None:
                                break
                            if fi == 1:
                                mop_level = vi
                            elif fi == 2:
                                result["corner_clean"] = vi
                        result["mop_level"] = mop_level
                    elif f == 7 and wt == 0:
                        result["clean_times"] = v
                break
        return result if result else None
    except Exception:
        return None


# Mop level constants
MOP_LEVEL_LOW = 0
MOP_LEVEL_MEDIUM = 1
MOP_LEVEL_HIGH = 2

# Station status state mapping (StationResponse.StationStatus.State)
STATION_STATE_MAP = {0: "idle", 1: "washing", 2: "drying", 3: "removing_scale"}

ACTIVE_STATION_OPERATIONS = frozenset(
    {
        "washing",
        "drying",
        "removing_scale",
        "collecting_dust",
        "navigation_to_wash",
    }
)


def derive_station_operation(
    station_status: dict[str, Any],
    work_status: dict[str, Any] | None = None,
) -> str:
    """Return the active base-station operation, if any."""
    if station_status.get("collecting_dust"):
        return "collecting_dust"

    state = station_status.get("state", "idle")
    if state in ACTIVE_STATION_OPERATIONS:
        return state

    if work_status:
        go_wash_mode = work_status.get("go_wash_mode")
        if go_wash_mode in ACTIVE_STATION_OPERATIONS:
            return go_wash_mode
        if work_status.get("go_wash"):
            return "navigation_to_wash"

    return "idle"


def station_operation_label(operation: str) -> str:
    """Return a human-readable label for a station operation."""
    return STATION_OPERATION_LABELS.get(operation, operation.replace("_", " ").title())


# Water level mapping
WATER_LEVEL_MAP = {0: "empty", 1: "very_low", 2: "low", 3: "medium", 4: "high"}

# Clean extent constants
CLEAN_EXTENT_NORMAL = 0
CLEAN_EXTENT_NARROW = 1  # Deep clean
CLEAN_EXTENT_QUICK = 2


def encode_clean_param(
    clean_type: int | None = None,
    mop_level: int | None = None,
    clean_extent: int | None = None,
    clean_times: int = 1,
    corner_clean: int | None = None,
) -> str:
    """
    Encode CleanParamRequest protobuf message.

    CleanParamRequest structure:
    - field 1: clean_param (CleanParam message)

    CleanParam structure:
    - field 1: clean_type (CleanType message with field 1 = value enum)
    - field 3: clean_extent (CleanExtent message with field 1 = value enum)
    - field 4: mop_mode (level in field 1, corner clean in field 2)
    - field 7: clean_times (uint32)
    """
    # Build CleanParam message
    clean_param = b""

    # Field 1: clean_type
    if clean_type is not None:
        # CleanType message: field 1 = value (enum)
        clean_type_msg = encode_protobuf_field(1, 0, clean_type)
        clean_param += encode_protobuf_field(1, 2, clean_type_msg)

    # Field 3: clean_extent
    if clean_extent is not None:
        clean_extent_msg = encode_protobuf_field(1, 0, clean_extent)
        clean_param += encode_protobuf_field(3, 2, clean_extent_msg)

    # Field 4: mop_mode. Corner clean 1 is the deep edge-hugging pass.
    if mop_level is not None or corner_clean is not None:
        mop_mode_msg = b""
        if mop_level is not None:
            mop_mode_msg += encode_protobuf_field(1, 0, mop_level)
        if corner_clean is not None:
            mop_mode_msg += encode_protobuf_field(2, 0, corner_clean)
        clean_param += encode_protobuf_field(4, 2, mop_mode_msg)

    # Field 7: clean_times
    clean_param += encode_protobuf_field(7, 0, clean_times)

    # Build CleanParamRequest message
    message = encode_protobuf_field(1, 2, clean_param)

    # Add length prefix (delimited format)
    result = encode_varint(len(message)) + message

    return base64.b64encode(result).decode()


def decode_station_status(base64_value: str) -> dict[str, Any]:
    """
    Decode StationResponse protobuf from DPS 173.

    StationResponse structure:
    - field 1 (message): auto_cfg_status (AutoActionCfg)
      - field 1 (message): wash config → field 3 (varint): cfg (0=CLOSE, 1=STANDARD)
      - field 6 (message): collectdust_v2 → field 1 (message): sw → field 1 (varint): enabled
    - field 2 (message): station_status
      - field 1 (varint): connected
      - field 2 (varint): state enum
      - field 3 (varint): collecting_dust
    - field 5 (message): clean_water → field 1 (varint): percentage 0-100
    """
    defaults: dict[str, Any] = {
        "connected": False,
        "state": "idle",
        "collecting_dust": False,
        "clean_water_pct": 0,
        "auto_empty_enabled": False,
        "auto_wash_enabled": False,
    }
    if not base64_value or not isinstance(base64_value, str):
        return defaults
    try:
        data = base64.b64decode(base64_value)
        if len(data) < 2:
            return defaults

        # Strip length prefix
        length, pos_after = decode_varint(data, 0)
        if 0 < length == len(data) - pos_after:
            data = data[pos_after:]

        result = dict(defaults)
        pos = 0
        while pos < len(data):
            field_num, wire_type, value, pos = decode_protobuf_field(data, pos)
            if field_num is None:
                break

            if field_num == 1 and wire_type == 2 and isinstance(value, bytes):
                # AutoActionCfg
                result.update(_decode_auto_action_cfg(value))

            elif field_num == 2 and wire_type == 2 and isinstance(value, bytes):
                # StationStatus
                result.update(_decode_station_status_inner(value))

            elif field_num == 5 and wire_type == 2 and isinstance(value, bytes):
                # clean_water message → field 1: percentage
                f, _, v, _ = decode_protobuf_field(value, 0)
                if f == 1:
                    result["clean_water_pct"] = v

        return result
    except Exception as err:
        _LOGGER.debug(
            "Error decoding station status: %s (value: %s)", err, base64_value
        )
        return defaults


def enrich_station_status(
    station_status: dict[str, Any],
    work_status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach derived station operation fields to decoded station status."""
    enriched = dict(station_status)
    operation = derive_station_operation(enriched, work_status)
    enriched["operation"] = operation
    enriched["operation_label"] = station_operation_label(operation)
    enriched["is_busy"] = operation in ACTIVE_STATION_OPERATIONS
    return enriched


def _decode_auto_action_cfg(data: bytes) -> dict[str, Any]:
    """Decode AutoActionCfg nested message from StationResponse field 1."""
    result: dict[str, Any] = {}
    pos = 0
    while pos < len(data):
        f, wt, v, pos = decode_protobuf_field(data, pos)
        if f is None:
            break
        if f == 1 and wt == 2 and isinstance(v, bytes):
            # wash config → field 3: cfg varint (0=CLOSE, 1=STANDARD)
            wash_cfg = _get_nested_varint(v, 3)
            if wash_cfg is not None:
                result["auto_wash_enabled"] = wash_cfg != 0
        elif f == 6 and wt == 2 and isinstance(v, bytes):
            # collectdust_v2 → field 1 (sw) → field 1 (enabled)
            inner_f, inner_wt, inner_v, _ = decode_protobuf_field(v, 0)
            if inner_f == 1 and inner_wt == 2 and isinstance(inner_v, bytes):
                sw_f, _, sw_v, _ = decode_protobuf_field(inner_v, 0)
                if sw_f == 1:
                    result["auto_empty_enabled"] = sw_v != 0
    return result


def _get_nested_varint(data: bytes, target_field: int) -> int | None:
    """Get a varint value from a specific field number inside a message."""
    pos = 0
    while pos < len(data):
        f, wt, v, pos = decode_protobuf_field(data, pos)
        if f is None:
            break
        if f == target_field and wt == 0:
            return v
    return None


def _decode_station_status_inner(data: bytes) -> dict[str, Any]:
    """Decode StationStatus nested message from StationResponse field 2."""
    result: dict[str, Any] = {}
    pos = 0
    while pos < len(data):
        f, wt, v, pos = decode_protobuf_field(data, pos)
        if f is None:
            break
        if wt != 0:
            continue
        if f == 1:
            result["connected"] = v != 0
        elif f == 2:
            result["state"] = STATION_STATE_MAP.get(v, f"state_{v}")
        elif f == 3:
            result["collecting_dust"] = v != 0
    return result


# Manual command field numbers for StationRequest.ManualActionCmd
_MANUAL_CMD_FIELDS = {
    "self_maintain": 1,
    "go_dry": 2,
    "go_collect_dust": 3,
    "go_selfcleaning": 4,
}


def encode_station_manual_cmd(cmd_name: str) -> str:
    """
    Encode a StationRequest with a ManualActionCmd.

    StationRequest structure:
    - field 2 (message): ManualActionCmd
      - field N (varint): True  (N depends on cmd_name)

    cmd_name: one of self_maintain, go_dry, go_collect_dust, go_selfcleaning
    """
    field_num = _MANUAL_CMD_FIELDS.get(cmd_name)
    if field_num is None:
        raise ValueError(f"Unknown station manual command: {cmd_name}")

    # Build ManualActionCmd message
    manual_cmd = encode_protobuf_field(field_num, 0, 1)

    # Wrap in StationRequest field 2
    message = encode_protobuf_field(2, 2, manual_cmd)

    # Add length prefix
    result = encode_varint(len(message)) + message
    return base64.b64encode(result).decode()


def encode_station_auto_cfg(
    auto_empty: bool | None = None,
    auto_wash: bool | None = None,
) -> str:
    """
    Encode a StationRequest with AutoActionCfg.

    StationRequest structure:
    - field 1 (message): AutoActionCfg
      - field 1 (message): wash → field 3 (varint): cfg (1=STANDARD, 0=CLOSE)
      - field 6 (message): collectdust_v2 → field 1 (message): sw → field 1 (varint)

    Only provided fields are included.
    """
    auto_cfg = b""

    if auto_wash is not None:
        # wash config: field 1 → { field 3: cfg value }
        wash_inner = encode_protobuf_field(3, 0, 1 if auto_wash else 0)
        auto_cfg += encode_protobuf_field(1, 2, wash_inner)

    if auto_empty is not None:
        # collectdust_v2: field 6 → { field 1 (sw) → { field 1: value } }
        sw_inner = encode_protobuf_field(1, 0, 1 if auto_empty else 0)
        sw_msg = encode_protobuf_field(1, 2, sw_inner)
        auto_cfg += encode_protobuf_field(6, 2, sw_msg)

    # Wrap in StationRequest field 1
    message = encode_protobuf_field(1, 2, auto_cfg)

    # Add length prefix
    result = encode_varint(len(message)) + message
    return base64.b64encode(result).decode()


_ROOM_SCENE_NAMES: dict[int, str] = {
    1: "Study",
    2: "Bedroom",
    3: "Restroom",
    4: "Kitchen",
    5: "Living Room",
    6: "Dining Room",
    7: "Corridor",
}


def _coerce_proto_bytes(value: Any) -> bytes | None:
    """Normalize a DPS value to raw protobuf bytes."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        if not value:
            return None
        try:
            if is_base64_encoded(value):
                return base64.b64decode(value)
        except Exception:
            pass
        try:
            return base64.b64decode(value)
        except Exception:
            return value.encode("utf-8")
    return None


def _proto_parse_candidates(data: bytes) -> list[bytes]:
    """Return raw and length-stripped protobuf payloads."""
    if not data:
        return []
    candidates = [data]
    length, pos = decode_varint(data, 0)
    if 0 < length <= len(data) - pos:
        stripped = data[pos : pos + length]
        if stripped and stripped not in candidates:
            candidates.append(stripped)
    if len(data) > 1 and data[0] == len(data) - 1:
        single = data[1:]
        if single not in candidates:
            candidates.append(single)
    return candidates


def _room_name_from_scene(room: Any) -> str:
    name = (getattr(room, "name", "") or "").strip()
    if name:
        return name
    scene = getattr(room, "scene", None)
    if scene is not None and getattr(scene, "type", 0):
        return _ROOM_SCENE_NAMES.get(scene.type, f"Room {room.id}")
    return f"Room {room.id}"


def parse_rooms_from_map_dps(value: Any) -> list[dict[str, Any]]:
    """Parse room segments from MAP_DATA DPS (RoomParams or UniversalDataResponse)."""
    from ..proto.cloud import stream_pb2, universal_data_pb2

    data = _coerce_proto_bytes(value)
    if not data:
        return []

    for candidate in _proto_parse_candidates(data):
        try:
            universal = universal_data_pb2.UniversalDataResponse()
            universal.ParseFromString(candidate)
            if universal.cur_map_room.data:
                return [
                    {
                        "id": room.id,
                        "name": (room.name or "").strip() or f"Room {room.id}",
                    }
                    for room in universal.cur_map_room.data
                    if room.id
                ]
        except Exception:
            pass

        try:
            room_params = stream_pb2.RoomParams()
            room_params.ParseFromString(candidate)
            if room_params.rooms:
                return [
                    {"id": room.id, "name": _room_name_from_scene(room)}
                    for room in room_params.rooms
                    if room.id
                ]
        except Exception:
            pass

    return []
