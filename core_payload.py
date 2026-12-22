"""Stage explicit, trusted inputs for one native XP2 experiment."""
import hashlib
from pathlib import Path
import re

if __package__:
    from . import core_info, core_lab
else:
    import core_info
    import core_lab

HERE = Path(__file__).resolve().parent
CONGRESS = core_lab.XP2.parents[2] / "Scripts/WorldCongress.lua"
CONGRESS_SHA = "26a2eeac85f64a13aed985f9d11ae3ac26c51b6abe50f0e5a89ded63e439c032"


def add_arguments(parser):
    parser.add_argument("--bare-core", action="store_true",
                        help="diagnostics only: no Lua, unsafe for World Congress and mod acceptance")
    parser.add_argument("--info", action="append", default=[], help="include this literal GameInfo table for interactive Lua")
    parser.add_argument("--gameplay", action="append", default=[], type=Path, help="ordered trusted Gameplay Lua")
    parser.add_argument("--probe", action="append", default=[], type=Path, help="trusted assertion Lua, must return true")
    parser.add_argument("--plugin", type=Path, help="trusted Civ6Core V1 offline DLL only")
    parser.add_argument("--expect-plugin-sha256")
    parser.add_argument("--interactive", action="store_true", help="use core_commands.py to supply a broker")
    parser.add_argument("--take-seats", action="store_true", help="let native AI take all human seats offline")
    parser.add_argument("--fresh", action="store_true", help="new flat duel map from supported configuration header")



def prepare(args, base, save):
    active = not args.bare_core
    if not active and (args.gameplay or args.probe or args.interactive or args.plugin or args.info):
        raise ValueError("Bare core cannot load scripts or extensions")
    plugin = args.expect_plugin_sha256
    if (args.plugin is None) != (plugin is None):
        raise ValueError("Expected a trusted plugin and its independent SHA-256 together")
    if not active and not (args.take_seats or args.fresh):
        return {}
    hashes, texts = {}, []

    def put(name, data):
        dest = base / name
        if dest.exists():
            raise ValueError("Duplicate staged input")
        dest.write_bytes(data)
        hashes[name] = hashlib.sha256(data).hexdigest()

    if args.plugin is not None:
        src = args.plugin
        plugin = plugin.lower()
        if (src.is_symlink() or src.suffix.lower() != ".dll" or not src.is_file()
                or not re.fullmatch("[0-9a-f]{64}", plugin) or src.stat().st_size > 32 << 20
                or core_lab.file_sha(src) != plugin):
            raise ValueError("Unverified offline extension")
        put("runtime/core_extension.dll", src.read_bytes())
        if hashes["runtime/core_extension.dll"] != plugin:
            raise ValueError("Offline extension changed")
    if args.fresh or getattr(args,"lab_seats",None):
        if __package__:
            from . import core_fresh
        else:
            import core_fresh
        if getattr(args,"lab_real_map",None):
            import d_realmap
            put("real-map.bin", d_realmap.payload(args.lab_real_map,args.lab_seats))
        put("map-header.bin", core_fresh.header((base/"save-source.bin").read_bytes(),getattr(args,"lab_seats",2),getattr(args,"lab_seed",None),simultaneous=True))
    if active:
        congress = CONGRESS.read_bytes()
        if hashlib.sha256(congress).hexdigest() != CONGRESS_SHA:
            raise ValueError("Unexpected installed XP2 WorldCongress.lua")
        texts.append(congress.decode("utf-8-sig"))
        put("runtime/congress.lua", texts[0].encode("utf8"))
        for table in args.info:
            if not re.fullmatch("[A-Za-z_][A-Za-z_0-9]{0,95}", table):
                raise ValueError("Expected a literal GameInfo table name")
            texts.append("GameInfo." + table)
        scripts = args.gameplay + args.probe
        if len(scripts) > 64:
            raise ValueError("At most 64 script files")
        for index, path in enumerate(scripts):
            if (path.is_symlink() or path.suffix.lower() != ".lua" or not path.is_file()
                    or not 0 < path.stat().st_size <= 2 << 20):
                raise ValueError("Expected an archived Lua source")
            if core_lab.file_sha(path) == CONGRESS_SHA:
                raise ValueError("XP2 Congress is already loaded")
            text = path.read_text(encoding="utf-8-sig")
            if "\0" in text or text.startswith("\x1b"):
                raise ValueError("Expected Lua source text")
            texts.append(text)
            put(f"runtime/input{index}.lua", text.encode("utf8"))
        put("runtime/host.lua", (HERE / "core_runtime.lua").read_bytes())
        info = core_info.build_info(args.snapshot / "DebugGameplay.sqlite", texts + getattr(args,"scenario_texts",[]))
        info += getattr(args,"locale_chunk","")
        put("runtime/info.lua", info.encode("utf8"))
    flags = (int(active), len(args.gameplay), len(args.probe), int(args.interactive),
             int(args.take_seats), int(args.fresh), plugin or "-")
    put("runtime/options.txt", ("%d %d %d %d %d %d %s\n" % flags).encode("ascii"))
    return dict(hks=active, congress=active, scripts=len(args.gameplay), probes=len(args.probe), plugin_sha256=plugin,
                seed=getattr(args,"lab_seed",None), fresh=args.fresh, take_seats=args.take_seats, interactive=args.interactive, hashes=hashes)
