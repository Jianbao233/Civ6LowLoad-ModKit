"""Export the local T1 land layers, then stage a numeric-only XP2 map."""
import hashlib
import json
from pathlib import Path
import struct

if __package__:
    from . import compat_data, d_diff
else:
    import compat_data, d_diff


WIDTH, HEIGHT = 44, 26
N = WIDTH * HEIGHT
LEGACY = dict(format="xp2-duel-layers-v2",width=WIDTH,height=HEIGHT,turn=1)
HEADER = dict(LEGACY, format="xp2-duel-layers-v3")


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def tiles(state):
    d_diff.validate(state)
    check(int(state["detail.plots"]) == N, "Expected duel grid")
    return [[r[f] for f in ("terrain", "feature", "resource", "resource_count")]
            for i in range(0, N, 32) for r in d_diff.decode(state[f"plot.{i}"])]


def check_world(state,meta):
    check(state["turn"]=="1","Expected T1 readback")
    rows = tiles(state)
    check(hashlib.sha256(encode(rows, meta["multi"])).hexdigest()==meta["sha256"], "Imported map differs from Gameplay")
    if meta.get("format") == HEADER["format"]:
        check(_usage(rows) == meta.get("usage"), "Imported map type usage differs from Gameplay")


def _usage(rows):
    return {name: sorted({row[index] for row in rows if row[index] >= 0})
            for index, name in enumerate(("Terrains", "Features", "Resources"))}


def _multi(usage, layout):
    for name, count in layout["counts"].items():
        check(all(type(i) is int and 0 <= i < count for i in usage[name]), f"Unknown map ID in {name}")
    return [layout["lengths"].get(i, 0) if i in usage["Features"] else 0 for i in range(40)]


def check_database(meta, gameplay_path):
    """Check the exporting snapshot and each staged Gameplay database before launch."""
    layout = compat_data.map_layout(gameplay_path)
    check(meta.get("map_types") == layout["map_types"], "Map type order or feature size changed")
    check(meta["multi"] == _multi(meta["usage"], layout), "Feature sizes differ from Gameplay")
    return layout["map_types"]


def _binding(data):
    return hashlib.sha256("".join(data[k] for k in ("sha256", "save_sha256", "map_types")).encode()).hexdigest()


def export(folder):
    import io, tempfile
    import core_play, core_commands, d_session, save_archive, profiles
    info=save_archive.verify(folder)
    opts=core_play.parse([*d_session.archive(folder),"--interactive","--turns","1"])
    code="""local a={}
    assert(Map.GetPlotCount()==1144)
    for i=0,1143 do
      local p=Map.GetPlotByIndex(i)
      a[#a+1]=table.concat({p:GetTerrainType(),p:GetFeatureType(),p:GetResourceType(),p:GetResourceCount()},",")
    end
    return table.concat(a,";")"""
    steps=[dict(op="lua",code=code),dict(op="end")]
    broker=core_commands.Broker(opts,60,io.BytesIO(b"".join(json.dumps(x).encode()+b"\n" for x in steps)),io.StringIO(),replay=True)
    broker.cpu_limit=2
    with tempfile.TemporaryDirectory(dir=core_play.scratch(1)) as tmp:
        out=Path(tmp)/"out"
        out.mkdir()
        result=core_play.trial(opts,out,Path(tmp),broker=broker)
        broker.verify_result(result)
        check(result["copies_verified"] and result["save_restored"] and result["exit_code"]==0
              and not result["memory"]["graphics_or_client_modules"],"Invalid map worker")
        _,response=[r for r in core_play.read_events(out/"worker.log") if r["phase"]=="command"]
        rows=[list(map(int,item.split(","))) for item in response["value"].split(";")]
    check(info==save_archive.verify(folder),"Archive changed")
    layout = compat_data.map_layout(folder / "DebugGameplay.sqlite")
    multi = _multi(_usage(rows), layout)
    raw = encode(rows, multi)
    target = folder / "map.json"
    data = dict(HEADER, save_sha256=info["files"][0]["sha256"], tiles=rows, multi=multi,
                sha256=hashlib.sha256(raw).hexdigest(), map_types=layout["map_types"])
    data["binding"] = _binding(data)
    check(info == save_archive.verify(folder), "Archive changed during map export")
    profiles.record(target,data)
    return dict(status="EXPORTED",path=str(target),plots=N,features=sum(t[1]>=0 for t in rows),
                resources=sum(t[2]>=0 for t in rows))


def distance(i, j):
    # Odd-r offset coordinates, wrap only the east/west edge.
    y, x = divmod(i, WIDTH)
    v, u = divmod(j, WIDTH)
    dq = x - y//2 - u + v//2
    dr = y - v
    return min(max(abs(q), abs(dr), abs(q + dr)) for q in (dq-WIDTH, dq, dq+WIDTH))


def starts(rows):
    # Always reserve eight major starts, then eight minors. Occupied improvements,
    # owner, units and cities from the source save are intentionally not imported.
    valid = [i for i, (t, f, r, _) in enumerate(rows)
             if t in (0, 1, 3, 4, 6, 7, 9, 10) and f == r == -1 and 3 <= i//WIDTH <= 22]
    chosen = []
    for _ in range(16):
        def score(i):
            t = rows[i][0]
            separation = min((distance(i, other) for other in chosen), default=10)
            return separation, t < 6, -abs(i//WIDTH-13), -i
        check(valid, "Insufficient safe starts")
        pick = max(valid, key=score)
        check(score(pick)[0] >= 4, "Starting plots too close")
        chosen.append(pick)
        valid.remove(pick)
    return chosen


def encode(rows,multi):
    check(isinstance(rows,list) and len(rows)==N and
          all(isinstance(r,list) and len(r)==4 and all(type(v) is int for v in r) for r in rows),
          "Invalid numeric grid")
    check(all(0<=t<=16 and -1<=f<=39 and -1<=r<=52 and n==int(r!=-1) for t,f,r,n in rows),
          "Unsupported XP2 map IDs or resource amounts")
    raw=bytes(v for t,f,r,n in rows for v in (t,f+1,r+1,n))
    check(isinstance(multi,list) and len(multi)==40 and all(type(n) is int and
          (n==0 or 2<=n<=4 and sum(t[1]==i for t in rows)==n) for i,n in enumerate(multi)),
          "Unsupported multi-tile features")
    return raw+struct.pack("<16H",*starts(rows))+bytes(multi)


def source(path,seats):
    check(type(seats) is int and 2<=seats<=8,"Expected 2..8 seats")
    check(path.stat().st_size<=65536,"Map file too large")
    data=json.loads(path.read_bytes())
    check(isinstance(data, dict) and all(data.get(k)==v for k,v in HEADER.items()),
          "Unsupported map; export again using community.py map")
    check(all(compat_data.valid_digest(data.get(k)) for k in ("sha256", "save_sha256", "map_types"))
          and data.get("binding") == _binding(data), "Invalid map type binding")
    raw=encode(data["tiles"],data["multi"])
    check(hashlib.sha256(raw).hexdigest()==data["sha256"],"Map changed")
    return data,raw


def payload(path,seats):
    return source(Path(path),seats)[1]


def load(path,seats):
    data,raw=source(Path(path),seats)
    ident=2166136261
    for value in raw:
        ident=((ident^value)*16777619)&0xffffffff
    return dict(HEADER, map_types=data["map_types"], binding=data["binding"], usage=_usage(data["tiles"]),
                sha256=data["sha256"],save_sha256=data["save_sha256"],terrain_id=ident,players=seats,multi=data["multi"],
                features=sum(t[1]>=0 for t in data["tiles"]),resources=sum(t[2]>=0 for t in data["tiles"]))


def verify(meta,ext,generated):
    check(ext["hashes"]["real-map.bin"]==meta["sha256"] and ext["fresh"] and ext.get("seed") is None,
          "Map payload mismatch")
    # Legacy receipts can still be inspected. source() never accepts them for a new import.
    if meta.get("format") == LEGACY["format"]:
        check(all(meta.get(k)==v for k,v in LEGACY.items()) and "map_types" not in meta, "Map source mismatch")
    else:
        check(all(meta.get(k)==v for k,v in HEADER.items()), "Map source mismatch")
        check(compat_data.valid_digest(meta.get("map_types")) and meta.get("binding") == _binding(meta),
              "Invalid map type binding")
    expected=dict(map="real-duel",plots=N,terrain_id=meta["terrain_id"],features=meta["features"],
                  resources=meta["resources"],checked=N,stream_bytes=0)
    check(all(generated.get(k)==v for k,v in expected.items()) and
          meta["players"]<=generated["verified_starts"]<=meta["players"]+8,"Map readback failed")
    return dict(expected,verified_starts=generated["verified_starts"])
