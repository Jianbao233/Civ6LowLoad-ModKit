"""Agent entry point. Trusted local Gameplay sources only. No client fallback."""
import argparse
import os
import datetime
import json
from pathlib import Path
import re
import secrets
import sys
import time

import psutil

import d_project
import d_session as ds
import profiles


def parse(argv):
    p=argparse.ArgumentParser(description=__doc__)
    modes=p.add_subparsers(dest="mode",required=True)
    modes.add_parser("verify").add_argument("root",type=Path)
    for mode in ("run","inspect"):
        a=modes.add_parser(mode)
        a.add_argument("--project",type=Path,required=True)
        a.add_argument("--criterion",action="append",default=[])
        if mode=="inspect":
            continue
        a.add_argument("--players",type=int,default=2,choices=range(2,9))
        a.add_argument("--cpus",type=int,default=4,choices=range(1,9))
        a.add_argument("--real-map",type=Path,help="verified T1 terrain, features and resources (2..8 seats)")
        a.add_argument("--seed",type=int,help="3..8 seats only, sets the XP2 game and fixture map seeds")
        a.add_argument("--state-detail",action="store_true",help="compare extended world layers")
        a.add_argument("--rejoin",action="store_true",help="disconnect and reconnect seat 1 on loopback at T1")
        a.add_argument("--restart-guest",action="store_true",help="rebuild guest in another process via T1 replay")
        a.add_argument("--handoff",action="store_true",help="also exercise XP2 AI control during the two-seat disconnect")
        a.add_argument("--settle",action="store_true",help="send a native found-city operation per fresh seat")
        a.add_argument("--require-event",action="append",default=[],help="Events.Name or GameEvents.Name on every peer")
        a.add_argument("--turns",type=int,default=3)
        a.add_argument("--archive",type=Path,default=ds.DEFAULT)
        a.add_argument("--snapshot-only",action="store_true")
        a.add_argument("--scenario",type=Path)
        a.add_argument("--actions",action="store_true",help="enable the trusted Test scenario helpers")
        a.add_argument("--text",action="append",default=[],help="explicit InGame UpdateText action")
        a.add_argument("--language",choices=["zh_Hans_CN","en_US"],default="zh_Hans_CN")
        a.add_argument("--watch",action="append",default=[])
    args=p.parse_args(argv)
    if any(not re.fullmatch(r"(Events|GameEvents)\.[A-Za-z][A-Za-z0-9_]*",v)
           for v in getattr(args,"require_event",())):
        p.error("Use Events.Name or GameEvents.Name")
    if getattr(args,"real_map",None) and args.seed is not None:
        p.error("--real-map needs 2..8 players and no --seed")
    if getattr(args,"real_map",None):
        args.state_detail=True
    if getattr(args,"seed",None) is not None and (args.players<3 or not 0<=args.seed<2**31):
        p.error("--seed needs 3..8 players and an integer in 0..2147483647")
    if getattr(args,"restart_guest",False):
        args.handoff=True
    if getattr(args,"handoff",False):
        if args.players!=2 or not args.settle:
            p.error("--handoff requires two players and --settle")
        args.rejoin=True
    if not 1<=getattr(args,"turns",1)<=100:
        p.error("Use 1..100 turns")
    return args


def scenario(args):
    steps=list(ds.settle(args.players)) if args.settle else []
    pending={}
    if args.watch:
        if any(not re.fullmatch("[A-Za-z0-9_.-]{1,64}",k) for k in args.watch):
            raise ValueError("Invalid property")
        keys=",".join(json.dumps(k) for k in sorted(set(args.watch)))
        steps.append(ds.lua("user-watch","LabWatch={"+keys+"};return true","true"))
    if args.scenario:
        items=json.loads(args.scenario.read_text(encoding="utf-8-sig"))
        if not isinstance(items,list) or not 1<=len(items)<=200:
            raise ValueError("Expected 1..200 scenario steps")
        seen=set()
        for item in items:
            if not isinstance(item,dict) or not isinstance(item.get("name"),str) or item["name"] in seen:
                raise ValueError("Each scenario step needs a unique name")
            seen.add(item["name"])
            code=item.get("code")
            if not isinstance(code,str) or not code.strip() or len(code.encode())>65535 or "\x00" in code or "\x1b" in code:
                raise ValueError("Expected nonempty, bounded Lua source")
            after=item.pop("after",0)
            if type(after)!=int or not 0<=after<=args.turns:
                raise ValueError("Invalid turn offset")
            if set(item)-{"name","code","actor","expected"} or not re.fullmatch("[A-Za-z0-9_.-]{1,60}",item["name"]):
                raise ValueError("Invalid scenario step")
            if item["code"].lstrip().startswith(("--wire","--lab-","--d-")):
                raise ValueError("Reserved wire directive")
            if item.get("expected") is not None and not isinstance(item["expected"],str):
                raise ValueError("Expected must be a string")
            step=ds.lua(**dict(item,name="user-"+item["name"]))
            if getattr(args,"actions",False):
                import d_actions
                step=d_actions.guard(step)
            ds.request(step,0,args.players)
            pending.setdefault(after,[]).append(step)
    for i in range(args.turns+1):
        steps.extend(pending.get(i,[]))
        if i<args.turns:
            if not i and args.rejoin:
                steps.extend(ds.rejoin_steps(args.handoff))
            steps.extend(step for step in ds.turn_steps(i,args.players)
                         if not (args.handoff and step["name"]=="end-0-1"))
            if not i and args.rejoin:
                steps.append(ds.lua("rejoined-active","return Players[1]:IsHuman() and Players[1]:IsTurnActive()","true"))
    return steps


def generic(args,root):
    steps=scenario(args)
    with d_project.stage(args.project,args.archive.resolve(),root,args.players,args.criterion,
                         args.snapshot_only) as (folder,scripts,_):
        chunk=""
        if args.text:
            chunk,loc=d_project.locale(args.project,args.text,args.language)
            profiles.record(root/"locale.json",loc)
        def setup(options,work,seat):
            options.locale_chunk=chunk
            options.gameplay=scripts
            options.probe=[ds.HERE/"lab_actions.lua"] if args.actions else []
        ds.run(root,folder,steps,setup,args.players,args.cpus,args.restart_guest)


def slots(args):
    return args.players+int(getattr(args,"restart_guest",False))


def estimate(players):
    return 512+players*256


def sufficient(players,available,headroom):
    return available>=estimate(players)+1024 and headroom>=estimate(players)+1536


def main(argv):
    import d_report
    from d_freeze import restore_queued
    resolved=restore_queued(argv)
    ticket=Path(argv[2]).stem if resolved!=argv else None
    a=parse(resolved)
    if a.mode=="inspect":
        print(json.dumps(d_project.manifest(a.project,a.criterion),indent=2))
        return 0
    if a.mode=="verify":
        print(json.dumps(d_report.verify(a.root.resolve())))
        return 0
    root=ds.HERE/"runs"/("dlab-"+datetime.datetime.now().strftime("%Y%m%d-%H%M%S-")+secrets.token_hex(3))
    root.mkdir(parents=True)
    print(root,flush=True)
    start=time.monotonic()
    try:
        import d_cache
        d_cache.receipts(root/"build-cache.json")
        proc=psutil.Process()
        proc.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        allowed=proc.cpu_affinity()
        selected=os.environ.pop("LLQA_CPU_SET",None)
        group=list(map(int,selected.split(","))) if selected else allowed[-a.cpus:]
        if not 1<=len(group)<=a.cpus or not set(group)<=set(allowed):
            raise ValueError("CPU group outside inherited affinity")
        proc.cpu_affinity(group)
        import compat_receipt
        stamp=compat_receipt.capture()
        real_map=None
        if a.real_map:
            import d_realmap
            real_map=dict(d_realmap.load(a.real_map,a.players),path=str(a.real_map.resolve(strict=True)))
        profiles.record(root/"session.json",dict(compatibility=stamp,real_map=real_map,mode=a.mode,case=getattr(a,"case",None),players=a.players,
                        seed=a.seed,queue_sha256=ticket,state_detail=a.state_detail,actions=getattr(a,"actions",False),
                        turns=a.turns,cpus=a.cpus,cpu_set=proc.cpu_affinity(),transport="XP2-local-TCP",client=False,trace_moves=True,
                        settle=a.settle,restart_guest=a.restart_guest,rejoin=a.rejoin,handoff=a.handoff,required=a.require_event,code=d_report.sources()))
        from twin_guard import memory
        available,headroom=memory()
        if not sufficient(slots(a),available,headroom):
            raise MemoryError("Low available RAM or commit headroom; use the local queue")
        generic(a,root)
        if d_report.sources()!=d_report.read(root,"session")["code"]:
            raise ValueError("Test runner changed while executing")
        if ticket and restore_queued(argv)!=resolved:
            raise ValueError("Queue input changed during execution")
        result=d_report.evaluate(root)
        profiles.record(root/"results.json",result)
        profiles.record(root/"seal.json",d_report.seal(root))
        print(json.dumps(d_report.verify(root)),flush=True)
        print("Elapsed %.2fs"%(time.monotonic()-start))
        return 0
    except Exception as e:
        if hasattr(e,"report"):
            profiles.record(root/"runtime-drift.json",e.report)
        profiles.record(root/"failure.json",dict(error=type(e).__name__,detail=str(e)[:1024]))
        if (root/"divergence.json").exists():
            try:
                import d_diff
                d_diff.write(root)
            except Exception as diagnosis:
                print("Additional diagnosis failed:",str(diagnosis)[:300],file=sys.stderr)
        print(type(e).__name__,str(e)[:1024],file=sys.stderr)
        return 1


if __name__=="__main__":
    sys.exit(main(sys.argv[1:]))
