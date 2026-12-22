"""Run pinned XP2 factory / database experiments in disposable x64 workers.

Only use offline Debug*.sqlite snapshots and archived .Civ6Save files.
Save preflight maps the stream read-only. It does not restore a game.
"""
import argparse
from contextlib import closing
import datetime
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid

import psutil
if __package__:
    from .installation import EXE, XP2
    from .core_lab_save import read_save
    from .profiles import record, sha
else:
    from installation import EXE, XP2
    from core_lab_save import read_save
    from profiles import record, sha

HERE=Path(__file__).resolve().parent
PINNED={
    XP2: "4de40abf7c739f53c1f3f825863ace84dc220e5a42d87620e56fceaf3fbd4dc8",
    EXE.parent/"DatabaseDLL_FinalRelease.dll": "ee8cf0a3aae8a10c8fdcdd65f799f753a4de5bb2e34334a47cf5ba5118abded0",
    EXE.parent/"Localization_FinalRelease.dll": "d71bca9a9281a99d5735e091bdf16a74f5b8ae41dc9c232ec35563e2075a91e7",
    EXE.parent/"HavokScript_FinalRelease.dll": "2504cf1f249107594b579b04405a3315483fb0b09dbef90c55c3f44744af0494",
}
TABLES={"DebugConfiguration.sqlite":["Players"], "DebugGameplay.sqlite":["Units","Leaders","Technologies"]}
GUID="347ab2c4-678f-4ae1-bcc5-211fb7a53ab2"
GRAPHICS={"dxgi.dll","d3d9.dll","d3d10.dll","d3d11.dll","d3d12.dll","opengl32.dll","vulkan-1.dll"}
HOSTED={"steam_api64.dll","steamclient64.dll","civilizationvi.exe","civilizationvi_dx12.exe"}


def build(folder, sample=False):
    from installation import toolchain
    compiler,includes,libs=toolchain()
    source,output=("core_sample.cpp","core_extension.dll") if sample else ("core_lab.cpp","core_lab.exe")
    cmd=[str(compiler),"/nologo","/std:c++17","/utf-8","/O2","/MT","/EHsc","/W4","/Brepro",
         *("/I"+str(p) for p in includes),*(["/LD"] if sample else []),str(HERE/source),"/Fe:"+output,
         "/link","/INCREMENTAL:NO","kernel32.lib","psapi.lib","ole32.lib",*("/LIBPATH:"+str(p) for p in libs)]
    if __package__:
        from . import d_cache
    else:
        import d_cache

    def compile_msvc():
        result=subprocess.run(cmd,cwd=folder,timeout=60,creationflags=subprocess.CREATE_NO_WINDOW,
                              stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        if result.returncode:
            raise RuntimeError(result.stdout.decode("mbcs",errors="replace")[-1500:])

    return d_cache.build(folder/output, lambda: d_cache.fingerprint(cmd, folder, libs), compile_msvc)


def file_sha(path):
    """Bound the scratch space used to verify the runtimes and archive files."""
    digest=hashlib.sha256()
    with path.open("rb") as data:
        for block in iter(lambda: data.read(256*1024),b""):
            digest.update(block)
    return digest.hexdigest()


def copy_checked(src,folder,digest):
    if src.is_symlink() or not src.is_file() or file_sha(src)!=digest:
        raise ValueError(f"Unsupported or missing input {src.name}")
    dest=folder/src.name
    if dest.exists():
        raise ValueError("Expected fresh destination")
    shutil.copyfile(src,dest)
    if file_sha(dest)!=digest:
        raise ValueError(f"Changed input {src.name}")


def snapshot(directory):
    if not directory:
        return {},{}
    path=directory.resolve(strict=True)
    if path.is_relative_to(Path(os.environ["LOCALAPPDATA"])/"Firaxis Games") or path.is_relative_to(EXE.parents[3]):
        raise ValueError("Use an offline snapshot, not live files")
    hashes,values={},{}
    for name,table_names in TABLES.items():
        src=path/name
        if (src.is_symlink() or not src.is_file() or src.resolve().parent!=path
                or any(Path(str(src)+s).exists() for s in ("-wal","-shm","-journal"))):
            raise ValueError(f"Missing or unsealed snapshot {name}")
        hashes[src]=file_sha(src)
        with closing(sqlite3.connect(src.as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:
                raise ValueError("Invalid SQLite snapshot")
            for table in table_names:
                count=db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                if not count:
                    raise ValueError(f"No records in {table}")
                values[table.lower()]=count
    return hashes,values


def measure(proc,folder):
    p=psutil.Process(proc.pid)
    paths={Path(m.path) for m in p.memory_maps() if m.path}
    if any(folder/f.name not in paths for f in PINNED):
        raise RuntimeError("Worker did not load the four pinned private copies")
    unexpected=sorted({f.name.lower() for f in paths} & (GRAPHICS|HOSTED))
    if unexpected:
        raise RuntimeError(f"Unexpected engine modules {unexpected}")
    mem=p.memory_info()
    return dict(pid=p.pid,private_mib=round(mem.private/1048576,2),working_mib=round(mem.rss/1048576,2),
                peak_private_mib=round(mem.peak_pagefile/1048576,2),graphics_or_client_modules=unexpected)
