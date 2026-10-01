# Port notes

What the original release is, why it no longer runs, every change the build makes, and how the
result was checked.

## The original

Blood & Glory, Glu Mobile, 2012. Package `com.glu.gladiator`, versionCode 116, versionName 1.1.6.
Unity 3.4.2f2 with Mono 2.6.5, `armeabi-v7a` only, English.

The APKPure XAPK holds a 14.9 MB APK and a 131.7 MB OBB. The OBB is a plain ZIP of 120 Unity asset
bundles, and that is where nearly all of the game lives.

Everything the game talked to in 2012 is gone:

- `go.glu.com` and `data.flurry.com` (analytics)
- `api2.playhaven.com` (ads and cross-promotion)
- the Google Market billing service and the LVL licensing service
- Glu's GServe/GGN social and notification backend
- Urban Airship and C2DM push (C2DM was removed from Android in 2015)
- Tapjoy, AdMarvel, Millennial

So every SDK now runs its failure path on every launch, and those paths were never exercised while
the servers were up. Most of the crashes below come from there.

## Why it doesn't run

1. `targetSdkVersion` is 13. Android 14 refuses to install anything below 23.
2. On first launch the game wants to download its OBB. The downloader uses Google's LVL code,
   which binds a service with an implicit intent, and Android 5+ throws on that.
3. `lib/` doesn't contain the real engines. `libunity.so` (56 KB) and `libmono.so` (98 KB) are Glu
   proxies that load the real engines from `assets/libs/`.
4. Once the target SDK is 23, the linker refuses `libunity.so`, `libgwallet.so` and `libngserv.so`
   because they contain text relocations.
5. Past that, a series of crashes from dead services, covered below.

## The build, step by step

`tools/build.py` does all of this from the XAPK, or from the APK and OBB. The managed patches
are in `tools/ilpatch.cs`, and the APK/manifest/ELF helpers are in `tools/apk.py`.

### Native libraries

The two proxies in `lib/armeabi-v7a/` are replaced with the real engines from
`assets/libs/armeabi-v7a/` (libunity 6,286,592 B, libmono 3,743,444 B), and `assets/libs/` is
removed. `libunity.so`, `libgwallet.so` and `libngserv.so` get the text relocation fix described
in [text-relocations.md](text-relocations.md).

### No OBB

Unity 3.4's `BuildInfo` object has a `_bundlesIncluded` flag. When it is 1, the game loads
bundles from `jar:file://<apk>!/assets/Bundles/<name>` instead of from the OBB. The 1.1.6 build
ships it as 0.

The bundle table in the shipped database lists the same 120 file names and sizes as the OBB
entries, so each OBB entry is copied to `assets/Bundles/<name>` unchanged and stored without
compression (the bundles are LZMA inside already). Then `_bundlesIncluded` is set to 1 at offset
112 of `assets/bin/Data/a9e3a5e67873d4995a6255d9b44f3407`. The build checks that the company name
"Glu" sits at offset 120 before it writes anything, so a different file fails loudly.

`_bundlesCacheIncluded` stays 0. Setting it makes the game call `CopyToCache()`, which throws
`DirectoryNotFoundException` on Android.

### Startup: skip the downloader

Three methods in `AppManager` (Assembly-CSharp-firstpass), each with a single caller inside
`downloadObb`:

- `FirstLaunch()` returns false. This skips the first-run cleanup and download.
- `NeedsObb()` returns false. The code then sets `IgnoreObb = true`, and the wait loop
  `while (!IgnoreObb && !checkDownlad())` exits immediately (`checkDownlad` is Glu's spelling).
- `IsDatabaseCached()` returns true. Without an OBB the intro movie counts as "not cached", so
  boot would call `DoDownloadBundles` against a dead CDN. With this it goes to `DoLoadBundles`
  and reads everything, including the movie, from the APK.

`_forceUpdateOnFirstRun` is already 0 in this build's data, so it needs no patch.

### Manifest

- `targetSdkVersion` 13 -> 23, edited in place in the binary XML.
- 14 elements removed: `READ_PHONE_STATE`, `GET_ACCOUNTS`, `ACCESS_COARSE_LOCATION`,
  `ACCESS_WIFI_STATE`, `WRITE_EXTERNAL_STORAGE`, `RECEIVE_BOOT_COMPLETED`, `CHECK_LICENSE`,
  `BILLING`, the two C2DM permissions and the app's own C2DM permission declaration (several
  are declared more than once). Each served an SDK that is stubbed or dead.
- Kept: `INTERNET` and `ACCESS_NETWORK_STATE` (Unity declares them), `VIBRATE`, `WAKE_LOCK`.
  All are normal-level permissions, so after a fresh install `dumpsys package` shows no runtime
  permissions at all.

Elements are removed by cutting the element's start and end chunks out of the binary XML and
fixing the root chunk size. Attribute offsets are relative to their own chunk and strings are
referenced by index, so nothing else moves.

### Urban Airship

`assets/airshipconfig.properties` has `transport = hybrid`, which runs both C2DM and Helium. The
C2DM half starts a service with an implicit intent on a background thread, Android 5+ throws, and
the process dies shortly after the intro movie. It becomes `transport = helium`, the half that
already worked. Same length, so the file size doesn't change.

### FlurryManager: the main crash

This took the longest. Symptom, every launch, about 600 ms after `GameManager.Awake()`:

```
F mono    : * Assertion at object.c:1710, condition `class' not met
I ActivityManager: Process com.glu.gladiator has died: fg  TOP
```

That's a bare Mono assertion: no Java stack, no managed exception, no tombstone. Several suspects
were stubbed and ruled out one at a time. The GServe notifications fired 6 ms before the assert,
PlayHaven's error callback looked plausible, and the wallet and the permissions were also on the
list. Each was stubbed or removed and the assert stayed. Even stubbing all of
`GameManager.Awake` didn't stop it, which for a while looked like two separate triggers.

The cause was FlurryManager. Its inspector references `_leagueManager` and `_gameManager` are
null in this build, so its logging methods throw `NullReferenceException`. Unity logs those at
level `I`, not `E`, which is why the first greps missed them:

```
NullReferenceException
  at FlurryManager.LogGameCombat (Int32 xp, Int32 sc, System.String combatResult)
  at FlurryManager.CombatEndReward (Int32 xp, Int32 sc, Boolean victory, Boolean invictus)
  at CombatController+<ShowPlayerVictoryFeedback>c__Iterator4.MoveNext ()
```

An exception inside a coroutine that was entered from a native frame has nowhere to go, and Mono
2.6 turns that into the `object.c:1710` assert. The same NREs also killed coroutines without
crashing, which is why the tutorial fight never showed its "done" button and the post-victory
screen never appeared.

All 187 FlurryManager methods now return their default value. Kept: the constructors,
`get_Instance` (109 callers null-check it) and `GetAbsoluteTimeInSeconds` (a clock helper with 94
callers that touches no fields). This also takes care of `GenerateUniqueIdentifier`, which called
`TelephonyManager.getDeviceId()` with no try/catch and made ART abort on Android 10+.

### Other dead SDKs (Assembly-CSharp-firstpass)

- PlayHavenManager, 9 methods. Its failure callback parses an error payload with LitJSON from a
  native frame.
- GWalletBehavior, 6 methods. It initialises `libgwallet.so`, which binds the retired Market
  billing service.
- CPushNotification and CLocalNotification, 12 methods. They are the only managed callers of
  `libngserv.so`, so the library is never loaded.
- EtceteraManager and EtceteraTwoManager, 1 method each. They replay notification queues from a
  dead push service.

Some of these were added while chasing the assert and turned out not to be its cause. They stay
because all they did was talk to dead servers.

### Purchases

The store is gone, so no purchase could ever succeed. Every buy now succeeds locally and grants
its item. The grant chain is all managed code:

```
BuyHelper.ProcessRemotePurchase
  -> RemotePurchase.CanMakePaiments -> CInAppPurchase.IsAvailable()
  -> RemotePurchase.RequestProductData        (managed, builds the product locally)
  -> RemotePurchase.PurchaseProduct -> CInAppPurchase.BuyProduct(id)   <- patched
  -> CInAppPurchase.Callback_BuyProductComplete(param)
  -> BuyHelper.RemotePurchaseSucessfull -> BuySuccessed() -> grant + save
```

`Callback_BuyProductComplete` normally receives a tag-framed string from the native IAP library
and rebuilds the transaction from it. `BuyProduct` now calls it directly with a "purchased"
string for the requested product:

```
<UnityIAP_Key=BuyProductState>BP_COMPLETE</UnityIAP_Key><UnityIAP_Key=Transaction>
<UnityIAP_Key=TransactionState>TransactionStatePurchased</UnityIAP_Key>
<UnityIAP_Key=ProductIdentifier>{id}</UnityIAP_Key></UnityIAP_Key>
```

(One line in the real string.) The product id is passed through as it came in, because
`RemotePurchaseSucessfull` compares it with `IapCost.IapIdAndroid.ToLower().Trim()`.

`IsAvailable` returns true, otherwise the game shows "shop unavailable". `Init` only stores the
delegate and skips the native init. `SyncTransactions`, `RequestProductData` and `HandleUpdate`
do nothing. `String.Concat` is referenced through the assembly's own corlib, because importing it
from the host would bind this .NET 2.0-era assembly to .NET 4.

## Why Mono.Cecil

The first patch pipeline disassembled the assemblies with `ilspycmd -il` and reassembled with
`ilasm`. The result had no Assembly table, which makes it a netmodule, and Mono refused to load
it:

```
I Unity : Loading script assembly "Managed/Assembly-CSharp-firstpass.dll" failed!
```

The game then booted with no game code at all, which can look like success for a while. Cecil
edits the existing assembly, so the manifest, references and attributes are kept as they were.
The build also parses each patched DLL and refuses to continue if the Assembly table is missing
(the ILONLY flag alone doesn't catch it), and it compares both patched DLLs with known-good
hashes.

## Verification

Device: MuMu Player 12, Android 12, `abilist` including `armeabi-v7a` through Houdini ARM
translation. It has since been played on a real ARM tablet as well. The stock Android
emulator on an x86_64 host has no `armeabi-v7a`, so it can't be used.

What was checked:

- boots, plays the intro, reaches the main menu
- tutorial fight completes and shows its reward window
- a 300 s run with zero `object.c:1710` asserts, zero `NullReferenceException`, zero process
  deaths
- store purchases grant their items
- `dumpsys package` after a fresh install: no runtime permissions

Recipe:

```bash
A="adb -s 127.0.0.1:16384"
$A install -r out/blood-and-glory-revival.apk
$A shell pm clear com.glu.gladiator          # forces a real first launch
$A logcat -c
( timeout 300 $A logcat > cap.log ) &
$A shell am start -n com.glu.gladiator/com.unity3d.player.UnityPlayerProxyActivity
wait
grep -cE "condition \`class' not met|has died|NullReferenceException" cap.log
```

Two things that cost time here. Capture logcat continuously from before launch; a `logcat -d`
taken later sometimes returned a stale buffer on this setup. And don't filter by severity, since
Unity logs NREs at `I`.

The build is deterministic. Signed with the same key, this repo's build reproduces the APK that
was tested above byte for byte (146,498,512 B, sha256 `3bd718add1ead827...`).

## Limits

- 32-bit ARM only. Unity got Android ARM64 support in 2018.1, `libunity.so` is closed source,
  and every Blood & Glory release is `armeabi-v7a` only. On a 64-bit-only phone the install fails
  with `INSTALL_FAILED_NO_MATCHING_ABIS`.
- targetSdk 23 doesn't install on Android 15+ without `adb install --bypass-low-target-sdk-block`.
- Ads, push, GGN, cloud features and real purchases are gone for good. Progress is saved locally.
