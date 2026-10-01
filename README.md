# Blood & Glory Revival

Patches Glu's Blood & Glory (Android, 2012, version 1.1.6) so it installs and runs on current
Android as a single offline APK.

This repo contains no game files. You supply the original release and the build script patches it.

## What it fixes

- Installs on Android 14. The original targets SDK 13 and is refused at install time.
- No OBB. All 120 asset bundles go inside the APK.
- Crashes caused by dead services are gone: Flurry, PlayHaven, Google Market billing, C2DM push,
  Glu's wallet and notification libraries.
- The Unity 3.4 engine loads on modern Android (text relocation fix, see
  [docs/text-relocations.md](docs/text-relocations.md)).
- In-app purchases complete locally. The store has been offline for years.
- 4 permissions left, none of them prompt.

Details for every change: [docs/port-notes.md](docs/port-notes.md).

## Will it run on my device?

It needs 32-bit ARM support (`armeabi-v7a`). Unity 3.4 never had a 64-bit engine, and a lot of
recent phones (Pixel 7 and later, for example) are 64-bit only. To check:

```
adb shell getprop ro.product.cpu.abilist32
```

Empty output means it can't be installed on that device. Tested on a real ARM tablet and on MuMu
Player 12 (Android 12), which has ARM translation.

Android 15 and later refuse to install apps targeting SDK 23 or lower, which this build does. On
those versions, use `adb install --bypass-low-target-sdk-block`. See the known issues below.

## Building

You need:

- Windows. The IL patcher is compiled with the `csc.exe` that ships with .NET Framework 4.
- Python 3.8+
- Android SDK build-tools (`zipalign`, `apksigner`, `aapt`). Found through `ANDROID_HOME`,
  `ANDROID_SDK_ROOT` or Android Studio's default location. `SDK_BT` overrides it.
- A JDK on `PATH` or in `JAVA_HOME` (apksigner and keytool need it)
- Internet access on the first build, to fetch Mono.Cecil 0.11.5 from NuGet (hash-checked)
- The APKPure XAPK `BLOOD & GLORY_1.1.6_APKPure.xapk`, sha256
  `235f9e5fbc3cedd9d735596058c07144d633c629abb0e971ebd11142346a2030`. The build rejects anything
  else.

```
python tools/build.py "path\to\BLOOD & GLORY_1.1.6_APKPure.xapk"
```

The result is `out/blood-and-glory-revival.apk`. It's signed with a throwaway key that the first
build creates in `keys/`. Install it with `adb install`, or copy it to the phone and tap it.
Uninstall any other copy of the game first, because the signatures won't match.

Options (`--help` lists them all):

```
-o, --out PATH          output APK
--install [-s SERIAL]   adb install the result when the build finishes
--clean                 wipe .build/ first
--keystore, --ks-pass, --ks-alias
                        sign with your own key (same as KEYSTORE / KS_PASS / KS_ALIAS)
--build-tools DIR       build-tools folder to use (same as SDK_BT)
--target-sdk N          default 23. Anything else is untested
```

## Install errors

- `INSTALL_FAILED_NO_MATCHING_ABIS`: the device has no 32-bit ARM support. Nothing to be done.
- `INSTALL_FAILED_DEPRECATED_SDK_VERSION`: Android 15+, use `--bypass-low-target-sdk-block`.
- `INSTALL_FAILED_UPDATE_INCOMPATIBLE`: another copy signed with a different key is installed.
  Uninstall it first.

## Known issues

- 32-bit ARM only (see above). This can't be fixed by patching.
- targetSdk is 23, so Android 15+ needs the adb flag above. Moving to 24 is likely fine, but it
  hasn't been tested yet.
- Push notifications, Glu's social features, ads and cloud backup are gone with their servers.

## How it was done

[docs/approach.md](docs/approach.md) covers the method. The sister project for the sequel is
[Blood-and-Glory-Legend-Revival](https://github.com/Pranjal-SB/Blood-and-Glory-Legend-Revival).

## License

The code here is GPL-3.0. Blood & Glory belongs to Glu Mobile (now part of Electronic Arts).
This project isn't affiliated with or endorsed by either. Use your own copy of the game.
