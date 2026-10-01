# Approach, hindsight and alternatives

## What this project does

It takes the APK Glu shipped and edits it in place: a few bytes of ELF, a few bytes of binary
manifest, one Unity data file, two patched .NET assemblies, and the OBB contents copied into the
APK. Nothing is decompiled and rebuilt. The game code that runs is Glu's own code with about 230
methods stubbed out or rewritten.

The pipeline:

1. Check the APK's and OBB's hashes (unpacking them from the XAPK if that's what was given).
2. Patch `Assembly-CSharp.dll` and `Assembly-CSharp-firstpass.dll` with Mono.Cecil, and compare
   the results with known-good hashes.
3. Copy the 120 bundles from the OBB into `assets/Bundles/` and flip `_bundlesIncluded`.
4. Move the real engines into `lib/` and apply the text relocation fix.
5. Edit the manifest (target SDK, permissions) and the Urban Airship config.
6. Repack at ZIP level, keeping every untouched entry's bytes, compression and timestamp, then
   zipalign and sign.

Because nothing reads the clock, the output is identical for identical inputs and key. That
turned out to be the most useful property of the whole setup. A refactor can be checked by
comparing hashes, without another round of device testing.

## How it actually went

The order was messier than the notes suggest.

- The first target was a Chinese repack of the game by "NR Tech J5 Games" (`com.glu.gladiator_cn`
  1.2), because it was known to still run. A lot of time went into it: its Qihoo 360 Jiagu
  packer, whether its dex could be swapped for the world build's, and Mono's JIT on newer
  Android. Then it turned out the repack fixed nothing. It runs because it targets SDK 20, which
  stays below every modern restriction, and Android 14 won't install it either. The English 1.1.6
  build from APKPure was the better base all along: no packer, newest English release, and its
  dex can be left untouched.
- The `object.c:1710` assert was chased with a "stub the suspect, retry" loop. That found the
  cause only after GServe, PlayHaven, the wallet, permissions and the whole of
  `GameManager.Awake` had been stubbed or ruled out. The real hint, `NullReferenceException` at
  log level `I`, had been in the logs the whole time and was filtered out by grepping for errors.
- An early build ran with no game code at all, because the ilasm round trip produced a netmodule.
  It looked like progress, because the crash went away.

## What could be better

- Pick the base build first. Compare the available releases (target SDK, packer, how new it
  is) before investigating any one of them. Most of the dead-end research came from skipping this.
- Read all log levels from the start. `grep -E "Exception|NullReference"` over a continuous
  capture would have found the Flurry NREs on day one.
- Prune the stubs. PlayHaven, Etcetera, GWalletBehavior and the notification classes were
  stubbed while chasing the assert. They're harmless because all of it talks to dead servers, but
  the change set is bigger than the minimum. Each could be reverted on its own and re-tested.
- targetSdk 24. The current 23 doesn't install on Android 15+ by tapping. The engines link
  only against public NDK libraries, but libunity also `dlopen`s `/system/lib/libEGL.so` and
  `libandroid.so` by absolute path, so 24 needs a device test before shipping.
- Cross-platform build. The patcher is compiled with .NET Framework's `csc.exe`, so the build
  is Windows-only. Mono's `csc` or the `dotnet` SDK would make it work on Linux and macOS.
- Automated smoke test. Verification was done by hand on MuMu. A script that installs,
  launches, waits and greps logcat for the known failure strings would catch regressions.
- One shared toolkit. `apk.py` and `ilpatch.py` are copied between this repo and the Legend
  one. A small shared package would stop them drifting apart.

## Alternatives

### apktool decode and rebuild

The usual way to mod an APK, and much easier to work with. It's
lossy here: an unmodified round trip of this APK shrinks `resources.arsc` by 29% and renames
every `res/` directory. Since no change needs the dex or the resource table, ZIP-level edits avoid
the risk entirely. The Legend repo has the measurements.

### Decompile the C# and recompile it

ILSpy produces readable C# for these assemblies, but
getting decompiler output to compile cleanly against Unity 3.4's libraries is real work, and the
IL-to-ilasm route makes a netmodule. Cecil patching changes only the methods that need changing.

### Runtime hooking (BepInEx, MelonLoader, Harmony)

These load into the game and patch methods
in memory. They target much newer Unity versions, mostly on desktop. Nothing similar was found for
Unity 3.4 / Mono 2.6 on Android.

### Emulate the servers

The approach private-server projects take for online games: point the
hostnames at a fake backend that answers like Glu's did. It would bring back GGN and possibly
cloud features, at far more cost. Blood & Glory is a single-player game, so stubbing loses
nothing that matters.

### Stay below targetSdk 23

Keep the original libraries and install with
`adb install --bypass-low-target-sdk-block`. No ELF edits, but no tap-to-install either, and
that's most of the point.

### Get it onto 64-bit-only phones

Patching can't do this. The options are:

- An ARM32-to-ARM64 translation layer inside the APK. An experiment along these lines gets
  through loader init and then crashes. It's far from working.
- Rebuild the game in a modern Unity: extract assets with AssetRipper, port the decompiled
  scripts, build for arm64. That's closer to a remake than a patch, but it's the only route that
  lasts.
- Run it in a PC emulator with ARM translation (MuMu, LDPlayer, BlueStacks). Easiest for players
  today.

### Ship a binary diff

xdelta or bsdiff patches let users patch on the phone with no SDK, which
is how ROM hacks are usually distributed. The catch is that this build re-compresses entries and
signs with a key, so the diff gets large and ties everyone to one signature. The build script is
more work for users and easier to review.
