"""Two to eight independent XP2 engines, one ordered command schedule, no retail lobby."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import io
import json
import secrets
import socket
import threading
import time

import core_lab
import core_commands
import core_play
import profiles

HERE = Path(__file__).resolve().parent
DEFAULT = HERE / "runs/default"


scratch=core_play.scratch


def archive(folder):
    for root in (Path(os.environ["LOCALAPPDATA"])/"Firaxis Games",core_lab.EXE.parents[3],
                 Path.home()/"Documents/My Games/Sid Meier's Civilization VI"):
        if folder.resolve().is_relative_to(root.resolve()):
            raise ValueError("Use a private offline archive")
    manifest=json.loads((folder/"archive.json").read_bytes())
    if manifest.get("schema")!="xp2-duel-v1" or manifest.get("turn")!=1:
        raise ValueError("Use a T1 Duel archive from community.py prepare")
    entries=manifest["files"]
    save, = (e for e in entries if e["name"].endswith(".Civ6Save"))
    if len(entries)!=4 or {e["name"] for e in entries} != {
            save["name"], "DebugConfiguration.sqlite", "DebugLocalization.sqlite", "DebugGameplay.sqlite"}:
        raise ValueError("Expected one sealed save and its three databases")
    for e in entries:
        f = folder/e["name"]
        if f.parent!=folder or f.resolve()!=f or core_play.file_sha(f)!=e["sha256"]:
            raise ValueError("Invalid archive input")
    turn=json.loads((folder/"archive.json").read_bytes()).get("turn")
    expect=[] if turn is None else ["--expect-turn",str(turn)]
    return [*expect,"--snapshot",str(folder),"--save",str(folder/save["name"]),
            "--expect-save-sha256",save["sha256"],"--take-seats"]


def fields(raw):
    out = {}
    for line in raw.splitlines():
        k, v = line.split("=",1)
        if not k or k in out:
            raise ValueError("Malformed state")
        out[k] = v
    if "turn" not in out:
        raise ValueError("Missing turn")
    return out


def difference(a,b):
    keys = sorted(set(a)|set(b))
    return [{"field":k,"A":a.get(k),"B":b.get(k)} for k in keys if a.get(k)!=b.get(k)]


def lua(name, code, expected=None, actor=None):
    return dict(name=name,code=code,expected=expected,actor=actor)


def settle(seats):
    for seat in range(seats):
        yield lua("settle", """local id=Game.GetLocalPlayer()
for _,u in Players[id]:GetUnits():Members() do
    if u:GetType()==GameInfo.Units.UNIT_SETTLER.Index then
        XP2Wire.Submit(UnitOperationTypes.FOUND_CITY,u:GetID(),{})
        return
    end
end
error("Missing starting settler")""","true",seat)
    yield lua("capitals",f"for i=0,{seats-1} do assert(Players[i]:GetCities():GetCapitalCity()) end;return true","true")


def rejoin_steps(handoff):
    yield lua("drop-link","--lab-drop","detached")
    yield lua("transport-hold","--lab-hold","held")
    yield lua("pre-drop","return Players[1]:IsHuman()","true")
    if handoff:
        yield lua("seat-ai","--lab-ai","computer")
        yield lua("seat-ai-state","return not Players[1]:IsHuman()","true")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1",0))
        port=probe.getsockname()[1]
    yield lua("rejoin-link",f"--lab-rejoin: {port}","rejoined")
    if handoff:
        yield lua("seat-human","--lab-human","human")
        yield lua("seat-human-state","return Players[1]:IsHuman()","true")
    yield lua("transport-return","--lab-return","returned")
    yield lua("reconnect","return Players[1]:IsHuman()","true")


def turn_steps(index,seats=2):
    for i in reversed(range(seats)):
        yield lua(f"end-{index}-{i}",
                  "XP2Wire.Submit(ActionTypes.ACTION_ENDTURN,Game.GetLocalPlayer(),{REASON='UserForced'})",
                  "true", i)
    yield dict(name=f"turn-{index}", advance=True)
    yield lua("world","return LabState()")


def request(step,seat,seats=2):
    if step.get("advance"):
        return dict(op="advance",turns=1)
    actor = step.get("actor")
    code = step["code"]
    if actor is not None:
        if type(actor)!=int or not 0<=actor<seats:
            raise ValueError("Unknown native seat")
        code = f"--wire {actor}\n" + (code if seat==actor else "return true")
    elif code.startswith("--wire"):
        raise ValueError("Use explicit actor")
    return dict(op="lua",code=code)


def checkpoints(steps):
    yield lua("world","return LabState()")
    for step in steps:
        if step["name"]=="world":
            continue
        yield step
        if step.get("advance") or step["name"].startswith("user-") or (
                step.get("actor") is not None and not step["name"].startswith("end-")
                ) or step["name"] in ("pre-drop","seat-ai-state","reconnect"):
            yield lua("world","return LabState()")


def run(root, folder, plan, setup, seats=2, cpu_limit=4, restart_guest=False):
    if not 2<=seats<=8: raise ValueError("Use 2..8 seats")
    tmp=scratch(seats+int(restart_guest))
    args0 = archive(folder)
    plan = [lua("seat","return Game.GetLocalPlayer()"),*checkpoints(plan)]
    session=json.loads((root/"session.json").read_bytes()) if (root/"session.json").exists() else {}
    terminal=getattr(setup,"terminal",False)
    if terminal:
        if seats!=2 or restart_guest or not plan[-2].get("advance") or plan[-1]["name"]!="world":
            raise ValueError("A terminal test must finish with a paired advance")
        plan.pop()
    state_detail=session.get("state_detail",False)
    seed=session.get("seed")
    if state_detail:
        for step in plan:
            if step["name"]=="world":
                step["code"]="return LabState(true,GameInfo.Buildings)"
    nonce = secrets.token_hex(32)
    with socket.socket() as test:
        test.bind(("127.0.0.1",0))
        port = str(test.getsockname()[1])
    replies, records, failures = {}, [], []
    cohort = core_play.Cohort(seats)
    prepared=threading.Barrier(seats,timeout=90) if seats>2 else None
    profiles.record(root/"plan.json",plan)

    def check():
        a = replies[0]
        ordered = [replies[i] for i in range(seats)]
        seq = a["sequence"]
        step = plan[seq-1] if seq else {"name":"ready"}
        name = step["name"]
        vals = [r["value"] for r in ordered]
        if len(set(vals))==1:
            vals=[vals[0]]*seats
        rec = dict(seq=seq,name=name,turn=a["turn"],values=vals)
        records.append(rec)
        if any(not r["ok"] or r["turn"]!=a["turn"] or seq!=r["sequence"] for r in ordered):
            raise ValueError(f"Failed command {seq} {name}: {vals!s}"[:450])
        if name=="world":
            states = list(map(fields,vals))
            delta = [dict(seat=i,**v) for i in range(1,seats) for v in difference(states[0],states[i])]
            if delta:
                profiles.record(root/"divergence.json",dict(sequence=seq,turn=a["turn"],
                                preceding=plan[max(0,seq-2)]["name"],differences=delta))
                raise ValueError(f"Diverged at T{a['turn']}: {delta[0]}")
        if name=="seat":
            if vals!=list(map(str,range(seats))):
                raise ValueError("Local player mismatch")
        elif name!="stats" and len(set(vals))!=1:
            profiles.record(root/"divergence.json",dict(sequence=seq,turn=a["turn"],preceding=name,
                differences=[dict(seat=i,field="response",A=vals[0],B=v) for i,v in enumerate(vals) if v!=vals[0]]))
            raise ValueError(f"Disagreement at {seq} {name}")
        if step.get("expected") is not None and vals!=[step["expected"]]*seats:
            raise ValueError(f"Unexpected {name}: {vals!s}, expected {step['expected']}"[:400])

    gate = threading.Barrier(seats,action=check,timeout=55)
    cut=next(i for i,x in enumerate(plan) if x["name"]=="rejoin-link") if restart_guest else -1
    if restart_guest and (seats!=2 or [s["name"] for s in plan[cut-2:cut]]!=["seat-ai-state","world"]):
        raise ValueError("Expected the AI checkpoint")
    rebuild=threading.Barrier(2,timeout=55)
    resume=threading.Barrier(2,timeout=85)

    class Peer(core_commands.Broker):
        def exchange(self,event):
            seq=event["sequence"]
            if self.rebuilding and seq<=cut:
                ref=records[seq]
                if not event["ok"] or (event["turn"],event["value"])!=(ref["turn"],ref["values"][self.seat]):
                    raise ValueError(f"Replay diverged at {seq} on seat {self.seat}")
                rebuild.wait()
            else:
                replies[self.seat]=event
                gate.wait()
            if seq==cut and not self.retire:
                resume.wait()
            return super().exchange(event)

    def launch(seat,label=None,replaying=False):
        dst=root/(label or str(seat))
        dst.mkdir()
        started=time.perf_counter_ns()
        try:
            actions=plan[:cut] if label else plan
            count=sum(1 for x in actions if x.get("advance"))
            args=core_play.parse([*args0,"--interactive","--turns",str(count+1),"--timeout","240"])
            steps = [request(x,seat,seats) for x in actions]+([] if terminal else [dict(op="end")])
            stream = io.BytesIO(b"".join(json.dumps(x).encode()+b"\n" for x in steps))
            broker=Peer(args,120,stream,io.StringIO(),replay=True)
            broker.seat=seat
            broker.live=True
            broker.prepared=prepared
            broker.compiled_host=compiled_host
            broker.cpu_limit=cpu_limit
            broker.job_mib=256
            broker.rebuilding=replaying
            broker.retire=bool(label)
            if not label:
                broker.live_cohort=cohort
            broker.pair_env=dict(LLQA_PAIR_PORT=port,LLQA_PAIR_ROLE=str(seat),LLQA_PAIR_NONCE=nonce,LLQA_PAIR_LIVE="1")
            if label:
                broker.pair_env["LLQA_PAIR_RETIRE"]="1"
            if replaying:
                broker.pair_env["LLQA_PAIR_PORT"]=replay_port
            args.lab_seats=broker.lab_seats=seats
            args.fresh=True
            if session.get("real_map"):
                args.lab_real_map=Path(session["real_map"]["path"])
            if seats>2:
                args.lab_seed=broker.lab_seed=seed
                broker.pair_env["LLQA_PAIR_COUNT"]=str(seats)
            with TemporaryDirectory(dir=tmp,prefix="llqa-xp2-") as work:
                setup(args,Path(work),seat)
                if state_detail and seat==0 and not replaying:
                    import d_diff
                    d_diff.index(root,args.gameplay)
                args.scenario_texts=[step["code"] for step in plan if "code" in step]+list(getattr(setup,"info_texts",()))
                args.probe=list(args.probe or [])
                args.probe.insert(0,HERE/"lab_state.lua")
                result=core_play.trial(args,dst,Path(work),broker=broker)
                if getattr(setup,"collect_native",None):
                    setup.collect_native(Path(work)/"0",seat)
                if getattr(setup,"checkpoint",None) and seat==0 and not replaying:
                    setup.checkpoint(Path(work)/"0"/"checkpoint.xp2")
            broker.verify_result(result)
            if terminal and (not result.get("victory") or broker.ended):
                raise ValueError("Expected a native victory on the last advance")
            if (not terminal and not broker.ended) or result["turns_advanced"]!=count:
                raise ValueError("Incomplete scenario")
            profiles.record(dst/"results.json",result)
            if restart_guest:
                profiles.record(dst/"interval.json",dict(start=started,end=time.perf_counter_ns()))
            return result
        except BaseException as exc:
            failures.append(exc)
            if prepared is not None: prepared.abort()
            gate.abort()
            rebuild.abort()
            resume.abort()
            cohort.gate.abort()
            raise
    try:
        with TemporaryDirectory(dir=tmp,prefix="llqa-build-") as build:
            exe=core_lab.build(Path(build))
            compiled_host=exe,core_play.file_sha(exe)
            with ThreadPoolExecutor(seats+int(restart_guest)) as pool:
                if restart_guest:
                    host=pool.submit(launch,0)
                    pool.submit(launch,1,"old-guest").result()
                    # Only start the scratch host and replacement after the old job exited.
                    with socket.socket() as test:
                        test.bind(("127.0.0.1",0))
                        replay_port=str(test.getsockname()[1])
                    mirror=pool.submit(launch,0,"replay-host",True)
                    new=pool.submit(launch,1,None,True)
                    mirror.result()
                    results=[host.result(),new.result()]
                else:
                    results=list(pool.map(launch,range(seats)))
    except BaseException:
        if not failures:
            raise
        raise next((e for e in failures if not isinstance(e,threading.BrokenBarrierError)),failures[0])
    finally:
        profiles.record(root/"observations.json",records)
    profiles.record(root/"concurrent.json",cohort.memory)
    return results,records,cohort.memory
