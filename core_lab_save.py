"""Bounded read-only preflight for archived PC XP2 saves, independent of the client.

Only the observed version-1 container, sync-flushed game stream, and complete
contiguous Score histories from the declared start turn are supported. No game or Lua code runs here.
"""
import hashlib
import re
import struct
import zlib


PRIVATE_CHECKPOINT = b"LLQA-XP2-LAN-ACTIVE-1\0"
MAX_FILE = 64 << 20
MAX_STREAM = 128 << 20
CHUNK = 65536
TURN = bytes.fromhex("9d2ce6bd 02000000 00000000 00000000")
RULES = bytes.fromhex("de2559c4 05000000 14000021 01000000") + b"RULESET_EXPANSION_2\0"
CORE = bytes.fromhex("05000000 03000000 49fe334e 03000000") + bytes(12)
CORE += bytes.fromhex("d840e5f4 05000000 25000021 01000000")
SCORE = struct.pack("<I", 5) + b"Score"


# XP2 PC header dictionary entry for a serialized leader name. Match only the
# typed field and its declared byte count, not a display name or random pool.
# These are configuration references, not a roster of living players.
LEADER = re.compile(rb"\x5f\x5e\xcd\xe8\x05\0\0\0(.)\0\0\x21\x01\0\0\0(LEADER_[A-Za-z0-9_]{1,119})\0", re.S)


def leader_keys(data, end):
    keys = {m[2].decode("ascii") for m in LEADER.finditer(data, 0, end) if m[1][0] == len(m[2]) + 1}
    if len(keys) > 256:
        raise ValueError("Unexpected leader references")
    return sorted(keys)


def governor_modifiers(payload):
    """Known, length-prefixed governor effects. No heuristic search in free text."""
    names = set()
    for match in re.finditer(rb"MODIFIER_GOVERNOR_PROMOTION_[A-Z0-9_]{1,128}", payload):
        if match.start() >= 4 and uint(payload, match.start() - 4) == len(match[0]):
            names.add(match[0].decode("ascii"))
            if len(names) > 512:
                raise ValueError("Unexpected governor effect count")
    return sorted(names)


def uint(data, offset):
    if offset < 0 or offset + 4 > len(data):
        raise ValueError("Truncated save field")
    return struct.unpack_from("<I", data, offset)[0]


def inflate(data, pos):
    # Each 64 KiB frame carries a little-endian length, including the
    # short final frame. The stream ends in Z_SYNC_FLUSH, without Adler32.
    stream = zlib.decompressobj()
    payload = bytearray()
    frames = 0
    while True:
        n = uint(data, pos)
        pos += 4
        if not 0 < n <= CHUNK or pos + n > len(data):
            raise ValueError("Invalid save frame length")
        try:
            part = stream.decompress(data[pos:pos+n], MAX_STREAM - len(payload) + 1)
        except zlib.error as exc:
            raise ValueError("Invalid save compression") from exc
        payload.extend(part)
        if len(payload) > MAX_STREAM or stream.unconsumed_tail or stream.eof:
            raise ValueError("Unsupported or oversized save stream")
        pos += n
        frames += 1
        if n < CHUNK:
            if data[pos-4:pos] != b"\0\0\xff\xff":
                raise ValueError("Missing game stream sync flush")
            return payload, pos, frames


def scores(payload, turn, first_turn=1):
    # Keep the archive's series numbers. Their mapping to game slots is
    # unverified, and the installed leader pool does not identify players.
    result = []
    for marker in re.finditer(re.escape(SCORE), payload):
        start = marker.end()
        number = uint(payload, start)
        count = uint(payload, start+8)
        end = start + 12 + 8*count
        if (len(result) >= 64 or number != len(result)+1 or uint(payload, start+4)
                or not count or count != turn-first_turn+1 or end > len(payload)):
            raise ValueError("Unsupported score history")
        for index, (t, value) in enumerate(struct.iter_unpack("<Ii", payload[start+12:end]), first_turn):
            if t != index:
                raise ValueError("Gap in score history")
        result.append({"series": number, "score": value})
    if not result:
        raise ValueError("Missing score history")
    return result


# Both observed PC Duel dialects omit preview pixels but retain a complete
# four-entry CustomData block. Match the actual boundary and typed fields,
# not just a zero width or a counter found at the end of an arbitrary file.
NO_PREVIEW = struct.pack("<III", 2, 0, 0)


def _lan_tail(counter):
    def field(key, kind, value):
        return struct.pack("<9I", key, 11, 0x11000000, 0, 1, kind, 0, 0, value)

    return (NO_PREVIEW + struct.pack("<5IH3I", 0xa5a5, 0, 6, 0, 0, 0, 1, 1, 1)
            + b"\x0a\0\0\0CustomData\x04\0\0\0"
            + field(0x40e32c3c, 2, 1)
            + struct.pack("<8I", 0x4a0bdd1c, 11, 0x11000000, 0, 1, 5, 0x21000022, 1)
            + b"Firaxis in game tutorial prompts.\0"
            + field(0xbbbe0c27, 1, 1)
            + field(0xdfdfeab8, 2, counter))


def _duel_config(data, turn_pos, metadata, start):
    if __package__:
        from .core_fresh import header, _key
    else:
        from core_fresh import header, _key

    # The host's pinned binary and the serialized save build are separate.
    # Choose the dialect before checking the trailer. The LAN and single-player
    # counters coincide at turn one, so a matching tail alone is ambiguous.
    standard = bytes.fromhex("99b0d905 05000000 13000021 01000000") + b"GAMESPEED_STANDARD\0"
    online = bytes.fromhex("99b0d905 05000000 11000021 01000000") + b"GAMESPEED_ONLINE\0"
    single = data.startswith(standard, 12)
    speed, mode = (standard, "SINGLEPLAYER") if single else (online, "LAN")
    duel = bytes.fromhex("405c830b 05000000 0d000021 01000000") + b"MAPSIZE_DUEL\0"
    version = bytes.fromhex("da45053a 05000000 13000021 01000000") + b"1.0.12.54 (951533)\0"
    end = len(header(data))
    if (not turn_pos < end < metadata < start or not data.startswith(speed + duel, 12)
            or data.count(version, 0, turn_pos) != 1):
        raise ValueError("Unexpected XP2 Duel configuration")

    # Each typed setting occurs once in the main dictionaries and again
    # in the auxiliary settings before the final localization metadata.
    for field in (struct.pack("<5I", _key("GAME_MODE"), 3, 0, 0, _key(mode)),
                  struct.pack("<5I", _key("MAP_SIZE"), 2, 0, 0, _key("MAPSIZE_DUEL")),
                  struct.pack("<I", _key("RULESET")) + RULES[4:]):
        if data.count(field, 0, end) != 1 or data.count(field, end, metadata) != 1:
            raise ValueError(f"Expected matching {mode}, Duel and XP2 configuration copies")
    # The second typed speed setting occurs *after* the localization title.
    speed_key = struct.pack("<4I", 0xfefd19a4, 3, 0, 0)
    speed_field = speed_key + struct.pack("<I", _key("GAMESPEED_STANDARD" if single else "GAMESPEED_ONLINE"))
    if (data.count(struct.pack("<4I", _key("GAME_MODE"), 3, 0, 0), 0, start) != 2
            or data.count(speed_key, 0, start) != 2
            or data.count(speed_field, 0, end) != 1 or data.count(speed_field, end, start) != 1):
        raise ValueError("Missing or conflicting Duel mode or speed")
    boundary = ("c14484d0 03000000 00000000 00000000 90083365" if single else
                "dcf15bf8 02000000 00000000 00000000 af2446f5")
    if data[start-20:start] != bytes.fromhex(boundary):
        raise ValueError(f"Unexpected {mode} stream boundary")
    return single


def _duel_grid(payload, turn, counter, single):
    # Verify the raw counter and the actual current turn independently.
    counters = (turn, turn, turn, 0xffffffff, 0xffffffff) if single else (counter,) * 5
    if (not payload.startswith(struct.pack("<5I", *counters), 129)
            or uint(payload, 1864) != turn):
        raise ValueError("Duel stream counters disagree with header or trailer")

    # Archived DebugGameplay Maps row for MAPSIZE_DUEL is 44 x 26. Require
    # the matching size hash and the first five 16-bit grids plus their stride.
    width, height = uint(payload, 1888), uint(payload, 1892)
    if (width, height) != (44, 26) or uint(payload, 1906) != 0x172f8b6a:
        raise ValueError("Unexpected Duel dimensions")
    tiles = width * height
    grid = struct.pack("<III", tiles, width, tiles)
    offset = 3995
    if (payload.find(grid, len(CORE)+37, offset+len(grid)) != offset
            or any(not payload.startswith(struct.pack("<I", i) + grid, offset-4+i*(2*tiles+20))
                   for i in range(5))):
        raise ValueError("Grid and Duel dimensions disagree")
    return width, height, offset



# Stock Maps rows in the PC XP2 Gameplay snapshot. Only certify a save whose
# typed size and actual dimensions agree, not arbitrary modded dimensions.
MAPS = {"MAPSIZE_DUEL": (44, 26), "MAPSIZE_TINY": (60, 38), "MAPSIZE_SMALL": (74, 46),
        "MAPSIZE_STANDARD": (84, 54), "MAPSIZE_LARGE": (96, 60), "MAPSIZE_HUGE": (106, 66)}
UNIT_RESTRICTIONS = struct.pack("<I", 19) + b"UnitHexRestrictions" + bytes(4)
GAME_START = bytes.fromhex("e7a40a2a 02000000 00000000 00000000")


def _single_preview(data, start, trailer, payload, turn, width, height, offset):
    """Validate observed PC preview saves, including the optional second CustomData record."""
    if __package__:
        from .core_fresh import _key
    else:
        from core_fresh import _key
    def text(key, name):
        return struct.pack("<4I", key, 5, 0x21000001+len(name), 1) + name.encode("ascii") + b"\0"

    size = next((s for s, dims in MAPS.items() if (width, height) == dims), None)
    speeds = ("GAMESPEED_ONLINE", "GAMESPEED_STANDARD", "GAMESPEED_QUICK", "GAMESPEED_EPIC", "GAMESPEED_MARATHON")
    speed = next((s for s in speeds if data.startswith(text(0x05d9b099, s), 12)), None)
    if (not size or not speed or data.count(text(0x0b835c40, size), 0, start) != 1
            or data.count(text(0x3a0545da, "1.0.12.54 (951533)"), 0, start) != 1
            or data.count(struct.pack("<I", _key("RULESET")) + RULES[4:], 0, start) != 2
            or data.count(GAME_START, 0, start) != 1):
        raise ValueError("Unsupported single-player XP2 preview header")
    for key, types, wanted in ((_key("GAME_MODE"), (3,), "SINGLEPLAYER"),
                               (_key("MAP_SIZE"), (2,), size), (0xfefd19a4, (2, 3), speed)):
        tags = [struct.pack("<4I", key, kind, 0, 0) for kind in types]
        if (sum(data.count(tag, 0, start) for tag in tags) != 2 or
                not any(data.count(tag + struct.pack("<I", _key(wanted)), 0, start) == 2 for tag in tags)):
            raise ValueError("Conflicting single-player XP2 settings")
    first = uint(data, data.index(GAME_START, 0, start)+16)
    tiles = width*height
    if (not 1 <= first <= turn or uint(payload, 1864) != turn or uint(payload, 1906) != _key(size)
            or (uint(payload, 1888), uint(payload, 1892)) != (width, height)
            or any(not payload.startswith(struct.pack("<4I", i, tiles, width, tiles), offset-4+i*(2*tiles+20))
                   for i in range(5))):
        raise ValueError("Preview and XP2 world counters or grids disagree")

    # After the RGBA image, two bounded arrays of 10- and 5-byte items
    # precede the exact typed CustomData. The second item, when present,
    # is the *empty* UnitHexRestrictions record, not another turn count.
    pos = trailer+12+4*(width+1)*(height+1)
    if uint(data, pos) != 0xa5a5 or uint(data, pos+4) > 64:
        raise ValueError("Unexpected XP2 preview sections")
    pos += 8 + 10*uint(data, pos+4)
    if uint(data, pos) != 6 or uint(data, pos+10) > 256:
        raise ValueError("Unexpected XP2 preview array")
    pos += 14 + 5*uint(data, pos+10)
    extra = data.endswith(UNIT_RESTRICTIONS)
    expected = struct.pack("<3I", 1, 1, 2 if extra else 1) + _lan_tail(turn)[46:]
    if data[pos:] != expected + (UNIT_RESTRICTIONS if extra else b""):
        raise ValueError("Unexpected single-player XP2 trailer or turn")
    return dict(dialect="xp2-single-preview", preview=True, map_size=size, speed=speed,
                first_turn=first, unit_restrictions=extra, save_build="1.0.12.54 (951533)")


def read_save(path, guid, forbidden, expected_turn=None, expected_digest=None, *, single_preview=False):
    """Return a privacy-limited receipt and stream to share with private workers."""
    src = path.resolve(strict=True)
    if (path.is_symlink() or src.suffix.lower() != ".civ6save" or not src.is_file()
            or any(src.is_relative_to(root.resolve()) for root in forbidden)):
        raise ValueError("Use an archived .Civ6Save outside live game locations")
    size = src.stat().st_size
    if size > MAX_FILE:
        raise ValueError("Oversized save file")
    with src.open("rb") as handle:
        data = handle.read(size + 1)
    if len(data) != size or not data.startswith(b"CIV6\x01\0\0\0"):
        raise ValueError("Unsupported or oversized save file")
    digest = hashlib.sha256(data).hexdigest()
    if expected_digest is not None and digest != expected_digest.lower():
        raise ValueError("Save SHA-256 mismatch")
    header = data.find(TURN)
    if (header < 0 or data.count(TURN) != 1 or not data.startswith(RULES, header+20)):
        raise ValueError("Expected a single XP2 turn/rules header")
    turn = uint(data, header+16)
    if not 1 <= turn <= 100000:
        raise ValueError("Missing or inconsistent save turn")
    if expected_turn is not None and expected_turn != turn:
        raise ValueError(f"Expected turn {expected_turn}, read {turn}")

    # Other compressed streams precede the main one. Limit this dialect to
    # one full first frame after the final localization metadata.
    metadata = data.rfind(b"MOD_TITLE")
    first = struct.pack("<I", CHUNK) + b"\x78\x9c"
    if metadata <= header or data.count(first, metadata) != 1:
        raise ValueError("Missing or ambiguous game stream")
    start = data.index(first, metadata)
    payload, trailer, frames = inflate(data, start)
    if not payload.startswith(CORE + guid.upper().encode("ascii") + b"\0"):
        raise ValueError("XP2 save context GUID mismatch")
    if not payload.endswith(b"\x14\0\0\0CONTEXT_ACHIEVEMENTS"):
        raise ValueError("Unexpected end of game stream")
    # A damaged preview width in a T1 record must not fall back to the
    # legacy parser just because its final CustomData word also equals 1.
    no_preview = (data.startswith(NO_PREVIEW, trailer)
                  or data.startswith(b"\x0a\0\0\0CustomData\x04\0\0\0", trailer+46))
    checkpoint = no_preview and data.endswith(PRIVATE_CHECKPOINT)
    preview = {}
    if no_preview:
        if single_preview:
            raise ValueError("Expected a single-player XP2 preview")
        if expected_digest is None or expected_turn is None:
            raise ValueError("No-preview save requires explicit expected_digest and expected_turn")
        single = _duel_config(data, header, metadata, start)
        # LAN T1/1, T6/5 and T11/10. Single-player T1/1 and T7/7.
        # The turn comes from the header, never from this CustomData word.
        # D snapshots at a verified human-active turn boundary have *current*
        # lane counters. Require a separate, explicitly marked private dialect.
        if checkpoint and (single or turn < 2 or src.name != "D-private.Civ6Save"):
            raise ValueError("Unexpected private XP2 checkpoint")
        counter = turn if single or checkpoint else max(1, turn-1)
        expected_tail = _lan_tail(counter) + (PRIVATE_CHECKPOINT if checkpoint else b"")
        if data[trailer:] != expected_tail:
            raise ValueError("Unexpected Duel no-preview trailer")
        width, height, offset = _duel_grid(payload, turn, counter, single)
    else:
        extended = (single_preview or data.endswith(UNIT_RESTRICTIONS)
                    or (data.count(GAME_START, 0, start) == 1 and uint(data, data.index(GAME_START)+16) > 1))
        if not extended and uint(data, len(data)-4) != turn:
            raise ValueError("Missing or inconsistent save turn")
        width, height = uint(data, trailer+4)-1, uint(data, trailer+8)-1
        if (uint(data, trailer) != 2 or not 1 <= width <= 1024 or not 1 <= height <= 1024
                or len(data)-trailer < 12 + 4*(width+1)*(height+1) + 4):
            raise ValueError("Unsupported save map trailer")
        tiles = width*height
        grid = struct.pack("<III", tiles, width, tiles)
        offset = payload.find(grid, len(CORE)+37, 1 << 20)
        if offset < 0:
            raise ValueError("Save grid and trailer disagree")
        if extended:
            if expected_turn is None or expected_digest is None:
                raise ValueError("Extended XP2 preview requires explicit expected_digest and expected_turn")
            preview = _single_preview(data, start, trailer, payload, turn, width, height, offset)
    receipt = dict(sha256=digest, stream_sha256=hashlib.sha256(payload).hexdigest(),
                   stream_bytes=len(payload), frames=frames, grid_offset=offset,
                   turn=turn, width=width, height=height, scores=scores(payload, turn, preview.get("first_turn", 1)),
                   leader_keys=leader_keys(data, start), governor_modifiers=governor_modifiers(payload))
    if no_preview:
        if len(receipt["scores"]) != 2:
            raise ValueError("Expected two Duel score histories")
        dialect = "xp2-single-duel" if single else "xp2-lan-duel"
        if checkpoint:
            dialect = "xp2-d-active-duel"
        receipt.update(dialect=dialect, preview=False, trailer_word=counter)
    receipt.update(preview)
    return receipt, payload
