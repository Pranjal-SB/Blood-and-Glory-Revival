# Play Blood & Glory 1.1.6 on BlueStacks

This guide restores the missing game data for Glu’s original English **Blood & Glory** (`com.glu.gladiator`) on Windows. The APK alone reached a **Connection Problem** screen while trying to download resources. With the matching expansion file in place, the game passed **Preparing…**, played the English intro, and rendered the opening fight.

## What you need

- **BlueStacks 5 with a Nougat 32-bit instance.** The successful setup used **Graphics engine mode → Compatibility** and **Graphics renderer → OpenGL**. [BlueStacks Nougat 32-bit setup](https://support.bluestacks.com/hc/en-us/articles/4407500559117-How-to-play-games-using-a-Nougat-32-bit-instance-on-BlueStacks-5)
- **Blood & Glory 1.1.6 as an XAPK.** The archive used here was the **139.8 MB XAPK** listed by APKPure. An XAPK is a ZIP archive that can contain both the installer and the game data. [APKPure 1.1.6 listing](https://apkpure.net/blood-glory/com.glu.gladiator/download)

## Install the APK and copy the data

1. Open the XAPK with a ZIP tool. In Windows File Explorer, you can rename a copy from `.xapk` to `.zip` and choose **Extract All**. Keep the two files listed below. Leave the `.obb` file itself intact.
2. Start your **Nougat 32-bit** instance and use **Install APK** on the BlueStacks sidebar to select `com.glu.gladiator.apk`. If the same 1.1.6 APK is already installed in that instance, go straight to the data import. [BlueStacks APK installation guide](https://support.bluestacks.com/hc/en-us/articles/360057712191-How-to-install-an-app-from-the-BlueStacks-Store-Play-Store-or-using-an-APK-on-BlueStacks-5)
3. From the BlueStacks home screen, open **System apps → Media Manager → Import From Windows**. Select `main.116.com.glu.gladiator.obb` and wait for the import to finish. The file took about two minutes to import in the tested setup. [BlueStacks Media Manager guide](https://support.bluestacks.com/hc/en-us/articles/360055684992-How-to-use-the-Media-Manager-on-BlueStacks-5)
4. Open **System apps → Settings → Storage**, scroll down, and choose **Explore**. Open **DCIM → SharedFolder**. Long-press the OBB to select it, then choose **⋮ → Copy to…**.
5. In the destination picker, open **⋮ → Show internal storage** if needed. Open the navigation drawer and select the emulated device’s internal storage. The device was labeled **ONEPLUS A5000** in the tested instance.
6. Open **Android → obb → com.glu.gladiator**, then select **Copy**. If the package folder is missing, use **⋮ → New folder** inside `obb` and name it exactly `com.glu.gladiator`. The finished path inside Android is `Android/obb/com.glu.gladiator/main.116.com.glu.gladiator.obb`.
7. Wait for the copy to finish, then launch **Blood and Glory**. Give the **Preparing…** screen time to finish on the first launch. Success looks like English subtitles in the intro followed by the opening arena scene.

## Verify your files

These hashes identify the files used in the successful setup. In PowerShell, run `Get-FileHash -Algorithm SHA256 -LiteralPath '.\filename'` from the folder containing a file and substitute its filename.

| File | Size in bytes | SHA-256 |
| --- | ---: | --- |
| APKPure XAPK | 146,585,317 | `235f9e5fbc3cedd9d735596058c07144d633c629abb0e971ebd11142346a2030` |
| `com.glu.gladiator.apk` | 14,901,065 | `d7a0b4db0a4c662210af68ffbc3240bf70e2044ec53db7363686966ef0dc9763` |
| `main.116.com.glu.gladiator.obb` | 131,667,125 | `d4649fdc64bf83083570ca120afd05a94d4a9fb717b36aa37a4148e7efdf5569` |

## If the resource error returns

- Check that the APK and OBB are in the same BlueStacks instance. In Android’s file browser, open the final folder and confirm that the OBB is there with its exact filename. The import folder is only a staging location.
- Close the game from **Recent apps** and reopen it after confirming the copy is complete.
- A Google Play account was already signed in during the successful test. Signing in alone left the resource error in place, and a signed-out setup has yet to be tested.

The test reached the opening arena scene. Combat controls, later fights, and other emulator versions are unverified. If you reproduce the setup, share your BlueStacks version, renderer, and the furthest screen you reached in an issue.

## Related project

Blood & Glory Revival documents a patch that turns the same 1.1.6 APK and OBB into a single offline APK for Android devices with 32-bit ARM support. Both file hashes above match the project’s documented inputs. [Blood & Glory Revival on GitHub](https://github.com/Pranjal-SB/Blood-and-Glory-Revival)
