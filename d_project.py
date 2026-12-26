"""Trusted project staging on private database copies, never in a live profile."""
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import xml.etree.ElementTree as ET
import zlib

import d_db_cache
import d_session
import profiles


def read_xml(raw):
    if b"<!DOCTYPE" in raw.upper() or b"\0" in raw:
        raise ValueError("Only UTF-8 XML without DOCTYPE")
    return ET.fromstring(raw.decode("utf-8-sig"))


def relative_input(project, rel):
    # Validate syntax before any filesystem lookup, including on Windows.
    parts=rel.split("/")
    if (not rel or "\\" in rel or ":" in rel or any(not part or part in (".","..") or
            part.endswith((" ",".")) or Path(part).is_reserved() for part in parts)):
        raise ValueError("Expected a relative file in the selected project")
    path=project.joinpath(*parts)
    for entry in (path,*path.parents):
        if entry==project:
            break
        if getattr(entry.lstat(),"st_file_attributes",0) & 1024:
            raise ValueError("Linked action inputs are not supported")
    if path.resolve(strict=True)!=path or not path.is_file():
        raise ValueError("Invalid action file")
    return path


def manifest(project,criteria=()):
    project=project.resolve(strict=True)
    modfile,=project.glob("*.modinfo")
    if modfile.resolve()!=modfile:
        raise ValueError("Linked manifest")
    raw=modfile.read_bytes()
    mod=read_xml(raw)
    if mod.tag!="Mod" or not mod.get("id"):
        raise ValueError("Expected a Mod manifest")
    seen=set()
    actions=[]
    for action in mod.findall("InGameActions/*"):
        if action.tag not in ("UpdateDatabase","AddGameplayScripts"):
            continue
        name=action.attrib["id"]
        condition=action.get("criteria")
        if condition:
            seen.add(condition)
        enabled=not condition or condition in criteria
        order=int(action.findtext("Properties/LoadOrder","0"))
        if enabled and (not action.findall("File") or action.findall(".//File")!=action.findall("File")):
            raise ValueError("Expected direct action files")
        for f in action.findall("File"):
            rel=f.text.strip().replace("\\","/")
            path=relative_input(project,rel)
            if not 0<path.stat().st_size<=8*1024**2:
                raise ValueError("Invalid action file size")
            actions.append(dict(name=name,action=action.tag,order=order,criteria=condition,
                                enabled=enabled,file=rel,sha256=d_session.core_play.file_sha(path)))
    if not any(row["enabled"] for row in actions):
        raise ValueError("No active Gameplay or database action")
    if set(criteria)-seen:
        raise ValueError("Unknown criterion")
    return dict(mod=mod.get("id"),version=mod.get("version"),manifest=hashlib.sha256(raw).hexdigest(),
                actions=sorted(actions,key=lambda a:a["order"]))


def make_hash(value):
    n=zlib.crc32(value.encode("utf8")) ^ 0xffffffff
    return n if n<2**31 else n-2**32


def ident(key):
    if not re.fullmatch("[a-zA-Z_][a-zA-Z_0-9]*",key):
        raise ValueError("Invalid column or table")
    return '"'+key+'"'


def attributes(node):
    if len(node) or not node.attrib:
        raise ValueError("Expected a nonempty attribute list")
    return {ident(k):{"true":1,"false":0}.get(v.lower(),v) for k,v in node.attrib.items()}


def xml_rows(db,raw):
    doc=read_xml(raw)
    if doc.tag not in ("GameInfo","GameData"):
        raise ValueError("Only Gameplay database XML")
    for table in doc:
        target=ident(table.tag)
        for el in table:
            if el.tag in ("Row","Replace"):
                row=attributes(el)
                verb="INSERT" if el.tag=="Row" else "INSERT OR REPLACE"
                db.execute(f"{verb} INTO {target} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
                           tuple(row.values()))
            elif el.tag=="Update" and len(el)==2 and el.find("Set") is not None and el.find("Where") is not None:
                values=attributes(el.find("Set"))
                keys=attributes(el.find("Where"))
                sets=",".join(k+"=?" for k in values)
                where=" AND ".join(k+"=?" for k in keys)
                db.execute(f"UPDATE {target} SET {sets} WHERE {where}",(*values.values(),*keys.values()))
            else:
                raise ValueError(f"Unsupported XML action {el.tag}")


def apply(db,files):
    # Only trusted local mods. Forbid access outside this disposable main DB.
    denied={sqlite3.SQLITE_ATTACH,sqlite3.SQLITE_DETACH,sqlite3.SQLITE_PRAGMA,
            sqlite3.SQLITE_CREATE_VTABLE,sqlite3.SQLITE_DROP_VTABLE}
    db.create_function("Make_Hash",1,make_hash,deterministic=True)
    db.set_authorizer(lambda op,*_: sqlite3.SQLITE_DENY if op in denied else sqlite3.SQLITE_OK)
    counts={}
    try:
        for path,raw in files:
            before=db.total_changes
            if path.lower().endswith(".xml"):
                xml_rows(db,raw)
            elif path.lower().endswith(".sql"):
                db.executescript(raw.decode("utf-8-sig"))
            else:
                raise ValueError("Unsupported database action")
            counts[path]=db.total_changes-before
        db.commit()
    finally:
        db.set_authorizer(None)
    if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:
        raise ValueError("Bad overlay database")
    return counts


def _stage_gameplay(plan,updates,folder,data):
    target=data/d_db_cache.DB
    def build():
        d_db_cache.copy_verified(folder/target.name,target,plan["source"][target.name])
        with closing(sqlite3.connect(target)) as db:
            changes=apply(db,updates)
        return changes

    plan["changes"],plan["db_cache"]=d_db_cache.materialize(plan,updates,target,build)


@contextmanager
def stage(project,folder,output,seats,criteria=(),snapshot_only=False):
    project=project.resolve(strict=True)
    original=(folder/"archive.json").read_bytes()
    d_session.archive(folder)
    if (folder/"archive.json").read_bytes()!=original:
        raise ValueError("Archive changed while verifying")
    plan=manifest(project,criteria)
    with tempfile.TemporaryDirectory(dir=d_session.scratch(seats),prefix="llqa-overlay-") as temp:
        base=Path(temp)
        data=base/"archive"
        data.mkdir()
        manifest_data=json.loads(original)
        files=manifest_data["files"]
        plan["source"]={e["name"]:e["sha256"] for e in files}
        scripts=[]
        updates=[]
        for row in plan["actions"]:
            if not row["enabled"]:
                continue
            rel=row["file"]
            raw=(project/rel).read_bytes()
            if hashlib.sha256(raw).hexdigest()!=row["sha256"]:
                raise ValueError("Project changed while staging")
            if row["action"]=="AddGameplayScripts":
                path=base/f"script{len(scripts)}"/Path(rel).name
                path.parent.mkdir()
                path.write_bytes(raw)
                scripts.append(path)
            elif not snapshot_only:
                updates.append((rel,raw))
        plan["snapshot_only"]=snapshot_only
        plan["context"]="InGame Gameplay only; explicit criteria; no front-end, assets, localization or UI"
        for name,sha in plan["source"].items():
            if name==d_db_cache.DB and updates:
                _stage_gameplay(plan,updates,folder,data)
            else:
                d_db_cache.copy_verified(folder/name,data/name,sha)
        for e in files:
            if e["name"]=="DebugGameplay.sqlite":
                e.update(sha256=d_session.core_play.file_sha(data/e["name"]),bytes=(data/e["name"]).stat().st_size)
                plan["gameplay_db"]=e["sha256"]
        profiles.record(data/"archive.json",manifest_data)
        if (output/"session.json").is_file():
            import compat_receipt
            meta=json.loads((output/"session.json").read_bytes())
            if "compatibility" in meta:
                plan["db"]=compat_receipt.database(data/d_db_cache.DB,folder/d_db_cache.DB,meta.get("real_map"))
        profiles.record(output/"project.json",plan)
        try:
            yield data,scripts,plan
        finally:
            current=manifest(project,criteria)
            if current["manifest"]!=plan["manifest"] or current["actions"]!=plan["actions"]:
                raise ValueError("Project changed during the test")
            if (folder/"archive.json").read_bytes()!=original:
                raise ValueError("Archive manifest changed during the test")
            d_session.archive(folder)


def locale(project,ids,language="zh_Hans_CN"):
    """Read explicit InGame text actions into a private in-memory table."""
    from core_info import _literal
    project=project.resolve(strict=True)
    manifest_file,=project.glob("*.modinfo")
    if manifest_file.resolve()!=manifest_file:
        raise ValueError("Linked manifest")
    doc=read_xml(manifest_file.read_bytes())
    files={}
    wanted=set(ids)
    for action in doc.findall("InGameActions/UpdateText"):
        name=action.get("id")
        if name not in wanted:
            continue
        wanted.remove(name)
        for item in action.findall("File"):
            rel=item.text.strip().replace("\\","/")
            path=relative_input(project,rel)
            if path.stat().st_size>8*1024**2 or rel in files:
                raise ValueError("Invalid text input")
            files[rel]=path.read_bytes()
    if wanted or not files:
        raise ValueError("Missing InGame text action")
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE LocalizedText(Tag TEXT,Language TEXT,Text TEXT,PRIMARY KEY(Tag,Language))")
        apply(db,files.items())
        rows=dict(db.execute("SELECT Tag,Text FROM LocalizedText WHERE Language=? ORDER BY Tag",(language,)))
    if not rows:
        raise ValueError("No localized text for requested language")
    entries=",".join("["+_literal(k)+"]="+_literal(v) for k,v in rows.items())
    # Avoid silent incorrect display or fallback when a format argument is supplied.
    return ("do local texts={"+entries+"}\nLocale={Lookup=function(k,...) "
            "assert(select('#',...)==0 and texts[k], 'Unsupported locale key or format: '..tostring(k)); "
            "return texts[k] end} end\n",
            dict(language=language,rows=len(rows),files={k:hashlib.sha256(v).hexdigest() for k,v in files.items()}))
