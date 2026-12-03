import json

import pytest

from custom_components.eufy_clean.api.map_stream import (
    MapData,
    MapFrame,
    MapStreamHandler,
    picture_hit,
    room_no_mop_coverage,
    try_extract_path_points,
)
from custom_components.eufy_clean.api.proto_utils import encode_varint
from custom_components.eufy_clean.proto.cloud import stream_pb2

WIDTH = 199
HEIGHT = 254
ORIGIN = (-330, -125)
MAP_CHANNEL = 2
PATH_CHANNEL = 11
POSE_CHANNEL = 7
PATH_FRAMES = ["08088089804410E00E", "0908808980C40110E00E"]
POSE_FRAMES = ["0A0A0808A2031023188E04", "0A0A0808FC02102918E504"]
C10_PATH_RECORDS = [
    "0608800910F00E",
    "08088091805C10E00E",
    "0908809380D40110E00E",
    "090880A580B40210E00E",
    "090880A780840310E00E",
    "0908809580AC0310E00E",
    "0908808880B40310E00E",
    "090880A880AC0310E00E",
    "090880C680AC0310E00E",
    "090880E6809C0310E00E",
    "0908808481A40310E00E",
    "0908808681CC0210E00E",
]
C10_PATH_POINTS = [
    (-4, 0, True, False),
    (-8, -11, False, False),
    (-9, -26, False, False),
    (-18, -38, False, False),
    (-19, -48, False, False),
    (-10, -53, False, False),
    (4, -54, False, False),
    (20, -53, False, False),
    (35, -53, False, False),
    (51, -51, False, False),
    (66, -52, False, False),
    (67, -41, False, False),
]
PATH_CHUNK = "".join(C10_PATH_RECORDS)


def _lz4_literals(raw: bytes) -> bytes:
    length = len(raw)
    token = bytes([min(length, 15) << 4])
    if length < 15:
        return token + raw
    extra = length - 15
    return token + b"\xff" * (extra // 255) + bytes([extra % 255]) + raw


def _pixels() -> bytes:
    state = 0
    out = bytearray()
    for _ in range(WIDTH * HEIGHT):
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        out.append((state >> 16) % 4 if (state >> 8) % 7 == 0 else 2)
    return bytes(out)


def _frame(message) -> str:
    body = message.SerializeToString()
    return (encode_varint(len(body)) + body).hex().upper()


def _map_frame() -> str:
    raw = _pixels()
    message = stream_pb2.Map()
    message.pixels = _lz4_literals(raw)
    message.pixel_size = len(raw)
    message.info.map_id = 1
    message.info.width = WIDTH
    message.info.height = HEIGHT
    message.info.resolution = 5
    message.info.origin.x, message.info.origin.y = ORIGIN
    return _frame(message)


def _biz(channel: int, hex_data: str, **stream_fields: int) -> bytes:
    return json.dumps(
        {
            "payload": {
                "data": {"channel_id": channel, "data": hex_data, **stream_fields}
            }
        }
    ).encode()


def _chunk(channel: int, offset: int, hex_data: str) -> bytes:
    return _biz(channel, hex_data, offset=offset, len=len(hex_data) // 2)


def _metadata_frame() -> str:
    message = stream_pb2.Metadata()
    message.chan_ids.path = PATH_CHANNEL
    message.chan_ids.dynamic_data = POSE_CHANNEL
    message.chan_ids.map_data = MAP_CHANNEL
    return _frame(message)


@pytest.mark.parametrize("index", [0, 1, 10])
def test_path_point_is_big_endian_sign_magnitude_centimetres(index):
    record = C10_PATH_RECORDS[index]

    assert try_extract_path_points(record) == [C10_PATH_POINTS[index]]


def test_frame_of_many_path_records_yields_every_point_in_order():
    assert try_extract_path_points(PATH_CHUNK) == C10_PATH_POINTS


def test_path_chunk_at_offset_zero_starts_a_new_path():
    handler = MapStreamHandler()
    handler.handle_biz_payload(_biz(MAP_CHANNEL, _map_frame()))
    handler.handle_biz_payload(_chunk(PATH_CHANNEL, 0, PATH_CHUNK))

    handler.handle_biz_payload(_chunk(PATH_CHANNEL, 0, C10_PATH_RECORDS[0]))

    assert handler._cleaning_path == C10_PATH_POINTS[:1]


def test_map_frame_is_decoded_when_path_parser_also_matches_it():
    frame = _map_frame()
    handler = MapStreamHandler()

    handler.handle_biz_payload(_biz(MAP_CHANNEL, frame))

    assert handler.map_data is not None
    assert handler.map_channel_id == MAP_CHANNEL


def test_pose_after_stored_path_points_places_the_robot():
    handler = MapStreamHandler()
    for frame in PATH_FRAMES:
        handler.handle_biz_payload(_biz(PATH_CHANNEL, frame))
    handler.handle_biz_payload(_biz(MAP_CHANNEL, _metadata_frame()))
    handler.handle_biz_payload(_biz(MAP_CHANNEL, _map_frame()))
    assert handler.map_data is not None

    for frame in POSE_FRAMES:
        handler.handle_biz_payload(_biz(POSE_CHANNEL, frame))

    assert handler.robot_pixel is not None


# --- Room no-mop coverage -------------------------------------------------

_ROOM_W = 10
_ROOM_H = 10
_ROOM_RES = 5


def _room_map_data(ban_mop_zones=None):
    """10x10 map: room 1 on x 0..4, room 2 on x 5..9, 5 cm pixels."""
    pixels = bytes(
        ((1 if x < 5 else 2) << 2) for _y in range(_ROOM_H) for x in range(_ROOM_W)
    )
    return MapData(
        raw_pixels=b"\x00" * (_ROOM_W * _ROOM_H),
        width=_ROOM_W,
        height=_ROOM_H,
        origin_x=0,
        origin_y=0,
        resolution=_ROOM_RES,
        room_pixels=pixels,
        room_outline_width=_ROOM_W,
        room_outline_height=_ROOM_H,
        room_outline_origin_x=0,
        room_outline_origin_y=0,
        room_names={1: "Kitchen", 2: "Lounge"},
        ban_mop_zones=ban_mop_zones or [],
    )


def _room_frame():
    return MapFrame(
        scale=1.0,
        rotation=0,
        pre_w=_ROOM_W,
        pre_h=_ROOM_H,
        crop_left=0,
        crop_top=0,
        image_w=_ROOM_W,
        image_h=_ROOM_H,
        origin_x=0,
        origin_y=0,
        resolution=_ROOM_RES,
        src_w=_ROOM_W,
        src_h=_ROOM_H,
    )


def test_room_fully_covered_by_ban_mop_zone():
    # Quad covers world x 0..24 cm (pixels 0..4) and y 0..50 cm: all of room 1.
    data = _room_map_data([[(0, 0), (24, 0), (24, 50), (0, 50)]])
    assert room_no_mop_coverage(data, 1) == pytest.approx(1.0)
    assert room_no_mop_coverage(data, 2) == pytest.approx(0.0)


def test_room_partly_covered_by_ban_mop_zone():
    # Quad covers world x 0..15 cm (pixels 0..2): 30 of room 1's 50 pixels.
    data = _room_map_data([[(0, 0), (15, 0), (15, 50), (0, 50)]])
    assert room_no_mop_coverage(data, 1) == pytest.approx(0.6)


def test_room_no_mop_coverage_without_zones_or_room():
    assert room_no_mop_coverage(_room_map_data(), 1) == pytest.approx(0.0)
    data = _room_map_data([[(0, 0), (24, 0), (24, 50), (0, 50)]])
    assert room_no_mop_coverage(data, 3) == pytest.approx(0.0)
    assert room_no_mop_coverage(data, 0) == pytest.approx(0.0)


def test_picture_hit_flags_fully_no_mop_room():
    data = _room_map_data([[(0, 0), (24, 0), (24, 50), (0, 50)]])
    hit = picture_hit(data, _room_frame(), 0.25, 0.45)
    assert hit["room_id"] == 1
    assert hit["room_name"] == "Kitchen"
    assert hit["room_no_mop"] is True

    hit = picture_hit(data, _room_frame(), 0.75, 0.45)
    assert hit["room_id"] == 2
    assert hit["room_no_mop"] is False


def test_picture_hit_without_ban_mop_zones_never_flags_no_mop():
    hit = picture_hit(_room_map_data(), _room_frame(), 0.25, 0.45)
    assert hit["room_id"] == 1
    assert hit["room_no_mop"] is False
