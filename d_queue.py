"""Concurrent, per-checkout queue for trusted D tasks. No HTTP or shell commands."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import msvcrt
import os
import secrets
import subprocess
import sys
import time

import psutil
import d_lab
import d_freeze
from d_session import HERE
from twin_guard import memory

QUEUE=HERE/"runs"/"d-queue"
PROFILES={"play":1,"gaming":2,"work":4,"night":8}


def put(path,obj):
    temp=path.with_suffix("."+secrets.token_hex(5)+".tmp")
    temp.write_text(json.dumps(obj),encoding="utf8")
    for attempt in range(10):
        try:
            os.replace(temp,path)
            return
        except PermissionError:
            if attempt==9:
                raise
            time.sleep(.02)


def get(path):
    return json.loads(path.read_bytes()) if path.exists() else {}


def live():
    state=get(QUEUE/"server.json")
    try:
        if state.get("active") and psutil.Process(state["pid"]).create_time()==state["created"]:
            return state
    except psutil.NoSuchProcess:
        pass
    return {}


@contextmanager
def lock(name="owner.lock",mode=msvcrt.LK_NBLCK):
    with (QUEUE/name).open("a+b") as f:
        f.seek(0)
        msvcrt.locking(f.fileno(),mode,1)
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)


def validate(argv):
    if not argv or argv[0]!="run":
        raise ValueError("Only run is queueable")
    return d_lab.parse(argv)


def reserve(players):
    available,headroom=memory()
    return d_lab.sufficient(players,available,headroom)


def slots(cpus,limit):
    """Partition the service's existing processor set, never widen it."""
    n=min(limit,len(cpus))
    if n<1:
        raise ValueError("No processors for D")
    return [cpus[i::n] for i in range(n)]


def admit(players,available,headroom,reserved,retail=False):
    # The physical clients have their own emergency guard. Do not spend its floor.
    ram,commit=(1400,8448) if retail else (1024,1536)
    needed=d_lab.estimate(players)+reserved
    return available>=ram+needed and headroom>=commit+needed


def processors(allowed,count,pinned):
    free=[cpu for cpu in allowed if cpu not in pinned]
    return (free if len(free)>=count else allowed)[-count:]


def retail_pins(allowed):
    pinned=set()
    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").lower() in ("civilizationvi.exe","civilizationvi_dx12.exe"):
            try:
                group=p.cpu_affinity()
                if len(group)<len(allowed):
                    pinned.update(group)
            except (psutil.AccessDenied,psutil.NoSuchProcess):
                continue
    return pinned


def retail_active():
    return any((p.info["name"] or "").lower() in ("civilizationvi.exe","civilizationvi_dx12.exe")
               for p in psutil.process_iter(["name"]))


def work(path,job,profile,cpus):
    result=dict(status="failed",request=job,started=time.time(),profile=profile,cpus=cpus)
    try:
        cmd=[sys.executable,"-B","-X","utf8",str(HERE/"d_lab.py"),*job["argv"],
             "--cpus",str(len(cpus))]
        env=dict(os.environ,LLQA_CPU_SET=",".join(map(str,cpus)))
        with path.with_suffix(".log").open("xb") as log:
            ret=subprocess.run(cmd,cwd=HERE,stdout=log,stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL,env=env,timeout=600,creationflags=subprocess.CREATE_NO_WINDOW)
        result["exit_code"]=ret.returncode
        if ret.returncode==0:
            result["status"]="passed"
    except Exception as exc:
        result["error"]=str(exc)
    result["ended"]=time.time()
    put(path.with_suffix(".result"),result)
    path.unlink()


def serve(profile,jobs=None):
    with lock():
        me=psutil.Process()
        allowed=me.cpu_affinity()
        me.cpu_affinity(processors(allowed,PROFILES[profile],retail_pins(allowed)))
        me.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        groups=slots(me.cpu_affinity(),jobs or (4 if profile=="night" else 2))
        state=dict(pid=me.pid,created=me.create_time(),active=True,profile=profile,
                   cpus=me.cpu_affinity(),slots=groups)
        file=QUEUE/"server.json"
        stop=QUEUE/"stop.json"
        for path in QUEUE.glob("*.running"):
            if not path.with_suffix(".result").exists():
                put(path.with_suffix(".result"),dict(status="interrupted",request=get(path)))
            path.unlink()
        active={}
        last=None
        try:
            with ThreadPoolExecutor(len(groups)) as pool:
                while True:
                    for idx,(future,item) in list(active.items()):
                        if future.done():
                            future.result()
                            del active[idx]
                    draining=get(stop).get("created")==state["created"]
                    if draining and not active:
                        break
                    waiting=[]
                    # Keep capacity for a large request after 90s of smaller jobs passing it.
                    for path in ([] if draining else sorted(QUEUE.glob("*.pending"))):
                        if len(active)>=len(groups):
                            break
                        job=get(path)
                        args=validate(job["argv"])
                        reserved=sum(item["reserved_mib"] for _,item in active.values())
                        if not admit(d_lab.slots(args),*memory(),reserved,profile=="play" or retail_active()):
                            waiting.append(path.stem)
                            if time.time()-path.stat().st_mtime>90:
                                break
                            continue
                        idx=next(i for i in range(len(groups)) if i not in active)
                        cpus=groups[idx][:args.cpus]
                        running=path.with_suffix(".running")
                        path.rename(running)
                        item=dict(id=path.stem,cpus=cpus,players=args.players,reserved_mib=d_lab.estimate(d_lab.slots(args)))
                        active[idx]=pool.submit(work,running,job,profile,cpus),item
                    current=dict(state,running=[item for _,item in active.values()],waiting=waiting,draining=draining)
                    if last!=current:
                        put(file,current)
                        last=current
                    time.sleep(.5)
        finally:
            put(file,dict(state,active=False))


def next_id():
    return str(time.time_ns())+"-"+secrets.token_hex(3)


def submit(argv,coalesce=False):
    parsed=validate(argv)
    if parsed.mode=="run":
        d_lab.scenario(parsed)
    name=next_id()
    with d_freeze.draft(QUEUE,name,argv,parsed) as (request,publish):
        request["coalesce"]=coalesce
        with lock("submit.lock",msvcrt.LK_LOCK):
            if coalesce:
                for pattern in ("*.pending","*.running"):
                    for path in sorted(QUEUE.glob(pattern)):
                        try:
                            other=get(path)
                        except FileNotFoundError:  # claimed by the supervisor
                            continue
                        if (other.get("coalesce") and other.get("sha256")==request["sha256"]
                                and not path.with_suffix(".result").exists()):
                            return path.stem
            publish()
            request["submitted"]=time.time()
            put(QUEUE/(name+".pending"),request)
    return name


def replay(source):
    result=get(QUEUE/(d_freeze.job_id(source)+".result"))
    original=result.get("request",{})
    if not original.get("frozen"):
        raise ValueError("No frozen inputs for this task")
    _,snapshot=d_freeze.read_snapshot(QUEUE,original["frozen"],original["sha256"])
    if original["original"]!=snapshot["argv"]:
        raise ValueError("Original command mismatch")
    name=next_id()
    ticket=QUEUE/"inputs"/original["frozen"]/(original["sha256"]+d_freeze.TICKET)
    request=dict(original,replay_of=source,coalesce=False,submitted=time.time(),
                 argv=d_freeze.dispatch(ticket,validate(snapshot["argv"])))
    put(QUEUE/(name+".pending"),request)
    return name


def wait(name):
    file=QUEUE/(name+".result")
    while not file.exists():
        if not live():
            raise RuntimeError("Queue stopped. Check job "+name+" before submitting again")
        time.sleep(.5)
    result=get(file)
    print(json.dumps(result),flush=True)
    log=QUEUE/(name+".log")
    if log.exists():
        print(log.read_text(encoding="utf8",errors="replace"),end="")
    raise SystemExit(0 if result["status"]=="passed" else 1)


def main(argv):
    QUEUE.mkdir(exist_ok=True,parents=True)
    if argv[:1]==["diff"] and len(argv) in (2,3):
        print(json.dumps(d_freeze.compare(QUEUE,*argv[1:])))
        return
    if argv[:1] in (["submit"],["run"],["replay"]):
        coalesce=argv[1:2]==["--coalesce"]
        arguments=argv[2:] if coalesce else argv[1:]
        if argv[0]=="replay":
            if len(argv)!=2:
                raise ValueError("Expected replay JOB_ID")
            d_freeze.job_id(argv[1])
        else:
            validate(arguments)
        if argv[0]!="submit":
            if not live():
                main(["start"])
            if live().get("draining"):
                raise RuntimeError("Queue is draining")
        name=replay(argv[1]) if argv[0]=="replay" else submit(arguments,coalesce)
        print(name,flush=True)
        if argv[0]!="submit":
            wait(name)
        return
    parser=argparse.ArgumentParser(description=__doc__,epilog=
        "run|submit [--coalesce] run ...; replay JOB_ID; diff JOB_ID [BASELINE_ID]")
    parser.add_argument("op",choices=["start","serve","status","stop"])
    parser.add_argument("--profile",choices=PROFILES,default="gaming")
    parser.add_argument("--jobs",type=int,choices=range(1,9))
    a=parser.parse_args(argv)
    if a.op=="serve":
        return serve(a.profile,a.jobs)
    if a.op=="start" and a.profile=="play" and (current:=live()) and current.get("profile")!="play":
        raise RuntimeError("Another profile is already active. It has not been changed.")
    if a.op=="start" and not live():
        with (QUEUE/"service.log").open("ab") as log:
            proc=subprocess.Popen([sys.executable,"-B","-X","utf8",__file__,"serve","--profile",a.profile,
                               *(["--jobs",str(a.jobs)] if a.jobs else [])],
                    cwd=HERE,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW|subprocess.CREATE_NEW_PROCESS_GROUP)
        for _ in range(100):
            if live():
                break
            time.sleep(.1)
        if not live():
            raise RuntimeError("Queue did not start; see service.log")
    if a.op=="stop" and (state:=live()):
        put(QUEUE/"stop.json",dict(created=state["created"]))
        print("Stop after active jobs; pending jobs retained.")
    print(json.dumps(dict(server=live(),pending=sorted(x.stem for x in QUEUE.glob("*.pending")),
                     recent={p.stem:get(p)["status"] for p in sorted(QUEUE.glob("*.result"))[-10:]})))


if __name__=="__main__":
    main(sys.argv[1:])
