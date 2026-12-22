"""Resolve only local Windows installations. No network, credentials or config edits."""
import os
from pathlib import Path
import json
import re
import subprocess
import winreg

HERE=Path(__file__).resolve().parent
CONFIG=HERE/"setup.local.json"
BIN="Base/Binaries/Win64Steam/CivilizationVI.exe"
ENGINE="DLC/Expansion2/Binaries/Win64/GameCore_XP2_FinalRelease.dll"
TITLE="Sid Meier's Civilization VI"
CACHE=Path(os.environ["LOCALAPPDATA"])/"Firaxis Games"/TITLE/"Cache"


def reg(hive,key,name):
    try:
        with winreg.OpenKey(hive,key) as k:
            return Path(winreg.QueryValueEx(k,name)[0])
    except OSError:
        return None


def libraries(steam):
    yield steam
    file=steam/"steamapps/libraryfolders.vdf"
    if file.is_file():
        for folder in re.findall(r'^\s*"path"\s*"([^"]+)"',file.read_text(encoding="utf-8-sig"),re.M):
            p=Path(folder.replace("\\\\","\\"))
            if p.is_absolute() and not p.drive.startswith("\\"):
                yield p


def find_game():
    explicit=os.getenv("CIV6_GAME") or (json.loads(CONFIG.read_bytes())["game"] if CONFIG.exists() else None)
    if explicit:
        path=Path(explicit).expanduser()
        if not path.is_absolute() or path.drive.startswith(chr(92)):
            raise ValueError("Select a local Windows game installation")
        result=path.resolve()
        if result.drive.startswith(chr(92)) or result.is_relative_to(HERE):
            raise ValueError("Select your Steam folder outside this repository")
        return result
    found=reg(winreg.HKEY_LOCAL_MACHINE,r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Steam App 289070","InstallLocation")
    if found and (found/BIN).is_file():
        return found.resolve()
    steam=reg(winreg.HKEY_CURRENT_USER,r"Software\Valve\Steam","SteamPath")
    if steam:
        for lib in libraries(steam):
            root=lib/"steamapps/common"/TITLE
            if (root/BIN).is_file() and (root/ENGINE).is_file():
                return root.resolve()
    return HERE/"missing-install"


GAME=find_game()
EXE=GAME/BIN
XP2=GAME/ENGINE


def versions(parent):
    return sorted((p for p in parent.glob("*") if re.fullmatch(r"\d+(?:\.\d+)+",p.name)),
                  key=lambda p:tuple(map(int,p.name.split("."))),reverse=True)


def toolchain():
    pf=Path(os.environ["ProgramFiles(x86)"])
    vs=pf/"Microsoft Visual Studio"
    where=vs/"Installer/vswhere.exe"
    roots=[]
    if where.is_file():
        selected=subprocess.check_output([str(where),"-products","*","-requires",
                 "Microsoft.VisualStudio.Component.VC.Tools.x86.x64","-property","installationPath","-utf8"],
                 timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        roots.extend(map(Path,selected.decode("utf-8-sig").splitlines()))
    for parent in (vs,Path(os.environ["ProgramFiles"])/"Microsoft Visual Studio"):
        roots.extend(parent.glob("2022/*"))
    kits=reg(winreg.HKEY_LOCAL_MACHINE,r"SOFTWARE\Microsoft\Windows Kits\Installed Roots","KitsRoot10") or pf/"Windows Kits/10"
    for root in roots:
        for vc in versions(root/"VC/Tools/MSVC"):
            compiler=vc/"bin/Hostx64/x64/cl.exe"
            if not compiler.is_file() or not vc.name.startswith("14."):
                continue
            for sdk in versions(kits/"Include"):
                libs=[vc/"lib/x64",*(kits/"Lib"/sdk.name/k/"x64" for k in ("ucrt","um"))]
                inc=[vc/"include",*(sdk/k for k in ("ucrt","um","shared"))]
                if all(p.is_dir() for p in libs+inc) and (sdk/"um/windows.h").is_file():
                    return compiler,inc,libs
    raise RuntimeError("Install MSVC x64 C++ Build Tools and Windows 10/11 SDK")
