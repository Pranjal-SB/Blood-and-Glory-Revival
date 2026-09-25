"""Compile and run the Mono.Cecil IL patcher (tools/ilpatch.cs), then check that every
patched assembly is still a real assembly Mono will load.

Mono.Cecil is downloaded from NuGet at a pinned version and checked against a known hash.
The patcher is compiled with the csc.exe that ships with the .NET Framework 4 on Windows,
so no .NET SDK is needed.
"""
import io
import os
import shutil
import struct
import subprocess
import urllib.request
import zipfile

from apk import sha256

CECIL_VERSION = "0.11.5"
CECIL_URL = f"https://www.nuget.org/api/v2/package/Mono.Cecil/{CECIL_VERSION}"
CECIL_MEMBER = "lib/net40/Mono.Cecil.dll"
CECIL_SHA256 = "71c8b01208ab37a5164f5bacd69054899db9fc00f2da87dbd07dc1ee40fc06a8"

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "ilpatch.cs")


def csc():
    path = os.environ.get("CSC") or os.path.join(
        os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319",
        "csc.exe")
    if not os.path.exists(path):
        raise SystemExit(f"csc.exe not found at {path}; set CSC")
    return path


def fetch_cecil(dest):
    if os.path.exists(dest) and sha256(dest) == CECIL_SHA256:
        return
    print(f"== downloading Mono.Cecil {CECIL_VERSION} from NuGet")
    with urllib.request.urlopen(CECIL_URL) as r:
        pkg = zipfile.ZipFile(io.BytesIO(r.read()))
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as f:
        f.write(pkg.read(CECIL_MEMBER))
    if sha256(dest) != CECIL_SHA256:
        os.remove(dest)
        raise SystemExit("Mono.Cecil.dll hash mismatch; refusing to use it")


def build_patcher(work):
    """Compile ilpatch.cs into <work>/ilpatch.exe, next to its Mono.Cecil.dll."""
    os.makedirs(work, exist_ok=True)
    fetch_cecil(os.path.join(work, "Mono.Cecil.dll"))
    exe = os.path.join(work, "ilpatch.exe")
    if os.path.exists(exe) and os.path.getmtime(exe) >= os.path.getmtime(SRC):
        return exe
    print("== compiling IL patcher")
    shutil.copyfile(SRC, os.path.join(work, "ilpatch.cs"))
    # Compile to a temp name and move into place only on success, so a half-written exe is
    # never mistaken for an up-to-date one.
    tmp = exe + ".new"
    r = subprocess.run([csc(), "/nologo", "/target:exe", "/out:" + os.path.basename(tmp),
                        "/r:Mono.Cecil.dll", "ilpatch.cs"], cwd=work, capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(tmp):
        raise SystemExit(f"csc failed:\n{r.stdout}\n{r.stderr}")
    os.replace(tmp, exe)
    return exe


def patch(work, pristine, patched, expected):
    """Patch every assembly in `pristine` into `patched`. `expected` maps file name to the
    sha256 the patched file must have. The output is deterministic, so any difference means
    the patcher, Cecil or the input changed."""
    exe = build_patcher(work)
    print("== patching assemblies")
    shutil.rmtree(patched, ignore_errors=True)
    os.makedirs(patched)
    r = subprocess.run([exe, pristine, patched], capture_output=True, text=True)
    print(r.stdout, end="")
    print(r.stderr, end="")
    if r.returncode != 0:
        raise SystemExit("ilpatch failed; nothing was built")
    verify(pristine, patched)
    for name, want in expected.items():
        got = sha256(os.path.join(patched, name))
        if got != want:
            raise SystemExit(f"{name}: patched sha256 {got}, expected {want}")
    print("   patched assemblies match the known-good hashes")


# ------------------------------------------------------------------ assembly check
#
# An ilspycmd -> ilasm round trip silently produces a netmodule (no Assembly table) and Mono
# refuses to load it. The game then boots with no game code at all, which is very confusing.
# Cecil does not do that, but the check is cheap, so every output is checked anyway.

def _u16(b, o):
    return struct.unpack_from("<H", b, o)[0]


def _u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def inspect(path):
    """Return {'ilonly': bool, 'assembly': bool, 'tables': int} or {'error': str}."""
    b = open(path, "rb").read()
    if b[:2] != b"MZ":
        return {"error": "not MZ"}
    pe = _u32(b, 0x3C)
    if b[pe:pe + 4] != b"PE\0\0":
        return {"error": "not PE"}
    nsec, optsz = _u16(b, pe + 6), _u16(b, pe + 20)
    opt = pe + 24
    dd = opt + (96 if _u16(b, opt) == 0x10B else 112)
    secs = [(_u32(b, o + 12), _u32(b, o + 8), _u32(b, o + 20), _u32(b, o + 16))
            for o in (opt + optsz + i * 40 for i in range(nsec))]

    def off(rva):
        for va, vsz, praw, rsz in secs:
            if va <= rva < va + max(vsz, rsz):
                return praw + (rva - va)
        return None

    cor = off(_u32(b, dd + 14 * 8))
    if cor is None:
        return {"error": "no CLI header"}
    flags = _u32(b, cor + 16)
    md = off(_u32(b, cor + 8))
    if md is None or b[md:md + 4] != b"BSJB":
        return {"error": "no metadata root"}
    p = md + 16 + ((_u32(b, md + 12) + 3) & ~3)
    nstreams = _u16(b, p + 2)
    p += 4
    tabs = None
    for _ in range(nstreams):
        s_off = _u32(b, p)
        p += 8
        end = b.index(b"\0", p)
        if b[p:end] in (b"#~", b"#-"):
            tabs = md + s_off
        p = (end + 1 + 3) & ~3
    if tabs is None:
        return {"error": "no #~ stream"}
    valid = struct.unpack_from("<Q", b, tabs + 8)[0]
    return {"ilonly": bool(flags & 1), "assembly": bool(valid >> 0x20 & 1),
            "tables": bin(valid).count("1")}


def verify(pristine, patched):
    print("== checking patched assemblies")
    names = sorted(n for n in os.listdir(patched) if n.endswith(".dll"))
    if not names:
        raise SystemExit("no patched assemblies produced")
    for n in names:
        info = inspect(os.path.join(patched, n))
        base = inspect(os.path.join(pristine, n))
        ok = info.get("assembly") and info.get("ilonly")
        print(f"   {n:<36} tables={info.get('tables')} (was {base.get('tables')}) "
              f"{'OK' if ok else 'NOT LOADABLE: ' + str(info)}")
        if not ok:
            raise SystemExit("refusing to build with an assembly Mono cannot load")
