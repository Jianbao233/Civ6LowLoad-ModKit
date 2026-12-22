"""Immutable local D queue submissions. Never execute input supplied as a shell string."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import tempfile

import core_lab
import core_payload
import core_play
import d_project
import d_report
import d_session

QUEUE=d_session.HERE/"runs/d-queue"
JOB=re.compile(r"[0-9]{19}-[0-9a-f]{6}")
TICKET=".djob"


def encode(value):
    return json.dumps(value,sort_keys=True,separators=(",",":")).encode("utf8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def job_id(value):
    if not JOB.fullmatch(value):
        raise ValueError("Expected a D queue job ID")
    return value


def local(path):
    if path.drive.startswith("\\\\") or path.resolve(strict=True)!=path:
        raise ValueError(f"Expected a local path without links: {path}")
    return path


def project_files(a,project):
    """Include inactive actions too. The staging manifest validates all of them."""
    joint=getattr(a,"joint",False)
    plan=d_project.manifest(project,getattr(a,"criterion",()))
    mod,=project.glob("*.modinfo")
    files={mod.name:plan["manifest"]}
    for item in plan["actions"]:
        files[item["file"]]=item["sha256"]
    text=getattr(a,"text",[])
    if text:
        _,loc=d_project.locale(project,text,getattr(a,"language","zh_Hans_CN"))
        files.update(loc["files"])
    return files


def dependencies(a,folder):
    """Only referenced, never copied: large archives, native inputs and the runner."""
    marker=local(folder/"archive.json")
    body=marker.read_bytes()
    d_session.archive(folder)
    if marker.read_bytes()!=body:
        raise ValueError("Archive manifest changed during verification")
    hashes={"archive/archive.json":digest(body)}
    hashes.update({"archive/"+item["name"]:item["sha256"] for item in json.loads(body)["files"]})
    sources=d_report.sources() | core_play.source_hashes()
    hashes.update({"runner/"+k:v for k,v in sources.items()})
    native=core_lab.PINNED | {core_play.ICU:core_play.ICU_SHA,core_payload.CONGRESS:core_payload.CONGRESS_SHA}
    for file,expected in native.items():
        if core_lab.file_sha(file)!=expected:
            raise ValueError(f"Runtime pin mismatch: {file.name}")
        hashes["runtime/"+file.name]=expected
    return hashes


def copy_input(source,target,expected):
    local(source)
    target.parent.mkdir(parents=True,exist_ok=True)
    core_lab.copy_checked(source,target.parent,expected)


def dispatch(ticket,a):
    # A live pre-upgrade supervisor knows these scheduling flags. Its subprocess
    # imports today's runner. An old runner sees a nonexistent mod, never live input.
    result=[a.mode,"--project",str(ticket),"--players",str(a.players),"--cpus",str(a.cpus)]
    return result


@contextmanager
def draft(queue,name,argv,a):
    """Publish by directory rename before posting the .pending message."""
    job_id(name)
    base=queue/"inputs"
    base.mkdir(exist_ok=True)
    local(base)
    dest=base/name
    project=a.project.resolve(strict=True)
    archive=getattr(a,"archive",d_session.DEFAULT).resolve(strict=True)
    scenario=getattr(a,"scenario",None)
    if scenario is not None:
        scenario=scenario.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="staging-",dir=base) as directory:
        stage=local(Path(directory))
        files={}
        inputs=project_files(a,project)
        for rel,sha in inputs.items():
            path=Path(rel)
            if path.anchor or path.drive or ".." in path.parts or ":" in rel:
                raise ValueError("Non-relative project input")
            copy_input(project/path,stage/"project"/path,sha)
            files["project/"+path.as_posix()]=sha
        if getattr(a,"real_map",None):
            raw=local(a.real_map.resolve(strict=True)).read_bytes()
            (stage/"real-map.json").write_bytes(raw)
            files["real-map.json"]=digest(raw)
        if scenario:
            raw=local(scenario).read_bytes()
            (stage/"scenario.json").write_bytes(raw)
            files["scenario.json"]=digest(raw)
        if project_files(a,project)!=inputs or project_files(a,stage/"project")!=inputs:
            raise ValueError("Project changed while freezing")
        options={k:(str(v.resolve()) if isinstance(v,Path) else v) for k,v in vars(a).items()}
        options.pop("cpus",None)
        family=digest(encode(options))
        pins=dependencies(a,archive)
        raw=encode(dict(version=1,argv=argv,archive=str(archive),options=options,files=files,pins=pins))
        (stage/"inputs.json").write_bytes(raw)
        sha=digest(raw)
        ticket=dest/(sha+TICKET)
        request=dict(original=argv,argv=dispatch(ticket,a),frozen=name,sha256=sha,family=family)
        yield request,lambda: stage.rename(dest)


def read_snapshot(queue,name,sha):
    root=local(queue/"inputs"/job_id(name))
    raw=local(root/"inputs.json").read_bytes()
    if digest(raw)!=sha:
        raise ValueError("Frozen D request changed")
    record=json.loads(raw)
    if record["version"]!=1:
        raise ValueError("Unknown D freeze format")
    return root,record


def changed(left,right):
    return [k for k in sorted(set(left)|set(right)) if left.get(k)!=right.get(k)]


def restore_queued(argv):
    """Resolve the scheduler ticket in the executing process, including legacy servers."""
    if len(argv)<3 or argv[1]!="--project" or not argv[2].endswith(TICKET):
        return argv
    from d_lab import parse
    ticket=Path(argv[2])
    if ticket.parent.parent!=QUEUE/"inputs":
        raise ValueError("Invalid D queue ticket location")
    root,snap=read_snapshot(QUEUE,ticket.parent.name,ticket.stem)
    cmd=snap["argv"]+["--project",str(root/"project")]
    if "real-map.json" in snap["files"]:
        cmd+=["--real-map",str(root/"real-map.json")]
    if snap["argv"][0]=="run":
        cmd+=["--archive",snap["archive"]]
        if "scenario.json" in snap["files"]:
            cmd+=["--scenario",str(root/"scenario.json")]
    a=parse(cmd)
    required=dispatch(ticket,a)
    if argv[:len(required)]!=required or len(argv)!=len(required)+2 or argv[-2]!="--cpus" or not 1<=int(argv[-1])<=a.cpus:
        raise ValueError("D queue scheduling envelope changed")
    for key,sha in snap["files"].items():
        if core_lab.file_sha(local(root/key))!=sha:
            raise ValueError(f"Frozen input changed: {key}")
    pins=dependencies(a,Path(snap["archive"]))
    drift=changed(snap["pins"],pins)
    if drift:
        raise ValueError("D queue dependencies changed: "+", ".join(drift[:12]))
    return cmd+argv[-2:]


def compare(queue,name,baseline=None):
    """Compare declared inputs only. Never count historical evidence as a new run."""
    def load(key):
        return json.loads((queue/(job_id(key)+".result")).read_bytes())
    current=load(name)
    request=current["request"]
    if not request.get("frozen"):
        raise ValueError("No frozen inputs for this legacy job")
    if baseline is None:
        for path in sorted(queue.glob("*.result"),reverse=True):
            if path.stem>=name or not JOB.fullmatch(path.stem):
                continue
            prior=load(path.stem)
            if prior["status"]=="passed" and prior["request"].get("family")==request["family"]:
                baseline=path.stem
                break
    if not baseline:
        raise ValueError("No earlier passing job with the same options and input paths")
    previous=load(baseline)
    left=previous["request"]
    if not left.get("frozen"):
        raise ValueError("Legacy jobs cannot identify their original inputs")
    _,old=read_snapshot(queue,left["frozen"],left["sha256"])
    _,new=read_snapshot(queue,request["frozen"],request["sha256"])
    return dict(job=name,baseline=baseline,status=current["status"],prior_status=previous["status"],
                changed={key:changed(old[key],new[key]) for key in ("files","pins","options")})
