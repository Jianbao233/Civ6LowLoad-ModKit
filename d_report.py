"""Read-only replay of worker receipts, independent of the summary. No Lua execution."""
from collections import Counter, defaultdict
import json
import re

import core_play
from d_session import HERE, fields


def require(ok,why):
    if not ok:
        raise ValueError(why)


def read(root,key):
    return json.loads((root/(key+".json")).read_bytes())


def sources():
    return {p.name:core_play.file_sha(p) for pattern in ("d_*.py","lab_actions.lua","lab_state.lua","community.py")
            for p in HERE.glob(pattern)}


def seal(root):
    return {p.relative_to(root).as_posix():core_play.file_sha(p)
            for p in root.glob("**/*") if p.is_file() and p.name!="seal.json"}


def wire(rows,seat,plan,n,*,require_rejoin=False):
    expected=[]
    cursor=None
    for step in plan:
        if step["name"]=="rejoin-link":
            cursor=len(expected)
        if step.get("actor") is not None:
            kind=0xd7c02786 if step["name"].startswith("end-") else None
            if step["name"] in ("trade","settle"):
                kind=0x8c0f3f36
            expected.append((step["actor"],kind))
            if kind==0xd7c02786 and step["actor"]==0 and not step["name"].startswith("end-congress-"):
                expected.extend((i,0x1bdb4f5c) for i in range(n))
    frames=[]
    joins=[]
    drops=[]
    for row in rows:
        if row["phase"]=="detached":
            require(not joins and row["side"]==seat and row["cursor"]==len(frames),"Wrong EOF")
            drops.append(row["cursor"])
        if row["phase"]=="rejoined":
            require(row["side"]==seat and row["cursor"]==len(frames),"Wrong reconnect cursor")
            joins.append(row["cursor"])
        if row["phase"]!="wire":
            continue
        i=len(frames)
        require(i<len(expected),"Extra packet")
        a,kind=expected[i]
        require(row["sequence"]==i+1 and row["actor"]==a and row["side"]==seat and
                row["sent"] is (a==seat) and (kind is None or row["kind"]==kind)
                and row["bytes"]>=4 and re.fullmatch("[a-f0-9]{64}",row["tag"]),"Bad packet")
        frames.append((a,row["kind"],row["bytes"],row["tag"]))
    require(len(frames)==len(expected) and [r["count"] for r in rows if r["phase"]=="wire_closed"]==
            [len(expected)],"Incomplete exchange")
    reconnect=require_rejoin
    require(joins==([cursor] if reconnect and seat<2 else []),"Missing or extra reconnect")
    if any(x["name"]=="drop-link" for x in plan):
        require(drops==joins,"Missing EOF before reconnect")
    return frames


def require_events(gameplay,names):
    for item in names:
        bus,name=item.split(".")
        counts=gameplay["delivered" if bus=="Events" else "notifications"]
        require(counts.get(name,0)>0,"Missing native event "+item)


def movement(log,obs,delivered):
    """Raw engine coordinates before Lua dispatch, grouped by command reply."""
    seq=0
    path=[]
    done=Counter()
    for line in log.splitlines():
        if line.startswith("[D-STEP] "):
            i,turn=map(int,line.split()[1:])
            require(i==seq and i<len(obs) and obs[i]["turn"]==turn,"Wrong movement checkpoint")
            seq+=1
        elif line.startswith("[D-PATH] "):
            owner,unit,x,y,visible,change=map(int,line.split()[1:])
            require(visible in (0,1),"Non-boolean local visibility")
            path.append((seq,owner,unit,x,y,change,visible))
        elif line.startswith("[D-MOVE] "):
            owner,unit,x,y=map(int,line.split()[1:])
            done[seq,owner,unit,x,y]+=1
    require(seq==len(obs) and len(path)==delivered.get("UnitMoved",0)
            and sum(done.values())==delivered.get("UnitMoveComplete",0),"Incomplete movement trace")
    return path,done


def compare_moves(reference,other,obs,seat):
    a,x=reference
    b,y=other
    require([e[:-1] for e in a]==[e[:-1] for e in b],"Different unit movement paths")
    flags=defaultdict(lambda:[[],[]])
    for u,v in zip(a,b):
        for side,event in enumerate([u,v]):
            flags[event[:3]][side].append(event[-1])
    delta=[]
    for side,diff in ((0,x-y),(seat,y-x)):
        for (seq,owner,unit,i,j),count in sorted(diff.items()):
            values=flags[seq,owner,unit]
            crossing=[len(set(f))>1 for f in values]
            delta.append(dict(seq=seq,turn=obs[seq]["turn"],owner=owner,unit=unit,x=i,y=j,
                              extra_at=side,count=count,flags=values,
                              one_boundary=crossing==[side==0,side==seat]))
    return dict(peer=seat,steps=len(a),local_flag_differences=sum(u!=v for u,v in zip(a,b)),
                complete=[sum(x.values()),sum(y.values())],differences=delta)


def check_restart_frames(first,second,cut):
    # Each prefix is a fresh native Writer serialization. Compare its HMAC to
    # the actual peer, then compare the two runs by command, reply and state.
    require(0<cut<len(first)==len(second) and first[cut:]==second[cut:] and
            [f[:3] for f in first[:cut]]==[f[:3] for f in second[:cut]],"Different restart traffic")


def replacement(root,obs,plan,original,replayed,pids):
    cut=next(i for i,x in enumerate(plan) if x["name"]=="rejoin-link")
    require([e["name"] for e in obs[cut-1:cut+1]]==["seat-ai-state","world"],"Wrong replay point")
    t={k:read(root/k,"interval") for k in ("0","1","old-guest","replay-host")}
    require(all(v["start"]<v["end"] for v in t.values()) and
            t["old-guest"]["end"]<min(t[k]["start"] for k in ("1","replay-host")) and
            max(t[k]["start"] for k in ("1","replay-host"))<min(t[k]["end"] for k in ("0","1","replay-host")),
            "Guest restart order")
    retired=[]
    for seat,name in enumerate(("replay-host","old-guest")):
        p=root/name
        data=read(p,"inputs")
        ref=read(root/str(seat),"inputs")
        require(all(data[k]==ref[k] for k in ("hashes","sources","save","extensions")),"Replay input mismatch")
        result=read(p,"results")
        proc=read(p,"process")
        pid=read(p,"schedule")["pid"]
        rows=list(core_play.read_events(p/"worker.log"))
        verified=core_play.verify(rows,data["counts"],data["save"],data["turns"],
                                  extensions=data["extensions"],ended=True)
        require(all(result[k]==v for k,v in verified.items()) and not result["turns_advanced"] and
                result["copies_verified"] and result["fresh"] and not result["save_restored"] and not result["memory"]["graphics_or_client_modules"]
                and pid==result["memory"]["pid"] and pid not in pids and result["exit_code"]==proc["exit_code"]==0,
                "Retired process mismatch")
        pids.add(pid)
        commands=[(r["sequence"],r["turn"],r["value"],r["ok"]) for r in rows if r["phase"]=="command"]
        require(commands==[(e["seq"],e["turn"],e["values"][seat],True) for e in obs[:cut+1]],"Replay command mismatch")
        count=sum(x.get("actor") is not None for x in plan[:cut])
        require([(r["phase"],r["side"],r.get("cursor",r.get("count",r.get("pid")))) for r in rows
                 if r["phase"] in ("wire_open","detached","retired","rejoined","wire_closed")]==
                [("wire_open",seat,pid),("detached",seat,count),("retired",seat,count),("wire_closed",seat,count)],
                "Retirement order")
        packets=[(r["sequence"],r["side"],r["actor"],r["kind"],r["bytes"],r["tag"])
                 for r in rows if r["phase"]=="wire"]
        frames=original if seat==1 else replayed
        require(packets==[(i,seat,*f) for i,f in enumerate(frames[:count],1)],"Replayed frame mismatch")
        retired.append(proc["job_peak_private_mib"])
    check_restart_frames(original,replayed,count)
    return dict(checkpoint=cut,prefix_frames=count,distinct_workers=len(pids),retired_peaks_mib=retired,
                regenerated_tags=sum(a!=b for a,b in zip(original[:count],replayed[:count])))


def evaluate(root):
    meta=read(root,"session")
    n=meta["players"]
    turns=meta["turns"]
    joint=meta.get("joint",False)
    plan=read(root,"plan")
    obs=read(root,"observations")
    db=read(root,"project")
    mem=read(root,"concurrent")
    require(mem["workers"]==n and len(obs)==len(plan)+1 and plan[0]["name"]=="seat","Short batch")
    require(not joint and meta["mode"]=="run","Expected community scenario")
    scripts=[r for r in db["actions"] if r["enabled"] and r["action"]=="AddGameplayScripts"]
    extra={}
    if "compatibility" in meta:
        extra.update(compatibility=meta["compatibility"],db=db["db"])
    checks=0
    if meta.get("rejoin"):
        names=[s["name"] for s in plan]
        wanted=["drop-link","transport-hold","pre-drop","rejoin-link","transport-return","reconnect","rejoined-active"]
        if meta.get("handoff"):
            wanted[3:4]=["seat-ai","seat-ai-state","rejoin-link","seat-human","seat-human-state"]
            require(n==2 and "end-0-1" not in names,"Invalid AI plan")
        require([k for k in names if k in wanted]==wanted,"Incomplete handoff sequence")
        extra.update(loopback_rejoined=True,ai_handoff=bool(meta.get("handoff")))
    ai=False
    for i,event in enumerate(obs):
        step=plan[i-1] if i else {"name":"ready"}
        name=step["name"]
        v=event["values"]
        require(len(v)==n and event["seq"]==i and event["name"]==name,"Step mismatch")
        if name=="seat":
            require(v==list(map(str,range(n))),"Seat identity")
        elif name!="stats":
            require(len(set(v))==1,"Different responses")
        if step.get("expected") is not None:
            require(v==[step["expected"]]*n,"Unexpected response")
        if name in ("seat-ai","seat-human"):
            ai=name=="seat-ai"
        if name=="world":
            state=fields(v[0])
            if meta.get("real_map") and not checks:
                import d_realmap
                d_realmap.check_world(state,meta["real_map"])
            if meta.get("state_detail"):
                import d_diff
                d_diff.validate(state)
                extra["state_detail"]=True
            require(int(state["turn"])==event["turn"] and all(state[f"player.{k}.human"]==("false" if k==1 and ai else "true")
                    for k in range(n)),"World roster")
            checks+=1
    pids=set()
    peaks=[]
    skipped=[]
    script_hashes={}
    shared_inputs=None
    unbridged=set()
    delivery=[]
    for seat in range(n):
        p=root/str(seat)
        data=read(p,"inputs")
        ext=data["extensions"]
        shared=ext["hashes"]
        if not seat:
            shared_inputs=shared
        import compat_receipt
        compat_receipt.verify(meta.get("compatibility"),data,db.get("db"),meta.get("real_map"))
        require(shared_inputs==shared and "map-header.bin" in shared,"Different shared inputs")
        proc=read(p,"process")
        result=read(p,"results")
        settings=read(p,"schedule")
        pid=settings["pid"]
        rows=list(core_play.read_events(p/"worker.log"))
        if meta.get("actions"):
            require(ext["probes"]==2 and
                    ext["hashes"][f"runtime/input{len(scripts)+1}.lua"]==meta["code"]["lab_actions.lua"],
                    "Test helper identity")
            extra["actions"]=True
        if meta.get("real_map"):
            import d_realmap
            generated=[r for r in rows if r["phase"]=="generated"]
            require(meta["real_map"]["save_sha256"]==data["save"]["sha256"] and meta["real_map"]["players"]==n and len(generated)==1 and meta.get("seed") is None,"Invalid real map session")
            map_receipt=d_realmap.verify(meta["real_map"],ext,generated[0])
            require(extra.setdefault("map",map_receipt)==map_receipt,"Different real maps")
        if meta.get("seed") is not None:
            seed=meta["seed"]
            generated=[r for r in rows if r["phase"]=="generated"]
            require(n>2 and ext.get("seed")==seed and len(generated)==1 and
                    generated[0].get("seed")==seed and generated[0]["map_seed"]==(seed+1)&0x7fffffff and
                    generated[0]["verified_starts"]>=n and 0<generated[0]["plains"]<1144,
                    "Seeded generation receipt")
            map_receipt={k:generated[0][k] for k in ("seed","map_seed","plains","terrain_id","verified_starts")}
            require(extra.setdefault("map",map_receipt)==map_receipt,"Different generated maps")
        verified=core_play.verify(rows,data["counts"],data["save"],data["turns"],extensions=ext,ended=True)
        require(all(result[k]==v for k,v in verified.items()) and result["turns_advanced"]==turns
                and result["final"]["human"]==n and result["final"]["active"]==n
                and result["fresh"] and not result["save_restored"],"Incomplete XP2 run")
        require(pid not in pids and result["memory"]["pid"]==pid and proc["exit_code"]==result["exit_code"]==0
                and not result["memory"]["graphics_or_client_modules"] and result["copies_verified"]
                and 0<len(settings["cpus"])<=meta["cpus"] and settings["priority"]==16384,"Process mismatch")
        if "cpu_set" in meta:
            require(set(settings["cpus"])==set(meta["cpu_set"]),"Wrong scheduler CPU set")
        pids.add(pid)
        peaks.append(proc["job_peak_private_mib"])
        require([(r["side"],r["pid"]) for r in rows if r["phase"]=="wire_open"]==[(seat,pid)],"Open")
        require(data["hashes"]["DebugGameplay.sqlite"]==db["gameplay_db"] and
                all((data["save"]["sha256"] if k.endswith(".Civ6Save") else data["hashes"][k])==v
                    for k,v in db["source"].items() if k!="DebugGameplay.sqlite")
                and ext["scripts"]==len(scripts) and ext["live"] and ext.get("live_seats",2)==n,"Source mismatch")
        for index,script in enumerate(scripts):

            digest=ext["hashes"][f"runtime/input{index}.lua"]
            require(script_hashes.setdefault(index,digest)==digest,"Script disagreement")
        frames=wire(rows,seat,plan,n,require_rejoin=meta.get("rejoin",False))
        if not seat:
            reference=frames,data["hashes"],data["sources"]
        require(reference[1:]==(data["hashes"],data["sources"]),"Different host or database")
        if not meta.get("restart_guest"):
            require(reference[0]==frames,"Different frame")
        cmds=[r for r in rows if r["phase"]=="command"]
        require(len(cmds)==len(obs) and all(r["ok"] and (r["sequence"],r["turn"],r["value"])==
                (e["seq"],e["turn"],e["values"][seat]) for r,e in zip(cmds,obs)),"Command readback")
        gameplay=result["gameplay"]
        if meta.get("trace_moves"):
            trace=(p/"stderr.log").read_text(encoding="utf8",errors="replace")
            current=movement(trace,obs,gameplay["delivered"])
            if not seat:
                baseline=current
                extra["movement"]=[]
            else:
                extra["movement"].append(compare_moves(baseline,current,obs,seat))
        if meta.get("settle"):
            require(sum(step["name"]=="settle" for step in plan)==n and result["final"]["cities"]>=n
                    and gameplay["delivered"].get("CityInitialized",0)>=n,"Missing founded cities")
            extra["cities"]=result["final"]["cities"]
        if "required" in meta:
            require_events(gameplay,meta["required"])
            delivery.append({bus+"."+name:count for bus,key in [("Events","delivered"),("GameEvents","notifications")]
                             for name,count in gameplay[key].items()})
        unbridged.update(gameplay["unbridged_events"])
    if meta.get("restart_guest"):
        require(meta.get("handoff") and meta.get("rejoin"),"Guest restart needs a native handoff")
        extra["replacement"]=replacement(root,obs,plan,reference[0],frames,pids)
    if delivery:
        names=sorted(set().union(*delivery))
        extra["event_types_all"]=sum(all(k in row for row in delivery) for k in names)
        extra["difference_counts"]={k:[row.get(k,0) for row in delivery] for k in names
                                    if len({row.get(k,0) for row in delivery})>1}
    return dict(status="PASS",mod=db["mod"],version=db["version"],case=meta["case"],players=n,
                start=result["initial_turn"],end=result["final_turn"],checks=checks,frames=len(frames),
                scripts=ext["scripts"],database_changes=db.get("changes",{}),memory=mem,worker_peaks_mib=peaks,
                skipped=skipped,unbridged=sorted(unbridged),retail_parity=False,**extra)


def verify(root):
    require(not (root/"failure.json").exists() and read(root,"seal")==seal(root),"Incomplete or changed receipts")
    report=evaluate(root)
    require(read(root,"results")==report,"Summary drift")
    return report
