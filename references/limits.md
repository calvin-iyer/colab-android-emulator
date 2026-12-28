# Evidence, limits and failed approaches

Measured in December 2026 from one Windows 11 PC, with `google-colab-cli` 0.8.1, emulator 37.3.10 and the Android 34
ATD x86_64 image (unless a row says otherwise) on Colab's 8 vCPU high-RAM CPU VM. Colab changes, so re-measure before relying on a number.

## What was tested

| Check | Result |
|---|---|
| Fresh VM to 2 emulators ready | 466 s, 556 s and 829 s on three VMs |
| `am instrument` tap test, 3 rounds on each of 2 emulators | 6 of 6 passed, 25-44 s each. A local emulator took 9 s |
| Gradle `connectedDebugAndroidTest`, 2 Espresso tests on each of 2 emulators | All passed in 3 of 3 runs, 180-286 s including build and installs. The last run was with the CPU repair, Bluetooth off and the adb address set |
| Both of the above with a wrong expected value | Failed, as they should |
| Killing the tunnel's `ssh` | Reconnected in 6 s |
| `tunnel` while a stray local `adb` server held the port | Replaced it and reached the Colab emulators |
| Stock image, `system-images;android-34;default;x86_64` | Ready in 530 s (1 emulator, fresh VM) and 580 s (2 emulators, on a VM that already had the SDK). Has a launcher, System UI and Settings |
| Two VMs at once on one account, under different session names | Both ran; `stop` in one project left the other running. 0.52 units per hour together |
| `start` again with another `--image` | Replaced both emulators on the same VM |
| `wm size 720x1280; wm density 320` on the stock image | Settings app and screenshot came out sharp at 720x1280. Opening Settings took 20-22 s, against 19-21 s at 320x480; a screenshot 14-17 s, against 12-17 s |
| `--screen 1080x2400 --density 420`, stock image, 1 emulator | Ready in 471 s on a fresh VM, and in 746 s on another with a second emulator running for part of that. Opening Settings for the first time took 46 s |
| `adb shell echo` through the tunnel | 3.1-3.5 s |
| Installing a 57 MB APK through the tunnel, twice | 120 s and 126 s |
| Cold start of one Flutter release app, stock image | 22-31 s before the CPU repair, when its images failed. After it, at 1080x2400: 5 of 5 starts drew every image, 8-19 s |
| `adb forward` and `adb reverse` | Both use ports on the VM. The script relays forwarded ports to the PC, not reversed ones |
| `flutter run` of a tiny debug app through the relay | Attached after 167 s, 30 s of it the install. A hot reload took 70 s |
| `flutter test integration_test`, one test with one tap | Passed in 337 s including build and install |
| A real Flutter game, about 7 hours on one VM | Launcher, notifications, permission dialogs, share sheet and pinning a home screen widget all worked. Waits needed about 5 times a phone's; five UI checks took 86 minutes |
| Bluetooth off, against on, 8 minutes after boot | Load 5 and falling, against 11 with Bluetooth still restarting |
| Compute units | 0.26 per hour while the VM runs, 0 after `stop` |

Not tested: a large suite, system images other than the two above and the Android 30 one below, two agents running `start` in one project at the same moment, apps with only ARM native libraries (the image is x86_64),
any plan other than Google AI Pro (so not AI Plus, AI Ultra, Colab Pro, Pro+ or Pay As You Go), networks that need a proxy (proxy settings are not passed on), and a real Colab VM from macOS or Linux (there, only
`tests/test_tunnel.py` has run, against a stand-in for Colab).

## Why each setting is there

- **`ANDROID_I_WANT_MY_TCG=yes`:** emulator 37+ refuses `-accel off` without it.
- **`-cores 1`:** software emulation ran all virtual cores on one host thread. Multi-threaded emulation did not boot in
  18 minutes.
- **`ro.hw_timeout_multiplier=20`, then a framework restart:** Android reads it when the framework starts. Without it,
  services time out, restart in a loop, and "System not responding" covers every app (0 of 5 taps passed; 5 of 5 after).
- **Emulator ports 5600+:** outside the range a local `adb` scans, so the serials cannot match a local emulator.
- **`ddmlib.getprop.timeout.sec=60`:** the Android Gradle Plugin allows `getprop` 2 s. It took 2.8-4.4 s here. On a
  timeout the plugin assumes API level 1 and refuses to install the app. Found in ddmlib 31.7.0 (plugin 8.7.0) and later,
  absent from 31.1.2 (plugin 8.1.2); versions between were not checked.
- **On Windows, its own `ssh.exe`:** Git's build treats `NUL` as a real file, so it remembers old host keys and rejects new VMs.
- **AVD named after the session:** `ro.boot.qemu.avd_name` then tells which VM an emulator is on. Serials are the same on every VM.
- **The emulator console is not tunnelled:** `adb emu` always connects to the console on the same port number as the serial, so
  two VMs would clash, and it would need the VM's console token in the user's home folder.
- **`cmd bluetooth_manager disable`:** Bluetooth aborts when it cannot start in time (`Can't start stack`), which it never can
  here, and Android restarts it for ever.
- **`ANDROID_ADB_SERVER_ADDRESS=127.0.0.1`:** adb then refuses to start a server (`cannot start server on remote host`). The name
  `localhost` does not have this effect.
- **The tunnel's own `_proxy` action:** `colab ssh --proxy-mode -s NAME` creates a VM when NAME is gone. When a VM deleted itself,
  the reconnecting tunnel got a new one, which billed for 10 minutes until it was noticed. `_proxy` runs the same command without
  that step, and the tunnel closes when its session no longer exists. Seen working on a real VM.
- **The relay for `adb forward`:** adb opens the port where its server runs, on the VM. Flutter picks a random one, so a fixed
  tunnel cannot cover it. The tunnel process asks adb for the list twice a second and opens the same ports on the PC.
- **`repair_cpu.py` and the CPU test in `vm.sh`:** see "Wrong maths in the software CPU" below.
- **A hard deadline on every Colab CLI call:** one call hung for 38 minutes. The CLI's `--timeout` only covers silence.

## Wrong maths in the software CPU

Emulator 37.3.10 is built on QEMU 2.12 (2018). Running 522 tests of SSE to SSE4.2, AES and MMX instructions, 400 inputs
each, on the VM's real CPU and in Android gave these differences:

| Instruction | Fault | State |
|---|---|---|
| `phaddw/d/sw`, `phsubw/d/sw` with one register as both operands | Upper half wrong: {1,20,300,4000} gives 21 4300 4321 8321 instead of 21 4300 21 4300 | Repaired by `repair_cpu.py`; all 12 forms then matched |
| `pcmpistrm`, `pcmpistri` in substring mode (12, 76) | Different result | Not repaired |
| `dpps` with all four products | Different result, probably rounding order (unverified) | Not repaired |

- **Effect:** Flutter's x86_64 engine has 25 such `phaddd`, two of them in the checksum of PNG data, so images failed with
  `Could not decompress image`. It has none of the instructions that are still wrong. Neither do Android's `libc`,
  `libart`, `libz` and `libhwui`; other libraries were not checked. x87 and SSE4a instructions were not tested.
- **Cause, seen in the emulator's machine code:** the routine stores half of the result in the first input, then reads the
  second input, which is the same register. QEMU fixed this in 2020 (`phadd*`) and 2022 (`phsub*`).
- **The repair** changes only the emulator copy on the VM. Every emulator must pass a test inside Android before `start`
  hands it out.

## The device clock can jump

Soon after boot, timing a command on the device with two `date` calls gave a negative duration in 4 of 9 tries (up to
-1.6 s). Twenty minutes later the clock held a steady 2 s behind the VM. Measure time with a monotonic clock, such as
`SystemClock.elapsedRealtime()`, not with the wall clock.

## No KVM

CPU and T4 VMs have no `/dev/kvm`, no virtualization CPU flags, and binder disabled in the kernel, which also rules out
Redroid. L4, G4, A100 and H100 VMs never became available, so they are unchecked.

## Open problems

### The preview emulator (QEMU 11) cannot be reached with adb

- **Issue:** `emulators;latest` 37.1.12 would replace the 2018 software CPU, and it can use several cores.
- **Evidence:** without KVM it started the stock Android 34 image, with 4 cores, as far as `system_server`. adb stayed
  `offline`; the emulator reset every connection to its adb port, although `adbd` was running in Android.
- **Tried:** ports 5610 and 5584; registering it with the adb server by hand; `adb connect`.
- **Suspected cause (unverified):** Google documents it for API level 37 and later only.
- **Next step:** try an API 37 image, or a later preview.

### Snapshots do not restore

- **Issue:** every fresh VM pays for a full cold boot. Keeping the SDK between sessions would save little: on four fresh VMs,
  everything before the boot took 38-74 s of 8-17 minutes.
- **Evidence:** saving works (1.9 GB in 5 s). Restoring logs `error while loading state for instance 0x0 of device 'ram'`
  and `Error -22 while loading VM state`, then cold boots.
- **Tried:** restoring with `-snapshot ready -no-snapshot-save`; then saving and restoring under identical flags, which
  had not booted after 734 s.
- **Suspected cause (unverified):** RAM layout differs between runs. The emulator also logs `File System is not ext4,
  disable QuickbootFileBacked feature`.
- **Next step:** retry from a new AVD on an ext4 filesystem.

### The emulator's renderer does not start on a T4

- **Issue:** `-gpu host` exits with `Could not start renderer`, so rendering stays on the CPU.
- **Evidence:** Vulkan finds the T4, then GL fails with `Failed to get EGL display` or `Failed to find exactly 1 GLES 2.x
  config: found 0`.
- **Tried:** NVIDIA vendor files, `EGL_PLATFORM=surfaceless` and `device`, `ANDROID_EGL_ON_EGL=1`, Xvfb with VirtualGL.
- **Suspected cause (unverified):** it needs window-capable GL configs, which NVIDIA offers only with a real X server.
- **Next step:** none worthwhile while the CPU is the bottleneck.

### The renderer draws stray dots in some gradients

- **Issue:** screenshots are not pixel-true. A three-colour radial gradient in a 20-line Flutter app shows a dotted arc at the
  middle colour. A local emulator draws it correctly.
- **Evidence:** OpenGL runs on SwiftShader 4.0.0.1, which the emulator selects for `-gpu swiftshader_indirect`. The arc lies
  where Flutter's gradient shader leaves a loop with `break` (from the project that found it, not checked here).
- **Tried:** `-gpu swangle_indirect`, which uses a newer SwiftShader. The first boot worked, but the emulator died while a
  Flutter app was opening. Two later boots, one of them on a new AVD, had not reached adb after 10 and 16 minutes.
  `-gpu lavapipe` selects the same OpenGL path, so it was not taken further.
- **Suspected cause (unverified):** a fault in that old SwiftShader version.
- **Next step:** try again when the emulator ships a newer SwiftShader.

### Four emulators on one VM are unreliable

- **Issue:** the script allows at most 2.
- **Evidence:** of three runs with 4 emulators, one booted but failed every test, one passed, and one booted only 2 of 4
  within 1200 s.
- **Tried:** one virtual core each, then the timeout multiplier.
- **Suspected cause (unverified):** Colab VMs vary in speed.
- **Next step:** compare the `VM:` line that `start` prints between runs, and boot emulators one after another.

### The Android 30 image does not finish booting

- **Issue:** `system-images;android-30;aosp_atd;x86` never booted on a 2 vCPU VM.
- **Evidence:** no boot after 1200 s with 1 virtual core, or 18 minutes with 2.
- **Next step:** try it on the 8 vCPU VM and look for a restarting `system_server` in `logcat`.
