---
name: colab-android-emulator
description: Use when running Android emulators or instrumented tests (connectedDebugAndroidTest, Espresso, am instrument) on Google Colab instead of the local computer, setting up a Colab account for that, or fixing such a setup - no /dev/kvm, "System not responding" dialogs, tests landing on a local emulator, a VM still billing.
---

# Android emulators on Google Colab

Boots 1-2 headless Android 34 emulators on a Colab VM and exposes them to local `adb` and Gradle through an SSH tunnel. Colab VMs have no KVM, so this is software emulation: several times slower than a local emulator, but it works.

Use `scripts/colab_android.py` in this skill's folder for everything: `uv run --locked --project "${CLAUDE_SKILL_DIR}" "${CLAUDE_SKILL_DIR}/scripts/colab_android.py" <action>`. If that variable appears unexpanded here, put this skill's folder in its place. Works natively on Windows; WSL is not needed. On macOS and Linux only the script and tunnel have been tested, not a run on a real Colab VM: tell those users so.

**Poor fit:** performance, animation, video, 3D or Play services tests, apps with only ARM native libraries (the image is x86_64), and large or frequent suites. Suggest a cloud VM with KVM for those.

**The default image has no home screen, System UI (status bar, notification shade) or Settings app.** It is smaller and meant for tests that stay inside the app. For home screen widgets, notifications or Settings, use `start --image "system-images;android-34;default;x86_64"`, which has all three. Neither image has Play services. `start` prints what the image lacks.

## Account setup (once)

The user does steps 1 and 3; never ask them to paste the code or a password into the chat.

1. **Compute units.** Colab forbids SSH without a positive balance. Ask whether the user pays for a Google AI plan before suggesting they buy anything: units are included with the plan (per month: AI Plus 50, AI Pro 200, AI Ultra 1,000 or 2,000 by tier; https://one.google.com/about/google-ai-plans/). Only AI Pro has been used with this skill. Google excludes AI Pro trials, family members other than the plan manager, under-18s and unlisted countries: https://support.google.com/googleone/answer/14534406. Otherwise they need a paid Colab plan: https://colab.research.google.com/signup (the CLI's README names Pro and Pro+ for high-RAM VMs; those and Pay As You Go are untested here). The VM used about 0.26 units per hour when measured.
2. **Check the computer.** Run `status`. The first run sets up Google's Colab CLI and makes an SSH key used only for these VMs, and names anything missing (`adb`, OpenSSH). `Not signed in to Colab` is the expected result here for a new user. If `uv` is missing: https://docs.astral.sh/uv/getting-started/installation/
3. **Sign in.** The user runs this in their own terminal, opens the link it prints, approves, and pastes the code back into that terminal. Give them the real path:
   `uv run --locked --project "${CLAUDE_SKILL_DIR}" "${CLAUDE_SKILL_DIR}/scripts/colab_android.py" login`
4. Run `status` again. It should show the balance.

## Run tests

Tell the user that `start` spends compute units until `stop`. Pass `--max-hours N` with a generous N, so that a forgotten VM deletes itself even if this computer is off; run `start --max-hours N` again to change it. Run `start` (8-17 minutes on a fresh VM) and any long suite as background commands.

1. `start`
2. Run the tests. Variables do not persist between agent tool calls, so set them in the same command. `start` prints them ready to paste, with the port it chose:
   ```bash
   export ANDROID_ADB_SERVER_ADDRESS=127.0.0.1 ANDROID_ADB_SERVER_PORT=<port> ANDROID_SERIAL=emulator-5600,emulator-5602 JAVA_TOOL_OPTIONS=-Dddmlib.getprop.timeout.sec=60; ./gradlew connectedDebugAndroidTest
   ```
   ```powershell
   $env:ANDROID_ADB_SERVER_ADDRESS = '127.0.0.1'; $env:ANDROID_ADB_SERVER_PORT = <port>; $env:ANDROID_SERIAL = 'emulator-5600,emulator-5602'; $env:JAVA_TOOL_OPTIONS = '-Dddmlib.getprop.timeout.sec=60'; ./gradlew connectedDebugAndroidTest
   ```
3. `stop`, which ends billing

- **Other work may be using the same Colab account.** Run every command from the user's project folder: each project (nearest folder with `.git`) gets its own session name and port. Two agents in one project must each pass their own `--session` on every command, or they share a VM. Never stop a session you did not start.
- **Before each test run**, run `status` and continue only if it says `Tunnel up` and lists every serial you are about to use. Otherwise run `tunnel`; if that fails, rerun `start`.
- **Serials:** Colab emulators are always 5600 and up. `emulator-5554` means a local emulator: the tunnel dropped and `adb` started a local server on the port. Gradle takes the comma-separated list; plain `adb` takes one, as in `adb -H 127.0.0.1 -P <port> -s emulator-5600 shell`. Keep `-H 127.0.0.1` (or the address variable): with it, `adb` fails when the tunnel is down instead of starting a local server.
- **Two emulators do not split the suite:** Gradle runs every test on each one. Use `--emulators 1` and a single serial if one result is enough.
- **If `start` fails**, the VM may still be billing. Retry once as the table below says; if that fails too, run `stop` and report the error.
- **Finish** with `stop` whether tests passed or failed, unless the user wants the VM kept. Report the balance it prints. If it fails or says STILL RUNNING, run it again until `status` no longer lists your session.
- **For other programs:** `status --json` prints one line with `session`, `running`, `other_sessions`, `tunnel_up`, `port`, `serials`, `balance`, `started_at` and `stops_at` (Unix seconds or null). Do not parse the plain text.
- **Options:** `--emulators`, `--image`, `--screen`, `--density`, `--session`, `--port`. Repeat a custom `--session` on every later command; the port is remembered while the tunnel is open. Running `start` again with another image, screen or density replaces the emulators on the same VM.
- **Screen:** 320x480 at 160 dpi, smaller than any current phone. For a phone-sized one, pass for example `--screen 1080x2400 --density 420` to `start`. On a running emulator, `adb ... shell "wm size 720x1280; wm density 320"` works without a reboot, but only up to 3 times the starting size (960x1440 by default).
- **Slow:** allow at least 5 times the waits a phone needs. Time things on the user's computer: the device clock can jump backwards.
- **Already changed on the device:** Bluetooth is off, all three animation scales are 0 and `hide_error_dialogs` is 1. Tests about Bluetooth, animations or "isn't responding" dialogs must set their own values.

## Without Gradle

Install and drive the app with plain `adb`: `install`, `shell am start`, `shell input`, `exec-out screencap -p`. Filter `logcat` on the user's computer: the device's `grep` has crashed on it.

**Flutter:** with the variables `start` prints, `flutter run -d emulator-5600` (with hot reload) and `flutter test integration_test -d emulator-5600` work. Expect minutes: a tiny app took 3 to attach, and one integration test took 6. A debug build can exceed the app's own time limits, so those may need lengthening for this run.

- **`adb forward` works:** the tunnel opens the same port on the user's computer within a second or so. If that port is taken there, the tunnel's log says so.
- **`adb reverse` does not:** it reaches the VM, not the user's computer.
- **`adb emu ...` fails** (`could not connect to TCP port 5600`), because the emulator's console is not tunnelled. Before anything destructive, check that the emulator is yours: read its AVD name, which is the session name: `adb -H 127.0.0.1 -P <port> -s emulator-5600 shell getprop ro.boot.qemu.avd_name`.
- **Screenshots are not pixel-true.** The software renderer draws stray dots in three-colour Flutter gradients. Do not report those as an app bug, and do not compare with images from another device.

## Decisions already tested

| Request or symptom | Answer |
|---|---|
| Use a T4 or A100 to go faster | No. The bottleneck is CPU emulation; the emulator's renderer would not start on a T4. The script's high-RAM CPU VM is also cheaper |
| No `/dev/kvm` | Expected. Do not hunt for a VM type that has it or try to get around the sandbox |
| More than 2 emulators | Capped at 2. Four failed in 2 of 3 runs |
| "System not responding" covers the app | Android's timeouts are too short for this speed. `vm.sh` sets `ro.hw_timeout_multiplier=20` and restarts the framework; hiding the dialog alone does not fix it |
| Gradle: `API level=1. Cannot install split APKs` or `ShellCommandUnresponsiveException getting properties` | `JAVA_TOOL_OPTIONS` above was not set. Android Gradle Plugin 8.7+ supports it, 8.1 and older do not, and versions between are unchecked. Without it, use `adb install` and `am instrument` |
| Tests hit their own timeouts | Lengthen the timeouts in the tests |
| `Not signed in` right after signing in (Linux) | No keyring to save the login. The user unlocks or installs one, then runs `login` again |
| `There is no session ... nothing to connect to` | The VM is gone: `--max-hours`, `stop`, or Colab took it back. Run `start` for a new one |
| `Colab did not allocate a VM` | Run `status`. If it shows no session, nothing is billing; try `start` again later |
| `Colab VM did not respond` or `Upload failed` | Colab connections drop often. Rerun `start`; it reuses the VM |
| `Tunnel did not come up` | Run `tunnel` again, then read the log it names |
| `Port ... is already in use` | Leave out `--port` and one is chosen, or pass another. Use the one it prints in `ANDROID_ADB_SERVER_PORT` |
| `There is no session ..., so nothing was stopped` | You are in another folder than when you ran `start`, or it was already stopped. Compare the names it lists with the one `start` printed |
| `the software CPU calculates wrongly` | The emulator was refused because its results could not be trusted. Google probably changed the emulator, so the repair in `repair_cpu.py` no longer fits: run `stop` and report it. Do not bypass the check |
| `VM setup failed` or `exceeded 35 minutes` | Run `stop`, then `start`: VM speed varies |

Evidence, untested cases and failed approaches: [references/limits.md](references/limits.md). Read it before changing `vm.sh`.
