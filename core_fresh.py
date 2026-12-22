"""Extract the three PC v1/16 configuration dictionaries for the XP2 duel fixture.

The caller authenticates the complete archive. This parser accepts only observed
Variant layouts, and never searches for magic bytes inside strings or blobs.
"""
import struct
import zlib


def _key(name):
    return zlib.crc32(name.encode("ascii")) ^ 0xFFFFFFFF


def header(data: bytes, seats=2, seed=None, *, simultaneous=False) -> bytes:
    """Keep the original header (including preview data) but exclude the gameplay stream."""
    pos = 0
    limit = min(len(data), 16 << 20)
    remaining = 100000
    settings = {}
    slots = {}
    seeds = {}
    options = {}
    if seed is not None and (seats==2 or type(seed)!=int or not 0<=seed<2**31):
        raise ValueError("Invalid lab seed or fixture")
    map_group, game_group = 0x7DD11279, 0x871D5B63
    script = (map_group, _key("MAP_SCRIPT"))
    size = (map_group, _key("MAP_SIZE"))
    rules = (game_group, _key("RULESET"))
    editor = (game_group, _key("WORLD_BUILDER"))

    def take(n):
        nonlocal pos
        if n > limit - pos:
            raise ValueError("Truncated or oversized XP2 configuration")
        pos += n
        return memoryview(data)[pos-n:pos]

    def word():
        return int.from_bytes(take(4), "little")

    def read_group(depth, group=None, array=False, root=False):
        nonlocal remaining
        begin = pos
        fields = {}
        count = word()
        if depth > 16 or count > remaining:
            raise ValueError("Unsupported XP2 configuration depth or count")
        remaining -= count
        keys = set()
        for _ in range(count):
            key = None if array else word()
            if not array:
                if key in keys:
                    raise ValueError("Repeated configuration key")
                keys.add(key)
            kind, flags, stride = struct.unpack("<III", take(12))
            if (kind, flags, stride) in ((10, 0x05000000, 0), (11, 0x11000000, 0)):
                read_group(depth+1, key if root and kind == 10 else None, kind == 11)
                continue
            if kind in (1, 2, 3, 5) and flags == stride == 0:
                value = word()
            elif kind in (20, 21) and flags == 0x80000000 and not stride:
                value = take(8)
            elif kind == 5 and flags == 0x20000000 and stride == 1:
                value = word()
            elif (kind, stride) in ((5, 1), (5, 2), (6, 2), (24, 1)) and flags >> 24 == 0x21:
                count_chars = flags & 0xFFFFFF
                value = take(count_chars * stride)
                if kind in (5, 6):
                    # Type 5 is UTF-8 even when its backing buffer has stride 2.
                    unit = 2 if kind == 6 else 1
                    end = count_chars * unit
                    if not end or value[end-unit:end] != bytes(unit):
                        raise ValueError("Unterminated XP2 configuration string")
                    if (group, key) in (script, rules):
                        value = bytes(value[:end]).decode("utf-16le" if kind == 6 else "utf-8")[:-1]
            else:
                raise ValueError("Unsupported XP2 configuration Variant")
            if seed is not None and (group,key) in ((map_group,_key("RANDOM_SEED")),(game_group,_key("GAME_SYNC_RANDOM_SEED"))):
                if kind not in (2,3) or flags or stride or group in seeds:
                    raise ValueError("Unexpected seed encoding")
                seeds[group]=pos-4,value
            if root is False and depth==1 and not array:
                fields[key]=(value,pos-4)
            if (group, key) in (script, size, rules, editor):
                settings[group, key] = value

        if depth==1 and group==game_group:
            options.update(start=begin,end=pos,fields=fields)
        if depth==1 and group is not None and _key("PLAYER_ID") in fields:
            slots[fields[_key("PLAYER_ID")][0]]=(begin,pos,fields)

    if take(8) != b"CIV6\x01\0\0\0":
        raise ValueError("Expected PC v1 save header")
    read_group(0)
    if (word(), word()) != (16, 1):
        raise ValueError("Expected PC save format 16")
    read_group(0)
    if word() != 1:
        raise ValueError("Unsupported game settings version")
    read_group(0, root=True)
    if settings.get(rules) != "RULESET_EXPANSION_2" or settings.get(editor, 0):
        raise ValueError("Expected an XP2 game configuration outside World Builder")
    if settings.get(size) != _key("MAPSIZE_DUEL"):
        raise ValueError("The flat map fixture requires MAPSIZE_DUEL")
    name = settings.get(script)
    if not isinstance(name, str) or "\0" in name or not name.lower().endswith(".lua"):
        raise ValueError("The flat map fixture requires a scripted map")
    if seats==2 and not simultaneous:
        return data[:pos]
    # For fresh private labs only. The source save is never rewritten.
    if not 2<=seats<=8 or not set(range(seats))<=slots.keys():
        raise ValueError("Missing seat templates")
    if any(slots[i][2].get(_key("SLOT_STATUS"),(None,))[0]!=3 for i in (0,1)):
        raise ValueError("Use two human players with separate teams in a Duel game")
    if any(v[2].get(_key("SLOT_STATUS"),(None,))[0]==3 for k,v in slots.items() if k>1):
        raise ValueError("Unexpected human seats")
    patches=[]
    fields=options["fields"]
    mode=fields[_key("GAME_MODE")][0]
    if mode==_key("HOTSEAT"):
        # Only the lab copy runs simultaneous turns. Do not edit the source save.
        start,end=options["start"],options["end"]
        body=bytearray(data[start:end])
        if seed is not None and game_group in seeds:
            offset=seeds[game_group][0]
            if start<=offset<=end-4:
                struct.pack_into("<I",body,offset-start,seed)
        for key,kind,value in ((_key("GAME_MODE"),3,_key("LAN")),
                               (0x24084b20,2,_key("TURNPHASE_SIMULTANEOUS")),
                               (0x4290f192,1,1),(_key("TURN_PHASE_TYPE"),2,_key("TURNPHASE_SIMULTANEOUS"))):
            if key in fields:
                old,offset=fields[key]
                if struct.unpack_from("<5I",data,offset-16)!=(key,kind,0,0,old):
                    raise ValueError("Unsupported phase setting")
                struct.pack_into("<I",body,offset-start,value)
            else:
                body.extend(struct.pack("<5I",key,kind,0,0,value))
                struct.pack_into("<I",body,0,struct.unpack_from("<I",body)[0]+1)
        patches.append((start,end,body))
    elif mode!=_key("LAN"):
        raise ValueError("Use Hot Seat or LAN")
    for seat in range(seats):
        start,end,fields=slots[seat%2]
        template=bytearray(data[start:end])
        for k in ("PLAYER_ID","TEAM"):
            old,offset=fields[_key(k)]
            if old!=seat%2 or struct.unpack_from("<I",data,offset)[0]!=old:
                raise ValueError("Unexpected player layout")
            struct.pack_into("<I",template,offset-start,seat)
        # Change only fixed-size nicknames. Never copy a name from the source to logs.
        field=fields.get(_key("NICK_NAME"))
        if field and isinstance(field[0],memoryview):
            raw=field[0]
            if len(raw)>=2 and bytes(raw[-1:])==b"\\0":
                offset=field[1]+4-len(raw)-start
                if offset>=0 and template[offset:offset+len(raw)]==raw:
                    template[offset:offset+len(raw)]=str(seat).encode().ljust(len(raw)-1,b"_")+b"\\0"
        patches.append((*slots[seat][:2],template))
    out=bytearray(data[:pos])
    if seed is not None:
        if set(seeds)!={map_group,game_group}:
            raise ValueError("Missing pinned seed fields")
        for k,(offset,_) in seeds.items():
            struct.pack_into("<I",out,offset,(seed+int(k==map_group))&0x7fffffff)
    for start,end,template in sorted(patches,reverse=True):
        out[start:end]=template
    return bytes(out)
