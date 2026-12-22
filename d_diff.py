"""Decode detailed XP2 states and explain the first peer difference from local receipts."""
import argparse
import hashlib
import json
from pathlib import Path
import re

import profiles


ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-_"
PLOT = ("terrain", "owner", "feature", "improvement", "improvement_pillaged",
        "route", "route_pillaged", "resource", "resource_count", "district", "wonder")
YIELDS = ("FOOD", "PRODUCTION", "GOLD", "SCIENCE", "CULTURE", "FAITH")
SUBSCRIPTION = re.compile(r"\b(Events|GameEvents)\s*\.\s*([A-Za-z_]\w*)\s*\.\s*Add\s*\(")
MASK = re.compile(r"""(?:--)?\[(=*)\[.*?\]\1\]|--[^\r\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""", re.S)


def index(root, scripts):
    """Index literal subscriptions in the selected Gameplay inputs, before D adaptations."""
    rows = []
    for i, script in enumerate(scripts):
        source = Path(script)
        raw = source.read_bytes()
        text = raw.decode("utf-8-sig")
        masked = MASK.sub(lambda m: " " + "\n" * m[0].count("\n"), text)
        hooks = [{"event": f"{m[1]}.{m[2]}", "line": 1 + masked.count("\n", 0, m.start())}
                 for m in SUBSCRIPTION.finditer(masked)]
        rows.append(dict(input=i, file=source.name, sha256=hashlib.sha256(raw).hexdigest(), hooks=hooks))
    profiles.record(root/"script-index.json", rows)


def decode(block):
    """Expand one lossless block. Reject malformed rows and unbounded repeats."""
    if block is None:
        return []
    rows = []
    for token in block.split(","):
        count, star, value = token.partition("*")
        repeat = int(count) if star else 1
        if not 1 <= repeat <= 32 - len(rows):
            raise ValueError("Bad plot run")
        text = value if star else token
        values = []
        while text:
            if text[0] == "~":
                number, marker, text = text[1:].partition(";")
                if not marker:
                    raise ValueError("Bad plot escape")
                values.append(int(number))
            else:
                values.append(ALPHABET.index(text[0]) - 1)
                text = text[1:]
        row = dict(zip(PLOT, values, strict=True))
        if any(row[key] not in (0, 1) for key in ("improvement_pillaged", "route_pillaged")):
            raise ValueError("Bad pillage flag")
        rows.extend([row] * repeat)
    return rows


def validate(state):
    """Check coverage even when the same category is missing on both sides."""
    if state.get("detail.version") != "1":
        raise ValueError("Missing detailed state")
    count = int(state.get("detail.plots", 0))
    blocks = {key for key in state if key.startswith("plot.")}
    if not 0 < count <= 32 * len(blocks) or blocks != {f"plot.{i}" for i in range(0, count, 32)}:
        raise ValueError("Missing plot blocks")
    for start in range(0, count, 32):
        if len(decode(state[f"plot.{start}"])) != min(count-start, 32):
            raise ValueError("Partial plot block")
    majors = [key[:-len("research")] for key in state if re.fullmatch(r"player\.\d+\.research", key)]
    if not majors:
        raise ValueError("Missing major players")
    for player in majors:
        needed = ["faith", "religion", "pantheon", "science", "culture"]
        for peer in majors:
            if peer != player:
                needed.extend("diplomacy." + peer.split(".")[1] + "." + name for name in ("war", "friend", "allied"))
        if any(player + name not in state for name in needed):
            raise ValueError("Missing player detail")
    for key in state:
        if not re.fullmatch(r"player\.\d+\.city\.\d+\.population", key):
            continue
        city = key[:-len("population")]
        needed = ["producing", "buildings", "pantheon", "religion", *("yield." + y for y in YIELDS)]
        if any(city + name not in state for name in needed):
            raise ValueError("Missing city detail")
        buildings = [v for k, v in state.items() if k.startswith(city + "building.")]
        if int(state[city + "buildings"]) != len(buildings) or any(v not in {"pillaged", "intact"} for v in buildings):
            raise ValueError("Invalid building roster")


def layer(field):
    if field.startswith("plot."):
        return "map"
    if field.startswith("property."):
        return "property"
    if not field.startswith("player."):
        return "response" if field == "response" else "world"
    parts = field.split(".")
    if parts[2] == "city":
        target = parts[4]
        return {"building": "buildings", "buildings": "buildings", "yield": "yields",
                "producing": "production", "religion": "religion", "pantheon": "religion"}.get(target, "city")
    return {"diplomacy": "diplomacy", "met": "diplomacy", "unit": "units",
            "faith": "religion", "religion": "religion", "pantheon": "religion",
            "science": "research", "culture": "research", "civic": "research",
            "research": "research"}.get(parts[2], "player")


def expand(delta):
    """Replace packed rows with exact plot indices and concrete field deltas."""
    field = delta["field"]
    if not field.startswith("plot."):
        yield dict(delta, layer=layer(field))
        return
    start = int(field.split(".")[1])
    a, b = decode(delta["A"]), decode(delta["B"])
    for i in range(max(len(a), len(b))):
        for key in PLOT:
            va = a[i][key] if i < len(a) else None
            vb = b[i][key] if i < len(b) else None
            if va != vb:
                yield dict(seat=delta["seat"], layer="map", field=f"plot.{start+i}.{key}", A=va, B=vb)


def read(root, key, fallback=None):
    path = root / (key + ".json")
    return json.loads(path.read_bytes()) if path.is_file() else fallback


def context(root, seat, number):
    log = root/str(seat)/"native.log"
    prefix = f"[D-CONTEXT] {number} "
    if not log.is_file():
        return None
    with log.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith(prefix):
                return {name: int(n) for name, n in re.findall(
                    r"\b((?:GameEvents|Events)\.[A-Za-z_0-9]+)=(\d+)", line)}
    return None


def diagnose(root):
    """Describe the earliest observed split. Never infer causality from an event count."""
    divergence = read(root, "divergence")
    if not divergence:
        raise ValueError("No divergence.json receipt")
    seq = divergence["sequence"]
    observations = read(root, "observations", [])
    current = next((e for e in observations if e["seq"] == seq), None)
    anchor = [e for e in observations if e["name"] == "world" and e["seq"] < seq]
    last = anchor[-1]["seq"] if anchor else None
    steps = [{"seq": e["seq"], "name": e["name"]} for e in observations
             if (last or 0) < e["seq"] <= seq and e["name"] != "world"]
    details = [entry for row in divergence["differences"] for entry in expand(row)]
    layers = {}
    for detail in details:
        name = detail["layer"]
        layers[name] = layers.get(name, 0) + 1
    seats = {0, *(d["seat"] for d in divergence["differences"])}
    counts = {}
    if current and current["name"] == "world":
        counts = {str(s): context(root, s, len(anchor)+1) for s in sorted(seats)}
    names = sorted(set().union(*(d or {} for d in counts.values())))
    differing = [name for name in names if len({d.get(name, 0) for d in counts.values() if d is not None}) > 1]
    candidates = []
    scripts = read(root, "script-index", [])
    for script in scripts:
        for hook in script["hooks"]:
            if hook["event"] in names:
                candidates.append(dict(input=script["input"], file=script["file"], **hook))
    return dict(sequence=seq, turn=divergence["turn"], previous_world=last,
                preceding=divergence["preceding"], interval=steps, layers=layers,
                difference_count=len(details), examples=details[:40], events_by_seat=counts,
                event_count_differences=differing, subscription_candidates=candidates,
                scope="First observed difference. Static subscriptions and event counts are clues, not causal proof.")


def write(root):
    profiles.record(root/"diagnosis.json", diagnose(root))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    print(json.dumps(diagnose(args.root), ensure_ascii=False, indent=2))
