"""APK plumbing shared by the build: ZIP-level repack, binary AXML edits, the DT_TEXTREL fix,
Android build-tools lookup and signing.

Everything is edited in place at the byte level. Nothing goes through apktool's decode/rebuild,
because that round trip is lossy (it regenerates resources.arsc and the dex). See
docs/why-not-apktool.md in the Legend repo for the measurements.
"""
import argparse
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import zipfile

DT_INT_DEC, DT_INT_HEX, DT_STRING, DT_BOOLEAN = 0x10, 0x11, 0x03, 0x12
CT_START_ELEMENT, CT_END_ELEMENT = 0x0102, 0x0103
FIXED_DATE = (2026, 1, 1, 0, 0, 0)

# Throwaway local signing key. The output is a personal build, never a release artifact, so
# the password is not a secret. Override with --keystore/--ks-pass/--ks-alias or the
# KEYSTORE / KS_PASS / KS_ALIAS environment variables.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEYSTORE = os.environ.get("KEYSTORE", os.path.join(ROOT, "keys", "local.keystore"))
KS_PASS = os.environ.get("KS_PASS", "revival")
KS_ALIAS = os.environ.get("KS_ALIAS", "revival")


def run(cmd, **kw):
    printable = " ".join(f'"{c}"' if " " in str(c) else str(c) for c in cmd)
    print(f"  $ {printable}")
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        print(f"  !! rc={r.returncode}")
        for s in (r.stdout, r.stderr):
            if s:
                print("  " + s.strip()[:2000])
        raise SystemExit(r.returncode)
    return r


def sha256(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


# ------------------------------------------------------------------ command line
def parse_args(doc, default_out, version):
    """The command line shared by both games' build.py. Signing and tool options are applied
    here, so the rest of the build just reads the module globals."""
    global KEYSTORE, KS_PASS, KS_ALIAS
    p = argparse.ArgumentParser(description=doc.strip().splitlines()[0],
                                epilog="See README.md for the exact input file this accepts.")
    p.add_argument("inputs", nargs="*", metavar="FILE",
                   help="the original .xapk, or its .apk and .obb")
    p.add_argument("--check", action="store_true",
                   help="check the tools (and FILE, if given), then exit without building")
    p.add_argument("-o", "--out", default=default_out, help="output APK (default: %(default)s)")
    p.add_argument("--target-sdk", type=int, default=23,
                   help="targetSdkVersion to write (default: 23, the tested value)")
    p.add_argument("--keystore", default=KEYSTORE, help="signing keystore, created if missing")
    p.add_argument("--ks-pass", default=KS_PASS, help="keystore and key password")
    p.add_argument("--ks-alias", default=KS_ALIAS, help="key alias")
    p.add_argument("--build-tools", help="Android build-tools directory "
                   "(default: newest under ANDROID_HOME)")
    p.add_argument("--clean", action="store_true", help="delete the .build cache first")
    p.add_argument("--install", action="store_true", help="adb install -r the result")
    p.add_argument("-s", "--serial", help="adb device serial for --install")
    p.add_argument("--version", action="version", version=f"%(prog)s {version}")
    args = p.parse_args()
    if not args.inputs and not args.check:
        p.error("give the .xapk, or the .apk and the .obb")
    KEYSTORE, KS_PASS, KS_ALIAS = os.path.abspath(args.keystore), args.ks_pass, args.ks_alias
    if args.build_tools:
        os.environ["SDK_BT"] = args.build_tools
    args.out = os.path.abspath(args.out)
    args.inputs = [os.path.abspath(i) for i in args.inputs]
    if args.target_sdk != 23:
        print(f"!! targetSdkVersion {args.target_sdk} has not been tested; 23 is.")
    return args


# ------------------------------------------------------------------ input
def resolve_input(inputs, work, apk_sha, obb_sha):
    """Return (apk, obb) from an .xapk or a loose .apk + .obb. Only the two inner files
    matter, so they're what gets hash-checked, whichever site they came from."""
    if len(inputs) == 1:
        apk_path, obb_path = _unpack_xapk(inputs[0], os.path.join(work, "src"))
    elif len(inputs) == 2:
        by_ext = {os.path.splitext(i)[1].lower(): i for i in inputs}
        if set(by_ext) != {".apk", ".obb"}:
            raise SystemExit("with two files, give one .apk and one .obb")
        apk_path, obb_path = by_ext[".apk"], by_ext[".obb"]
    else:
        raise SystemExit("give the .xapk, or the .apk and the .obb")
    for path, want in ((apk_path, apk_sha), (obb_path, obb_sha)):
        print(f"== checking {os.path.basename(path)}")
        got = sha256(path)
        if got != want:
            raise SystemExit(f"unexpected file: {path}\n  sha256 {got}\n  wanted {want}\n"
                             "See README.md for the release this build needs.")
    return apk_path, obb_path


def _unpack_xapk(xapk, dest):
    with zipfile.ZipFile(xapk) as z:
        out = []
        for ext in (".apk", ".obb"):
            found = [n for n in z.namelist() if n.lower().endswith(ext)]
            if len(found) != 1:
                raise SystemExit(f"{os.path.basename(xapk)}: expected one {ext} inside, "
                                 f"found {found}")
            path = os.path.join(dest, os.path.basename(found[0]))
            if not os.path.exists(path) or os.path.getsize(path) != z.getinfo(found[0]).file_size:
                os.makedirs(dest, exist_ok=True)
                with z.open(found[0]) as fi, open(path, "wb") as fo:
                    shutil.copyfileobj(fi, fo)
            out.append(path)
    return out


# ------------------------------------------------------------------ --check
def check(inputs, apk_sha, obb_sha, extra=()):
    """Report every prerequisite at once instead of failing on the first one mid-build.
    `extra` is (name, fn, hint) for game-specific needs. Returns the exit code."""
    import ilpatch
    import urllib.request

    def python():
        if sys.version_info < (3, 8):
            raise SystemExit(f"found {sys.version.split()[0]}")
        return sys.version.split()[0]

    def cecil():
        cached = os.path.join(ROOT, ".build", "ilpatch", "Mono.Cecil.dll")
        if os.path.exists(cached) and sha256(cached) == ilpatch.CECIL_SHA256:
            return "cached"
        urllib.request.urlopen(urllib.request.Request(ilpatch.CECIL_URL, method="HEAD"), timeout=10)
        return "not cached yet, nuget.org reachable"

    probes = [
        ("Python 3.8+", python, "https://www.python.org/downloads/"),
        ("csc.exe (.NET Framework 4)", ilpatch.csc,
         "part of Windows 10/11. Set CSC if it lives somewhere else"),
        ("Mono.Cecil", cecil, "the first build downloads it from nuget.org"),
        ("apksigner", lambda: build_tool("apksigner"),
         "install Android build-tools (Android Studio, or sdkmanager \"build-tools;35.0.0\"), "
         "then set ANDROID_HOME or pass --build-tools"),
        ("Java", _java, "install a JDK 17+ (e.g. https://adoptium.net) and put it on PATH"),
        *extra,
    ]
    if inputs:
        probes.append(("game files", lambda: resolve_input(
            inputs, os.path.join(ROOT, ".build"), apk_sha, obb_sha) and "match", ""))

    failed = 0
    print("== checking prerequisites")
    for name, fn, hint in probes:
        try:
            print(f"   ok       {name}: {fn()}")
        except (SystemExit, Exception) as e:
            failed += 1
            print(f"   MISSING  {name}: {e}" + (f"\n            {hint}" if hint else ""))
    print("\nready to build" if not failed else f"\n{failed} problem(s)")
    return 1 if failed else 0


def _java():
    java = shutil.which("java")
    if not java and os.environ.get("JAVA_HOME"):
        exe = "java.exe" if os.name == "nt" else "java"
        java = os.path.join(os.environ["JAVA_HOME"], "bin", exe)
    if not java or not os.path.exists(java):
        raise SystemExit("java not on PATH and JAVA_HOME not set")
    return java


def install(apk_path, serial=None):
    adb = shutil.which("adb") or os.path.join(_sdk_root(), "platform-tools", "adb")
    cmd = [adb] + (["-s", serial] if serial else []) + ["install", "-r", apk_path]
    print("== installing")
    print(run(cmd).stdout.strip())


# ------------------------------------------------------------------ tools
def _version_key(v):
    return [int(x) if x.isdigit() else -1 for x in re.split(r"[.\-]", v)]


def _sdk_root():
    return (os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
            or os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk"))


def build_tool(name):
    """Path to an Android build-tools binary. SDK_BT wins, then ANDROID_HOME /
    ANDROID_SDK_ROOT, then Android Studio's default install location. Newest version is used."""
    bt = os.environ.get("SDK_BT")
    if not bt:
        sdk = _sdk_root()
        versions = os.path.join(sdk, "build-tools")
        if not os.path.isdir(versions):
            raise SystemExit(f"Android build-tools not found under {sdk}. "
                             "Set ANDROID_HOME or SDK_BT.")
        bt = os.path.join(versions, max(os.listdir(versions), key=_version_key))
    ext = {"apksigner": ".bat"}.get(name, ".exe") if os.name == "nt" else ""
    path = os.path.join(bt, name + ext)
    if not os.path.exists(path):
        raise SystemExit(f"missing build tool: {path}")
    return path


def ensure_keystore():
    if os.path.exists(KEYSTORE):
        return
    keytool = shutil.which("keytool")
    if not keytool and os.environ.get("JAVA_HOME"):
        keytool = os.path.join(os.environ["JAVA_HOME"], "bin", "keytool")
    if not keytool:
        raise SystemExit("keytool not found; install a JDK or set JAVA_HOME")
    print(f"== creating local signing key {KEYSTORE}")
    os.makedirs(os.path.dirname(KEYSTORE), exist_ok=True)
    run([keytool, "-genkeypair", "-keystore", KEYSTORE, "-storepass", KS_PASS,
         "-keypass", KS_PASS, "-alias", KS_ALIAS, "-keyalg", "RSA", "-keysize", "2048",
         "-validity", "10000", "-dname", "CN=Local Revival Build"])


def align_and_sign(stage, out):
    """Align, v1/v2 sign and verify. `out` is removed first so a failure never leaves a
    stale APK behind that looks like it came from this run."""
    if os.path.exists(out):
        os.remove(out)
    ensure_keystore()
    aligned = stage + ".aligned"
    zipalign(stage, aligned)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    run([build_tool("apksigner"), "sign", "--ks", KEYSTORE, "--ks-pass", f"pass:{KS_PASS}",
         "--key-pass", f"pass:{KS_PASS}", "--ks-key-alias", KS_ALIAS,
         "--v1-signing-enabled", "true", "--v2-signing-enabled", "true",
         "--out", out, aligned])
    os.remove(aligned)
    print(run([build_tool("apksigner"), "verify", "--verbose", out]).stdout.strip())


def zipalign(src, dst, align=4, page=4096):
    """Same bytes as `zipalign -p 4` (checked against build-tools 36 on both games): stored
    entries start on a 4-byte boundary, stored .so files on a page boundary, padded with zeros
    in the local header's extra field. The central directory only gets the new offsets."""
    with open(src, "rb") as f:
        data = f.read()
    eocd = data.rfind(b"PK\x05\x06")
    if eocd < 0:
        raise ValueError(f"{src}: no end of central directory")
    count, cd_off = struct.unpack_from("<H4xI", data, eocd + 10)
    out, central = bytearray(), bytearray()
    p = cd_off
    for _ in range(count):
        (sig, flags, method, csize, nlen, xlen, clen, loff) = struct.unpack_from(
            "<I4xHH8xI4xHHH8xI", data, p)
        if sig != 0x02014B50:
            raise ValueError(f"{src}: bad central directory entry")
        name = data[p + 46:p + 46 + nlen]
        if flags & 0x08:
            raise ValueError(f"{name!r}: data descriptors are not supported")
        l_nlen, l_xlen = struct.unpack_from("<HH", data, loff + 26)
        hdr_end = loff + 30 + l_nlen + l_xlen
        header = bytearray(data[loff:hdr_end])
        pad = 0
        if method == zipfile.ZIP_STORED:
            pad = -(len(out) + len(header)) % (page if name.endswith(b".so") else align)
        struct.pack_into("<H", header, 28, l_xlen + pad)
        entry = bytearray(data[p:p + 46 + nlen + xlen + clen])
        struct.pack_into("<I", entry, 42, len(out))
        out += header + b"\0" * pad + data[hdr_end:hdr_end + csize]
        central += entry
        p += 46 + nlen + xlen + clen
    end = bytearray(data[eocd:])
    struct.pack_into("<II", end, 12, len(central), len(out))
    with open(dst, "wb") as f:
        f.write(out + central + end)


def describe(apk_path):
    """Print and return the manifest facts the builds check, read straight from the binary
    manifest (no aapt needed)."""
    with zipfile.ZipFile(apk_path) as z:
        ax = Axml(z.read("AndroidManifest.xml"))
    info = {"permissions": [], "components": [], "launcher": None}
    comp, seen = None, set()
    for tag, a in ax.elements():
        name = a.get("name")
        if tag == "manifest":
            info.update(package=a.get("package"), version=a.get("versionName"))
        elif tag == "uses-sdk":
            info.update(min_sdk=a.get("minSdkVersion"), target_sdk=a.get("targetSdkVersion"))
        elif tag == "uses-permission":
            info["permissions"].append(name)
        elif tag in ("activity", "activity-alias", "service", "receiver", "provider"):
            info["components"].append((tag, name))
            comp = name if tag.startswith("activity") else None
        elif tag == "meta-data":
            info["components"].append((tag, name))
        elif tag == "intent-filter":
            seen = set()
        elif tag in ("action", "category") and comp:
            seen.add(name)
            if {"android.intent.action.MAIN", "android.intent.category.LAUNCHER"} <= seen:
                info["launcher"] = info["launcher"] or comp
    print(f"   {info['package']} {info['version']}, minSdk {info.get('min_sdk')}, "
          f"targetSdk {info.get('target_sdk')}")
    print(f"   launcher: {info['launcher']}")
    print(f"   permissions: {', '.join(sorted(set(info['permissions'])))}")
    return info


# ------------------------------------------------------------------ AXML
class Axml:
    """Minimal binary AndroidManifest reader: string pool plus every element attribute."""

    def __init__(self, data):
        self.d = data
        t, hs, _sz = struct.unpack_from("<HHI", data, 0)
        if t != 0x0003:
            raise ValueError(f"not AXML (0x{t:04x})")
        self.header_size = hs
        self.strings, self.attrs = [], {}
        self._pool()
        self._walk()

    def _pool(self):
        d = self.d
        p = self.header_size
        t, hs, sz = struct.unpack_from("<HHI", d, p)
        if t != 0x0001:
            raise ValueError(f"expected string pool at {p}, got 0x{t:04x}")
        count, _sc, flags, str_start, _so = struct.unpack_from("<IIIII", d, p + 8)
        utf8 = bool(flags & 0x100)
        for i in range(count):
            o = struct.unpack_from("<I", d, p + hs + 4 * i)[0]
            q = p + str_start + o
            if utf8:
                n = d[q]; q += 1
                if n & 0x80:
                    n = ((n & 0x7F) << 8) | d[q]; q += 1
                n2 = d[q]; q += 1
                if n2 & 0x80:
                    n2 = ((n2 & 0x7F) << 8) | d[q]; q += 1
                self.strings.append(d[q:q + n].decode("utf-8", "replace"))
            else:
                n = struct.unpack_from("<H", d, q)[0]; q += 2
                if n & 0x8000:
                    n = ((n & 0x7FFF) << 16) | struct.unpack_from("<H", d, q)[0]; q += 2
                self.strings.append(d[q:q + n * 2].decode("utf-16-le", "replace"))
        self.pool_end = p + sz

    def s(self, i):
        return self.strings[i] if 0 <= i < len(self.strings) else None

    def _walk(self):
        d = self.d
        p = self.pool_end
        while p + 8 <= len(d):
            ct, _chs, csz = struct.unpack_from("<HHI", d, p)
            if ct == 0 or csz == 0:
                break
            if ct == CT_START_ELEMENT:
                _ns, nm = struct.unpack_from("<ii", d, p + 16)
                a_start, a_size, a_count = struct.unpack_from("<HHH", d, p + 24)
                el = self.s(nm)
                for i in range(a_count):
                    aoff = p + 16 + a_start + i * a_size
                    _ans, an, _arv = struct.unpack_from("<iii", d, aoff)
                    dt, val = struct.unpack_from("<HBBI", d, aoff + 12)[2:]
                    self.attrs[(el, self.s(an))] = (dt, val, aoff + 16)
            p += csz

    def elements(self):
        """(tag, {attr: value}) for every element in document order. String attributes come
        back as str, everything else as int."""
        d = self.d
        p = self.pool_end
        while p + 8 <= len(d):
            ct, _chs, csz = struct.unpack_from("<HHI", d, p)
            if ct == 0 or csz == 0:
                break
            if ct == CT_START_ELEMENT:
                nm = struct.unpack_from("<i", d, p + 20)[0]
                a_start, a_size, a_count = struct.unpack_from("<HHH", d, p + 24)
                attrs = {}
                for i in range(a_count):
                    aoff = p + 16 + a_start + i * a_size
                    an = struct.unpack_from("<i", d, aoff + 4)[0]
                    val = struct.unpack_from("<I", d, aoff + 16)[0]
                    attrs[self.s(an)] = self.s(val) if d[aoff + 15] == DT_STRING else val
                yield self.s(nm), attrs
            p += csz

    def find(self, name):
        for (el, an), tup in self.attrs.items():
            if an == name:
                return (el,) + tup
        return None


def set_int_attr(data, name, value):
    """Overwrite an integer manifest attribute (e.g. targetSdkVersion) in place."""
    found = Axml(bytes(data)).find(name)
    if not found:
        raise KeyError(f"manifest attribute {name} not found")
    el, dt, old, off = found
    if dt not in (DT_INT_DEC, DT_INT_HEX, DT_BOOLEAN):
        raise ValueError(f"{name}: cannot write dataType 0x{dt:02x} in place")
    struct.pack_into("<I", data, off, int(value))
    got = Axml(bytes(data)).find(name)[2]
    if got != int(value):
        raise SystemExit(f"attr {name}: wrote {value}, read back {got}")
    print(f"  attr {name}: {old} -> {got} ({el})")


def strip_elements(data, specs):
    """Delete whole manifest elements matching `specs`, fixing up only the root chunk size.

    Each AXML element is its own chunk, and its children are separate chunks that follow it. So a
    START_ELEMENT plus its matching END_ELEMENT can be cut out as one byte range without moving
    anything another element depends on: attribute offsets are chunk-relative and the string
    pool is index-based, so strings left unused are harmless. Only the root size changes.

    specs: (element, attr_name, attr_value) tuples. attr_name=None matches on the tag alone.
    Returns (new_bytes, [description, ...]).
    """
    pool = Axml(bytes(data))
    sstr = pool.s

    chunks = []
    p = pool.pool_end
    while p + 8 <= len(data):
        ct, _chs, csz = struct.unpack_from("<HHI", data, p)
        if ct == 0 or csz == 0:
            break
        tag, attrs = None, []
        if ct == CT_START_ELEMENT:
            _ns, tag = struct.unpack_from("<ii", data, p + 16)
            a_start, a_size, a_count = struct.unpack_from("<HHH", data, p + 24)
            for i in range(a_count):
                aoff = p + 16 + a_start + i * a_size
                an = struct.unpack_from("<i", data, aoff + 4)[0]
                attrs.append((sstr(an), data[aoff + 15],
                              struct.unpack_from("<I", data, aoff + 16)[0]))
        chunks.append((p, ct, csz, tag, attrs))
        p += csz

    # Pair each START with the END that closes it, so nested children go with it.
    stack, end_of = [], {}
    for off, ct, csz, _tag, _attrs in chunks:
        if ct == CT_START_ELEMENT:
            stack.append(off)
        elif ct == CT_END_ELEMENT and stack:
            end_of[stack.pop()] = off + csz

    def matches(tag_name, attrs):
        for el, an, av in specs:
            if tag_name != el:
                continue
            if an is None:
                return True
            if any(a == an and dt == DT_STRING and sstr(v) == av for a, dt, v in attrs):
                return True
        return False

    cuts, removed = [], []
    for off, ct, csz, tag, attrs in chunks:
        if ct != CT_START_ELEMENT or tag is None:
            continue
        name = sstr(tag)
        if name and matches(name, attrs) and off in end_of:
            cuts.append((off, end_of[off]))
            detail = next((f"{a}={sstr(v)}" for a, _d, v in attrs if a == "name"), "")
            removed.append(f"<{name} {detail}>".strip())

    if not cuts:
        return bytes(data), []

    old_size = struct.unpack_from("<I", data, 4)[0]
    if old_size != len(data):
        raise ValueError(f"root size {old_size} != file length {len(data)}; refusing to strip")

    out = bytearray()
    prev = 0
    for a, b in sorted(cuts):
        out += data[prev:a]
        prev = b
    out += data[prev:]
    struct.pack_into("<I", out, 4, len(out))
    return bytes(out), removed


def retarget_attr(data, element, attr_name, from_value, to_value):
    """Point a string attribute at a different string that is already in the pool.

    The pool itself is untouched, so no offsets shift. The target is picked by its current
    value rather than its position, so this still works after strip_elements moved things.
    Returns (ok, description).
    """
    pool = Axml(bytes(data))
    strings = pool.strings
    if to_value not in strings:
        raise KeyError(f"{to_value!r} is not in the string pool")
    to_idx = strings.index(to_value)

    p = pool.pool_end
    while p + 8 <= len(data):
        ct, _hs, csz = struct.unpack_from("<HHI", data, p)
        if ct == 0 or csz == 0:
            break
        if ct == CT_START_ELEMENT and pool.s(struct.unpack_from("<i", data, p + 20)[0]) == element:
            a_start, a_size, a_count = struct.unpack_from("<HHH", data, p + 24)
            for i in range(a_count):
                aoff = p + 16 + a_start + i * a_size
                if pool.s(struct.unpack_from("<i", data, aoff + 4)[0]) != attr_name:
                    continue
                if data[aoff + 15] != DT_STRING:
                    continue
                cur = struct.unpack_from("<I", data, aoff + 16)[0]
                if pool.s(cur) != from_value:
                    continue
                # A string attribute stores its value twice: rawValue and the typed data field.
                # Android and aapt read rawValue when it is set, so both have to change.
                raw = struct.unpack_from("<i", data, aoff + 8)[0]
                struct.pack_into("<I", data, aoff + 16, to_idx)
                if raw >= 0:
                    struct.pack_into("<I", data, aoff + 8, to_idx)
                return True, f"<{element} {attr_name}> {from_value!r} -> {to_value!r}"
        p += csz
    return False, f"<{element} {attr_name}={from_value!r}> not found"


# ------------------------------------------------------------------ ZIP
class ZipPlan:
    """Declarative repack: replacements, deletions, per-entry compression and manifest edits.
    Untouched entries keep their original bytes, compression, timestamps and attributes."""

    def __init__(self):
        self.set = {}        # entry -> host file
        self.del_ = set()
        self.comp = {}       # entry -> compress_type
        self.attrs = []      # (name, value)
        self.strip = []      # (element, attr_name, attr_value)
        self.retarget = []   # (element, attr_name, from_value, to_value)

    def _manifest(self, zin):
        data = bytearray(zin.read("AndroidManifest.xml"))
        if self.strip:
            stripped, removed = strip_elements(bytes(data), self.strip)
            data = bytearray(stripped)
            for r in removed:
                print(f"  strip {r}")
        for name, value in self.attrs:
            set_int_attr(data, name, value)
        # Retargets go last and select by current value, so they still find their element
        # after the strip pass has shifted everything.
        for element, attr_name, from_value, to_value in self.retarget:
            ok, msg = retarget_attr(data, element, attr_name, from_value, to_value)
            print(f"  retarget {msg}")
            if not ok:
                raise SystemExit(1)
        return bytes(data)

    def apply(self, src, dst):
        """Repack `src` into `dst`. Entries are streamed one at a time; the OBB fold can add
        hundreds of MB and there is no reason to hold it all in memory."""
        zin = zipfile.ZipFile(src)
        present = set(zin.namelist())
        missing = self.del_ - present
        if missing:
            raise KeyError(f"delete entries not in APK: {sorted(missing)}")
        for entry, path in self.set.items():
            if not os.path.exists(path):
                raise FileNotFoundError(f"{entry}: host file not found: {path}")

        manifest = self._manifest(zin) if (self.attrs or self.strip or self.retarget) else None

        n_add = n_set = 0
        with zipfile.ZipFile(dst, "w") as zout:
            for it in zin.infolist():
                if it.filename in self.del_:
                    continue
                if it.filename in self.set:
                    raw = open(self.set[it.filename], "rb").read()
                    n_set += 1
                elif it.filename == "AndroidManifest.xml" and manifest is not None:
                    raw = manifest
                    n_set += 1
                else:
                    raw = zin.read(it.filename)
                zi = zipfile.ZipInfo(it.filename, it.date_time)
                zi.compress_type = self.comp.get(it.filename, it.compress_type)
                zi.external_attr = it.external_attr
                zi.internal_attr = it.internal_attr
                zi.create_system = it.create_system
                zout.writestr(zi, raw)

            for entry, path in self.set.items():
                if entry in present:
                    continue
                zi = zipfile.ZipInfo(entry, FIXED_DATE)
                zi.compress_type = self.comp.get(entry, zipfile.ZIP_DEFLATED)
                zi.external_attr = 0o600 << 16
                zi.create_system = 3
                zout.writestr(zi, open(path, "rb").read())
                n_add += 1
        print(f"   zip: {n_set} replaced, {n_add} added, {len(self.del_)} deleted, "
              f"{os.path.getsize(dst):,} B")
        return dst


# ------------------------------------------------------------------ ELF (32-bit ARM)
#
# bionic refuses to dlopen a 32-bit library with DT_TEXTREL once the app targets API 23+.
# Deleting the tag alone crashes, because the few relocations that really do patch the R-X
# segment then write into read-only memory. So both edits are needed:
#   * drop DT_TEXTREL from .dynamic (and DF_TEXTREL from DT_FLAGS)
#   * set PF_W on the R-X PT_LOAD, so those writes land in a writable mapping
# The loader only re-protects segments when the tag is present, so with it gone the mapping
# simply stays RWX. Apps are allowed private W+X file mappings (process:execmem).

PT_LOAD, PT_DYNAMIC = 1, 2
DT_NULL, DT_TEXTREL, DT_FLAGS = 0, 22, 30
DF_TEXTREL, PF_X, PF_W = 0x4, 0x1, 0x2


def patch_textrel(path, out_path):
    data = bytearray(open(path, "rb").read())
    if data[:4] != b"\x7fELF":
        raise ValueError(f"{path}: not an ELF")
    if data[4] != 1 or data[5] != 1:
        raise ValueError(f"{path}: expected ELF32 little-endian")
    e_phoff, = struct.unpack_from("<I", data, 0x1C)
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x2A)
    if e_phentsize != 32:
        raise ValueError(f"{path}: unexpected e_phentsize {e_phentsize}")

    loads, dyn = [], None
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        p_type, p_offset, _v, _p, p_filesz, _m, p_flags, _a = struct.unpack_from("<8I", data, off)
        if p_type == PT_LOAD:
            loads.append((i, off, p_flags))
        elif p_type == PT_DYNAMIC:
            dyn = (p_offset, p_filesz)
    if dyn is None or not loads:
        raise ValueError(f"{path}: no PT_DYNAMIC / PT_LOAD")

    d_off, d_size = dyn
    n = d_size // 8
    entries = [list(struct.unpack_from("<II", data, d_off + 8 * i)) for i in range(n)]
    target = next((t for t in loads if (t[2] & PF_X) and not (t[2] & PF_W)), None)
    changes = []

    for e in entries:
        if e[0] == DT_FLAGS and (e[1] & DF_TEXTREL):
            e[1] &= ~DF_TEXTREL
            changes.append("cleared DF_TEXTREL")

    idx = next((i for i, e in enumerate(entries) if e[0] == DT_TEXTREL), None)
    if idx is not None:
        del entries[idx]
        entries.append([DT_NULL, 0])   # trailing DT_NULL padding absorbs the shift
        changes.append(f"dropped DT_TEXTREL (index {idx})")

    if not changes:
        shutil.copyfile(path, out_path)
        return ["no text relocations, unchanged"]

    if target is None:
        raise ValueError(f"{path}: no R-X PT_LOAD to make writable")
    i, off, p_flags = target
    struct.pack_into("<I", data, off + 24, p_flags | PF_W)
    changes.append(f"PT_LOAD[{i}] flags {p_flags:#x} -> {p_flags | PF_W:#x}")

    for k, (tag, val) in enumerate(entries):
        struct.pack_into("<II", data, d_off + 8 * k, tag, val)
    open(out_path, "wb").write(data)
    return changes
