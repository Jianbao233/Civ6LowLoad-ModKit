"""Trusted single-player archive: native XP2 branch, new process and paged state comparison."""
import argparse
import datetime
import hashlib
import json
from pathlib import Path
import re
import secrets
import struct
import tempfile

import core_lab as lab
import core_lab_save as fmt
import core_play as play
import d_diff
import d_report
import d_session as ds
import profiles
import save_archive
from d_report import read, require

PROP="LLQA_SINGLE_WORLD"
HERE=lab.HERE


def restore(save,path,sha,turn):
    require(path.resolve(strict=True)==path.absolute() and 2048<path.stat().st_size<fmt.MAX_STREAM,
            "Invalid private world")
    raw=path.read_bytes()
    require(hashlib.sha256(raw).hexdigest()==sha and raw.startswith(fmt.CORE+lab.GUID.upper().encode("ascii")+b"\0")
            and raw.endswith(b"\x14\0\0\0CONTEXT_ACHIEVEMENTS"),"Invalid XP2 stream")
    w,h=save["width"],save["height"]
    require(fmt.uint(raw,1864)==turn and save["turn"]<=turn<=save["turn"]+60
            and (fmt.uint(raw,1888),fmt.uint(raw,1892))==(w,h),"World turn or size changed")
    grid=struct.pack("<4I",0,w*h,w,w*h)
    offset=raw.find(grid,1900,1<<20)
    require(offset>=1900 and all(raw.startswith(struct.pack("<4I",i,w*h,w,w*h),
            offset+i*(2*w*h+20)) for i in range(5)),"Missing XP2 grid")
    info=dict(save,turn=turn,stream_sha256=sha,stream_bytes=len(raw),grid_offset=offset+4,
              dialect="private-solo-stream",governor_modifiers=fmt.governor_modifiers(raw))
    for key in ("scores","frames","preview","trailer_word"):
        info.pop(key,None)
    return info,raw


def validate_options(req):
    names=set()
    items=req.get("scenario",[])
    require(isinstance(items,list) and len(items)<=200,"Use at most 200 scenario steps")
    for item in items:
        require(isinstance(item,dict) and not set(item)-{"name","code","expected","after","phase"},
                "Unexpected solo step")
        key=item.get("name")
        require(isinstance(key,str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,60}",key) and key not in names,
                "Invalid or duplicate step name")
        names.add(key)
        code=item.get("code")
        require(isinstance(code,str) and code.strip() and len(code.encode())<=65535 and "\0" not in code
                and "\x1b" not in code and not code.lstrip().startswith(("--d-","--lab-","--wire"))
                and code not in ("state","before"),"Invalid or reserved solo Lua")
        require(isinstance(item.get("expected"),str) and len(item["expected"].encode())<=65536,
                "Each step needs a string response assertion")
        after=item.get("after",0)
        require(("phase" not in item or item["phase"]=="before-save" and "after" not in item)
                and type(after)==int and 0<=after<=req["end"]-req["cut"],"Invalid step phase or turn")
    for key,pattern in (("watch",r"[A-Za-z0-9_.-]{1,64}"),("required",r"(Events|GameEvents)\.[A-Za-z][A-Za-z0-9_]{0,127}")):
        values=req.get(key,[])
        require(isinstance(values,list) and len(values)<=128 and all(isinstance(v,str) and re.fullmatch(pattern,v)
                and v!=PROP for v in values) and len(set(values))==len(values),"Invalid "+key)


def schedule(req,straight):
    first,cut,end=req["first"],req["cut"],req["end"]
    validate_options(req)
    items=req.get("scenario",[])
    code="LabWatch={"+",".join(map(json.dumps,[PROP,*req.get("watch",[])]))+"};"
    if straight:
        code+='Game:SetProperty("'+PROP+'","'+req["marker"]+'");'
    yield code+'return Game:GetProperty("'+PROP+'")',req["marker"]
    if straight and cut>first:
        yield cut-first,None
    if straight:
        for item in items:
            if "phase" in item:
                yield item["code"],item
        yield "--d-solo","solo"
    for turn in range(cut,end+1):
        if turn>cut:
            yield 1,None
        current=[item for item in items if "phase" not in item and item.get("after",0)==turn-cut]
        if current and req.get("before_actions"):
            yield "return LabState(true,GameInfo.Buildings,true)","pages"
            yield "before",turn
        for item in current:
            yield item["code"],item
        yield "return LabState(true,GameInfo.Buildings,true)","pages"
        yield "state",turn


def drive(req,straight,states,before=None):
    if before is None:
        before={}
    for action,expected in schedule(req,straight):
        if action in ("state","before"):
            parts=[]
            for i in range(pages):
                text=yield f"return LabPage({i})"
                require(0<len(text)<=60000 and (i==pages-1 or len(text)==60000),"Partial state page")
                parts.append(text)
            state=ds.fields("".join(parts))
            require(state["turn"]==str(expected) and state["property."+PROP]=="string:"+req["marker"]
                    and int(state["detail.plots"])==req["plots"],"State marker or map mismatch")
            d_diff.validate(state)
            require(all("property."+k in state for k in req.get("watch",[])),"Missing watched property")
            (states if action=="state" else before)[expected]=state
        else:
            val=yield action
            if isinstance(expected,dict):
                require(val==expected["expected"],f"Step {expected['name']} expected {expected['expected'][:80]!r}, got {val[:100]!r}")
            elif expected=="pages":
                pages=int(val)
                require(1<=pages<=70,"State page overflow")
            elif expected is not None:
                require(val==expected,"Unexpected solo response "+str(val)[:100])


class Driver:
    def __init__(self,req,straight):
        self.solo=straight
        self.states={}
        self.before={}
        self.stream=drive(req,straight,self.states,self.before)
        self.turn=req["first" if straight else "cut"]
        self.sequence=0
        self.done=False

    def __call__(self,event):
        play.command_status(event,self.sequence,self.turn)
        require(not self.done and event["ok"],"Unexpected solo command")
        self.sequence+=1
        try:
            cmd=self.stream.send(event["value"] if self.sequence>1 else None)
        except StopIteration:
            self.done=True
            return b"e\n"
        if isinstance(cmd,int):
            self.turn+=cmd
            return f"a {cmd}\n".encode()
        return b"l "+cmd.encode().hex().encode()+b"\n"


def gameplay(projects):
    import d_project
    paths=[]
    manifest=[]
    for project in projects:
        plan=d_project.manifest(project)
        items=[item for item in plan["actions"] if item["enabled"] and item["action"]=="AddGameplayScripts"]
        require(items and not any(m["mod"]==plan["mod"] for m in manifest),"No enabled scripts or duplicate project")
        for item in items:
            paths.append(project/item["file"])
        manifest.append({**{k:plan[k] for k in ("mod","version","manifest")},
                         "scripts":[i["sha256"] for i in items]})
    return paths,manifest


def differences(states):
    return [{"turn":t,"differences":ds.difference(a,states[1][t])} for t,a in states[0].items()]


def compare(states,before):
    changes=[dict(x,phase="before-actions") for x in differences(before)]+differences(states)
    return sorted(changes,key=lambda x:x["turn"])


def diagnose_changes(changes,cut,states):
    diff=[x for x in changes if x["differences"]]
    keys={x["field"] for row in diff for x in row["differences"]}
    only=bool(diff) and all(x["turn"]==cut for x in diff) and all(
        re.fullmatch(r"player\.\d+\.score",key) for key in keys)
    next_turn={k:states[0][cut+1].get(k) for k in sorted(keys)} if only else {}
    return dict(changes=diff,checkpoint_score_only=only,next_straight=next_turn,
                resume_matches_next=only and all(x["B"] is not None and x["B"]==next_turn[x["field"]]
                                               for row in diff for x in row["differences"]))


def freeze_scripts(scripts, manifests, folder):
    copies=[]
    expected=[s for m in manifests for s in m["scripts"]]
    for index,(file,sha) in enumerate(zip(scripts,expected,strict=True)):
        dest=folder/str(index)
        dest.mkdir()
        lab.copy_checked(file,dest,sha)
        copies.append(dest/file.name)
    return copies


def run(root,archive,after,more,projects=(),*,scenario=None,watch=(),required=()):
    import psutil
    from twin_guard import memory
    from d_lab import sufficient
    if not sufficient(2,*memory()):
        raise MemoryError("Insufficient memory for a single D branch")
    proc=psutil.Process()
    proc.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    proc.cpu_affinity(proc.cpu_affinity()[-2:])
    scripts,manifests=gameplay(projects)
    with tempfile.TemporaryDirectory(dir=play.scratch(1),prefix="llqa-solo-scripts-") as directory:
        source_scripts=scripts
        scripts=freeze_scripts(source_scripts,manifests,Path(directory))
        require(gameplay(projects)==(source_scripts,manifests),"Gameplay scripts changed during staging")
        info=save_archive.verify(archive)
        require(info["schema"]==save_archive.SCHEMA,"Expected single-player preview archive")
        profiles.record(root/"source.json",info)
        first=info["turn"]
        cut=first+after
        req=dict(projects=manifests,first=first,cut=cut,end=cut+more,marker=secrets.token_hex(12),
                 plots=info["receipt"]["width"]*info["receipt"]["height"])
        # Same BOM/newline normalization as core_payload, before either worker starts.
        req["runtime_scripts"]=[hashlib.sha256(f.read_text(encoding="utf-8-sig").encode("utf8")).hexdigest()
                                for f in scripts]
        if scenario is not None:
            raw=scenario.read_bytes()
            req["before_actions"]=True
            req["scenario"]=json.loads(raw.decode("utf-8-sig"))
            require(req["scenario"],"Empty scenario")
            req["scenario_sha256"]=hashlib.sha256(raw).hexdigest()
            (root/"scenario.json").write_bytes(raw)
        import compat_receipt
        req.update(watch=list(watch),required=list(required),compatibility=compat_receipt.capture(),
                   db=compat_receipt.database(archive/"DebugGameplay.sqlite"))
        validate_options(req)
        profiles.record(root/"request.json",req)
        actual=[]
        before=[]
        for name in ("straight","resume"):
            straight=name=="straight"
            place=root/name
            place.mkdir()
            source=archive/save_archive.SAVE
            args=play.parse(["--save",str(source),"--expect-save-sha256",info["files"][0]["sha256"],
                "--expect-turn",str(first),"--snapshot",str(archive),"--interactive","--turns",
                str((after if straight else 0)+more+1),"--probe",str(HERE/"lab_state.lua"),"--info","Buildings"])
            args.gameplay=scripts
            args.scenario_texts=[x["code"] for x in req.get("scenario",[])]
            if not straight:
                args.solo_stream=(root/"checkpoint.xp2",sha,cut)
            driver=Driver(req,straight)
            with tempfile.TemporaryDirectory(dir=play.scratch(1),prefix="llqa-branch-") as tmp:
                base=Path(tmp)
                if straight:
                    (base/"solo.allow").touch(exist_ok=False)
                elif after:
                    (base/"solo-auto.allow").touch(exist_ok=False)
                result=play.trial(args,place,base,broker=driver)
                actual.append(driver.states)
                before.append(driver.before)
                require(driver.done and result["final_turn"]==cut+more,"Incomplete solo branch")
                profiles.record(place/"results.json",result)
                if straight:
                    stream=base/"0"/"checkpoint.xp2"
                    sha=lab.file_sha(stream)
                    lab.copy_checked(stream,root,sha)
        changes=compare(actual,before)
        if any(c["differences"] for c in changes):
            profiles.record(root/"divergence.json",changes)
        require([lab.file_sha(f) for f in scripts]==[s for m in manifests for s in m["scripts"]],
                "Frozen Gameplay input changed during branching")
    require(save_archive.verify(archive)==info,"Archive changed during branching")


def verify(root,*,diagnose=False):
    require(diagnose or not (root/"failure.json").exists(),"Failed solo batch")
    info=read(root,"source")
    req=read(root,"request")
    validate_options(req)
    if "scenario" in req:
        raw=(root/"scenario.json").read_bytes()
        require(hashlib.sha256(raw).hexdigest()==req["scenario_sha256"] and
                json.loads(raw.decode("utf-8-sig"))==req["scenario"],"Scenario source changed")
    sha=lab.file_sha(root/"checkpoint.xp2")
    expected,_=restore(info["receipt"],root/"checkpoint.xp2",sha,req["cut"])
    require(info["turn"]==req["first"] and 1<=req["end"]-req["cut"]<=30,"Invalid interval")
    pids=set()
    states=[]
    before=[]
    peaks=[]
    baseline=None
    snapshots=[]
    native_summary={}
    if req.get("scenario"):
        native_summary.update(scenario_sha256=req["scenario_sha256"],steps=[x["name"] for x in req["scenario"]])
    if req.get("required"):
        native_summary["required_events"]=req["required"]
    if req.get("watch"):
        native_summary["watch"]=req["watch"]
    for name in ("straight","resume"):
        place=root/name
        straight=name=="straight"
        data=read(place,"inputs")
        import compat_receipt
        compat_receipt.verify(req.get("compatibility"),data,req.get("db"))
        result=read(place,"results")
        save=data["save"]
        require(save["sha256"]==info["files"][0]["sha256"] and
                all(data["hashes"][v["name"]]==v["sha256"] for v in info["files"][1:]),"Wrong source inputs")
        if straight:
            require(save["stream_sha256"]==info["receipt"]["stream_sha256"],"Wrong original stream")
        else:
            require(all(save[k]==expected[k] for k in ("stream_sha256","stream_bytes","turn","width","height","dialect")),
                    "Wrong private stream")
        require(data["extensions"]["scripts"]==sum(len(m["scripts"]) for m in req.get("projects",[])),
                "Unexpected number of Gameplay scripts")
        if "runtime_scripts" in req:
            require(req["runtime_scripts"]==[data["extensions"]["hashes"][f"runtime/input{i}.lua"]
                    for i in range(data["extensions"]["scripts"])],"Loaded Gameplay code differs from project")
        identity=data["sources"],data["hashes"],data["extensions"]
        require(baseline is None or baseline==identity,"Host changed across solo branch")
        baseline=identity
        rows=list(play.read_events(place/"worker.log"))
        summary=play.verify(rows,data["counts"],save,data["turns"],extensions=data["extensions"],ended=True)
        d_report.require_events(summary["gameplay"],req.get("required",[]))
        driver=Driver(req,straight)
        for row in rows:
            if row["phase"]=="command":
                driver(row)
        mem=result["memory"]
        require(driver.done and read(place,"process")["exit_code"]==result["exit_code"]==0 and
                result["copies_verified"] and result["save_restored"] and not mem["graphics_or_client_modules"]
                and summary["final_turn"]==req["end"] and all(result[k]==v for k,v in summary.items()),
                "Incomplete solo worker receipts")
        pids.add(mem["pid"])
        peaks.append(mem["sampled_pair_peak_private_mib"])
        states.append(driver.states)
        before.append(driver.before)
    require(len(pids)==2,"Expected a new solo worker")
    if diagnose:
        changes=diagnose_changes(compare(states,before),req["cut"],states)
        history=fmt.scores((root/"checkpoint.xp2").read_bytes(),req["cut"],info["receipt"].get("first_turn",1))
        return dict(diagnostic_only=True,checkpoint=req["cut"],final=req["end"],stream_scores_unmapped=history,**changes)
    if req.get("before_actions"):
        native_summary["before_actions"]=[]
        for t,a in before[0].items():
            diffs=ds.difference(a,before[1][t])
            require(not diffs,f"T{t} before actions differs in {len(diffs)} fields: {str(diffs[:2])[:290]}")
            native_summary["before_actions"].append(dict(turn=t,fields=len(a)))
    checks=[]
    for turn,a in states[0].items():
        b=states[1][turn]
        diffs=ds.difference(a,b)
        require(not diffs,f"T{turn} differs in {len(diffs)} fields: {str(diffs[:2])[:290]}")
        checks.append(dict(turn=turn,fields=len(a)))
    return dict(ok=True,offline=True,**native_summary,**({"scripts":data["extensions"]["scripts"]} if req.get("projects") else {}),first=req["first"],checkpoint=req["cut"],final=req["end"],
                plots=req["plots"],peak_with_controller_mib=peaks,checks=checks,stream_bytes=expected["stream_bytes"],
                database_origin=info["database_origin"],mod_parity_verified=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    choice=p.add_mutually_exclusive_group(required=True)
    choice.add_argument("--archive",type=Path)
    choice.add_argument("--verify",type=Path)
    choice.add_argument("--diagnose",type=Path,help="compare completed branches without accepting the batch")
    p.add_argument("--scenario",type=Path,help="trusted local Lua assertions before saving and after reload")
    p.add_argument("--watch",action="append",default=[])
    p.add_argument("--require-event",action="append",default=[])
    p.add_argument("--project",action="append",type=Path,default=[],help="unconditional InGame Gameplay only, archive DB unchanged")
    p.add_argument("--after",type=int,default=0,choices=range(61))
    p.add_argument("--more",type=int,default=3,choices=range(1,31))
    a=p.parse_args()
    if not a.archive and (a.project or a.scenario or a.watch or a.require_event):
        p.error("Use --project only with --archive")
    if a.diagnose:
        root=a.diagnose.resolve(strict=True)
        if (root/"seal.json").exists():
            require(d_report.seal(root)==read(root,"seal"),"Solo receipts changed")
        print(json.dumps(verify(root,diagnose=True)))
        return
    if a.verify:
        root=a.verify.resolve(strict=True)
        require(d_report.seal(root)==read(root,"seal"),"Solo receipts changed")
        report=verify(root)
        require(read(root,"results")==report,"Solo summary mismatch")
    else:
        root=HERE/"runs"/("solo-"+datetime.datetime.now().strftime("%Y%m%d-%H%M%S-")+secrets.token_hex(3))
        root.mkdir()
        print(root,flush=True)
        try:
            run(root,a.archive.resolve(strict=True),a.after,a.more,[path.resolve(strict=True) for path in a.project],
                scenario=a.scenario,watch=a.watch,required=a.require_event)
            report=verify(root)
            profiles.record(root/"results.json",report)
            profiles.record(root/"seal.json",d_report.seal(root))
        except Exception as e:
            profiles.record(root/"failure.json",dict(verified=False,reason=str(e)[:480]))
            raise
    print(json.dumps(report))


if __name__=="__main__":
    main()
