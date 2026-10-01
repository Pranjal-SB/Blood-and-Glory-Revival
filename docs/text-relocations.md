# Text relocations

Why the 2012 native libraries don't load once the app targets SDK 23, and the byte edit that
fixes it.

## The problem

A text relocation is a relocation that writes into a read-only, executable segment. Android's
linker used to allow it by unprotecting the segment, applying the relocation and protecting it
again. Since Android 6 it refuses for 32-bit apps whose `targetSdkVersion` is 23 or higher. In
bionic's `linker.cpp` this is `DL_ERROR_AFTER(23, "has text relocations")`.

Three of Blood & Glory's libraries are marked with `DT_TEXTREL`: `libunity.so`, `libgwallet.so`
and `libngserv.so`. `libmono.so` is not.

That leaves a gap with no working value:

| targetSdkVersion | installs on Android 14 | libraries load |
|---|---|---|
| 22 or lower | no, `INSTALL_FAILED_DEPRECATED_SDK_VERSION` | yes, with a warning |
| 23 or higher | yes | no |

Both checks read the same value, and the thresholds sit right next to each other. Android 15
moves the install floor to 24, which doesn't help.

## How many relocations are actually affected

The tag says "this library has text relocations". It doesn't say how many. Mapping every
relocation's `r_offset` to its `PT_LOAD` segment and checking for `PF_W` gives:

| library | relocations | in a read-only segment |
|---|---|---|
| libunity.so | 21,859 | 12 |
| libgwallet.so | 647 | 1 |
| libngserv.so | 1,730 | 1 |

The 12 in libunity are two small tables of addresses embedded in `.text` (10 `R_ARM_RELATIVE`
and 2 `R_ARM_ABS32` for `__cxa_call_unexpected` and `__gnu_Unwind_Find_exidx`). They are data, not
instructions. libngserv's one lands in `.debug_str`.

## Why simply deleting the tag crashes

No standard tool touches `DT_TEXTREL`. `objcopy` and `patchelf` leave it alone. You can delete it
by hand from `.dynamic`, and then the linker stops refusing the library. But it also stops
unprotecting the segment before relocating, so those 12 writes hit read-only pages and the process
dies on load.

## The fix

Two edits per library, done by `patch_textrel` in `tools/apk.py`:

1. Remove the `DT_TEXTREL` entry from `.dynamic` by shifting the following entries up one slot.
   The trailing `DT_NULL` padding absorbs it. If `DT_FLAGS` has `DF_TEXTREL`, clear that too
   (none of these libraries have `DT_FLAGS`).
2. Set `PF_W` on the read-only executable `PT_LOAD`, so it's mapped read-write-execute from the
   start and the relocations have somewhere to land.

That comes to about 13 bytes per library. With the tag gone, the linker never re-protects the
segment, so the mapping stays RWX for the life of the process.

SELinux is the second gate. A private file mapping that is both writable and executable needs
`process:execmem`, and AOSP's policy grants that to every app domain at any target SDK. The old
route the linker used (`file:execmod`) is only allowed up to targetSdk 25, so the RWX mapping is
the one that keeps working.

The cost is that about 6 MB of libunity stays writable and executable. For a 2012 offline game
that seemed acceptable. It wouldn't be for anything that handles untrusted input.

## Things that don't help

- ReLinker and SoLoader. Both end up calling the system linker, which is where the refusal
  happens.
- Manifest flags, `extractNativeLibs`, `wrap.sh`, `LD_PRELOAD`. Nothing exempts a single library
  from the check.
- Staying at targetSdk 22 with `adb install --bypass-low-target-sdk-block`. That works, but only
  over adb, so tapping the APK to install it is out.

A custom in-process loader would also work. Glu's own proxy libraries are exactly that: a small
copy of the bionic linker inside `libunity.so`. But it is far more code and risk than 13 bytes.
