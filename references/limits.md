# Evidence, limits and failed approaches

Measured in December 2026 from one Windows 11 PC, with `google-colab-cli` 0.8.1, emulator 37.3.10 and the Android 34
ATD x86_64 image on Colab's 8 vCPU high-RAM CPU VM. Colab changes, so re-measure before relying on a number.

## What was tested

| Check | Result |
|---|---|
| Fresh VM to 2 emulators ready | 466 s, 556 s and 829 s on three VMs |
| `am instrument` tap test, 3 rounds on each of 2 emulators | 6 of 6 passed, 25-44 s each. A local emulator took 9 s |
| Gradle `connectedDebugAndroidTest`, 2 Espresso tests on each of 2 emulators | All passed in 2 of 2 runs, 180 s and 286 s including build and installs |
| Both of the above with a wrong expected value | Failed, as they should |
| Killing the tunnel's `ssh` | Reconnected in 6 s |
| `tunnel` while a stray local `adb` server held the port | Replaced it and reached the Colab emulators |
| Compute units | 0.26 per hour while the VM runs, 0 after `stop` |

Not tested: a real app or large suite, other system images, apps with only ARM native libraries (the image is x86_64),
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
- **A hard deadline on every Colab CLI call:** one call hung for 38 minutes. The CLI's `--timeout` only covers silence.

## No KVM

CPU and T4 VMs have no `/dev/kvm`, no virtualization CPU flags, and binder disabled in the kernel, which also rules out
Redroid. L4, G4, A100 and H100 VMs never became available, so they are unchecked.

## Open problems

### Snapshots do not restore

- **Issue:** every fresh VM pays for a full cold boot.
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
