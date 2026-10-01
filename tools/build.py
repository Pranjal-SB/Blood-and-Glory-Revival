#!/usr/bin/env python
"""Build a standalone Blood & Glory 1.1.6 APK from the original APKPure XAPK.

    python tools/build.py "path/to/BLOOD & GLORY_1.1.6_APKPure.xapk"

Output: out/blood-and-glory-revival.apk. One file, all game data inside it, no OBB, no network.
See docs/port-notes.md for what each step fixes and why.
"""
import os
import shutil
import struct
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apk      # noqa: E402
import ilpatch  # noqa: E402

ROOT = apk.ROOT
WORK = os.path.join(ROOT, ".build")
OUT = os.path.join(ROOT, "out", "blood-and-glory-revival.apk")
VERSION = "1.0.0"
TARGET_SDK = 23

# The only input this build accepts. Anything else would need its offsets re-checked.
XAPK_SHA256 = "235f9e5fbc3cedd9d735596058c07144d633c629abb0e971ebd11142346a2030"
XAPK_APK = "com.glu.gladiator.apk"
XAPK_OBB = "Android/obb/com.glu.gladiator/main.116.com.glu.gladiator.obb"

LIBS = "lib/armeabi-v7a"
ASSET_LIBS = "assets/libs/armeabi-v7a"
MANAGED = "assets/bin/Data/Managed/"
TEXTREL_LIBS = ["libunity.so", "libgwallet.so", "libngserv.so"]
PATCHED_SHA256 = {
    "Assembly-CSharp.dll": "c7ea8d4327b80e62ad15f7a1a79f9c00a03b545c64c547d859582c485f80bf2a",
    "Assembly-CSharp-firstpass.dll": "75492152a67aea5e128686a058aebeef72795b76104272bfe94a04616384c969",
}

# Unity's BuildInfo object. With _bundlesIncluded = 1 the game loads its asset bundles from
# assets/Bundles/ inside the APK instead of from the OBB. The anchor (length-prefixed "Glu",
# the company name) must sit right after the bool block or the offsets are wrong.
BUILDINFO_ENTRY = "assets/bin/Data/a9e3a5e67873d4995a6255d9b44f3407"
BUNDLES_INCLUDED_OFF = 112
BUILDINFO_ANCHOR_OFF, BUILDINFO_ANCHOR = 120, b"\x03\x00\x00\x00Glu"

# Permissions that only served SDKs which are stubbed out or dead. Kept: INTERNET and
# ACCESS_NETWORK_STATE (Unity itself), VIBRATE and WAKE_LOCK. None of the kept ones prompt.
STRIP_PERMISSIONS = [
    "android.permission.READ_PHONE_STATE",        # Flurry device id
    "android.permission.GET_ACCOUNTS",            # Tapjoy
    "android.permission.ACCESS_COARSE_LOCATION",  # Tapjoy / ad targeting
    "android.permission.ACCESS_WIFI_STATE",       # Tapjoy
    "android.permission.WRITE_EXTERNAL_STORAGE",  # OBB downloader
    "android.permission.RECEIVE_BOOT_COMPLETED",  # push
    "com.android.vending.CHECK_LICENSE",          # LVL
    "com.android.vending.BILLING",                # store
    "com.google.android.c2dm.permission.RECEIVE", # C2DM push
    "com.glu.gladiator.permission.C2D_MESSAGE",   # C2DM push
]


def unpack_xapk(xapk):
    print(f"== checking {os.path.basename(xapk)}")
    got = apk.sha256(xapk)
    if got != XAPK_SHA256:
        raise SystemExit(f"unexpected input file\n  sha256 {got}\n  wanted {XAPK_SHA256}\n"
                         "This build only supports the APKPure 1.1.6 XAPK (see README).")
    src = os.path.join(WORK, "src")
    os.makedirs(src, exist_ok=True)
    out = []
    with zipfile.ZipFile(xapk) as z:
        for member in (XAPK_APK, XAPK_OBB):
            path = os.path.join(src, os.path.basename(member))
            if not os.path.exists(path) or os.path.getsize(path) != z.getinfo(member).file_size:
                with z.open(member) as fi, open(path, "wb") as fo:
                    shutil.copyfileobj(fi, fo)
            out.append(path)
    return out


def patch_assemblies(src_apk):
    pristine = os.path.join(WORK, "dlls_pristine")
    patched = os.path.join(WORK, "dlls_patched")
    shutil.rmtree(pristine, ignore_errors=True)
    os.makedirs(pristine)
    with zipfile.ZipFile(src_apk) as z:
        for n in z.namelist():
            if n.startswith(MANAGED) and n.endswith(".dll"):
                with open(os.path.join(pristine, os.path.basename(n)), "wb") as f:
                    f.write(z.read(n))
    ilpatch.patch(os.path.join(WORK, "ilpatch"), pristine, patched, PATCHED_SHA256)
    return patched


def stage_bundles(obb):
    """The OBB is a ZIP of Unity bundles whose entry names are exactly the filenames the
    bundle table asks for, so each one maps straight to assets/Bundles/<name>."""
    print("== staging bundles from the OBB")
    staging = os.path.join(WORK, "bundles")
    os.makedirs(staging, exist_ok=True)
    with zipfile.ZipFile(obb) as zo:
        names = sorted(zo.namelist())
        for n in names:
            p = os.path.join(staging, n)
            if not os.path.exists(p) or os.path.getsize(p) != zo.getinfo(n).file_size:
                with open(p, "wb") as f:
                    f.write(zo.read(n))
    print(f"   {len(names)} bundles")
    return staging, names


def patch_buildinfo(z):
    bi = bytearray(z.read(BUILDINFO_ENTRY))
    anchor = bytes(bi[BUILDINFO_ANCHOR_OFF:BUILDINFO_ANCHOR_OFF + len(BUILDINFO_ANCHOR)])
    if anchor != BUILDINFO_ANCHOR:
        raise SystemExit("BuildInfo anchor mismatch; refusing to patch blind")
    struct.pack_into("<I", bi, BUNDLES_INCLUDED_OFF, 1)
    path = os.path.join(WORK, "BuildInfo")
    open(path, "wb").write(bi)
    print("== BuildInfo: _bundlesIncluded -> 1")
    return path


def prepare_libs(z):
    """Glu's lib/ holds small dlopen proxies; the real engines sit in assets/libs/. Move the
    real ones into lib/ and apply the DT_TEXTREL fix to every library that needs it."""
    print("== native libraries")
    libdir = os.path.join(WORK, "libs")
    os.makedirs(libdir, exist_ok=True)
    engines = [e for e in z.namelist() if e.startswith(ASSET_LIBS + "/") and e.endswith(".so")]
    if len(engines) != 2:
        raise SystemExit(f"expected 2 engines under {ASSET_LIBS}, got {engines}")
    sources = {os.path.basename(e): e for e in engines}
    for name in TEXTREL_LIBS:
        if name not in sources and f"{LIBS}/{name}" in z.namelist():
            sources[name] = f"{LIBS}/{name}"
    out = {}
    for name, entry in sources.items():
        raw = os.path.join(libdir, "orig-" + name)
        open(raw, "wb").write(z.read(entry))
        dst = os.path.join(libdir, name)
        print(f"   {name:<16} {'; '.join(apk.patch_textrel(raw, dst))}")
        out[name] = dst
    return out, engines


def airship_config(z):
    """Urban Airship's C2DM transport starts a service with an implicit intent, which Android
    5+ rejects on a background thread and the process dies. "helium" is the half of "hybrid"
    that already runs fine, and it is the same length, so this is a same-size edit."""
    entry = "assets/airshipconfig.properties"
    orig = z.read(entry)
    new = orig.replace(b"transport = hybrid", b"transport = helium")
    if new == orig:
        raise SystemExit(f"{entry}: transport line not found")
    path = os.path.join(WORK, "airshipconfig.properties")
    open(path, "wb").write(new)
    print("== Urban Airship transport: hybrid -> helium")
    return entry, path


def main():
    global OUT, TARGET_SDK
    args = apk.parse_args(__doc__, OUT, VERSION)
    OUT, TARGET_SDK = args.out, args.target_sdk
    if args.clean:
        shutil.rmtree(WORK, ignore_errors=True)
    if os.path.exists(OUT):
        os.remove(OUT)
    os.makedirs(WORK, exist_ok=True)

    src_apk, obb = unpack_xapk(args.xapk)
    patched = patch_assemblies(src_apk)
    staging, bundles = stage_bundles(obb)

    z = zipfile.ZipFile(src_apk)
    plan = apk.ZipPlan()
    plan.set[BUILDINFO_ENTRY] = patch_buildinfo(z)
    for name in os.listdir(patched):
        plan.set[MANAGED + name] = os.path.join(patched, name)
    entry, path = airship_config(z)
    plan.set[entry] = path
    libs, engines = prepare_libs(z)
    for name, path in libs.items():
        plan.set[f"{LIBS}/{name}"] = path
    plan.del_.update(engines)
    for n in bundles:
        plan.set[f"assets/Bundles/{n}"] = os.path.join(staging, n)
        plan.comp[f"assets/Bundles/{n}"] = zipfile.ZIP_STORED   # already LZMA inside
    plan.attrs.append(("targetSdkVersion", TARGET_SDK))
    plan.strip += [("uses-permission", "name", p) for p in STRIP_PERMISSIONS]
    plan.strip.append(("permission", "name", "com.glu.gladiator.permission.C2D_MESSAGE"))
    z.close()

    print("== assembling")
    stage = os.path.join(WORK, "stage.apk")
    plan.apply(src_apk, stage)
    apk.align_and_sign(stage, OUT)
    for line in apk.badging(OUT).splitlines():
        if line.startswith(("package:", "sdkVersion", "targetSdkVersion", "native-code")):
            print("   " + line)
    print(f"\n>> {OUT}  ({os.path.getsize(OUT):,} bytes)")
    if args.install:
        apk.install(OUT, args.serial)
    return 0


if __name__ == "__main__":
    sys.exit(main())
