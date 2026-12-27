---
name: colab-android-emulator
description: Use when running Android emulators or instrumented tests (connectedDebugAndroidTest, Espresso, am instrument) on Google Colab instead of the local PC, setting up a Colab account for that, or fixing such a setup - no /dev/kvm, "System not responding" dialogs, tests landing on a local emulator, a VM still billing.
---

# Android emulators on Google Colab

Boots 1-2 headless Android 34 emulators on a Colab VM and exposes them to local `adb` and Gradle through an SSH tunnel. Colab VMs have no KVM, so this is software emulation: several times slower than a local emulator, but it works.

Use `scripts/colab-android.ps1` in this skill's folder for everything. Runs natively on Windows (PowerShell 7.3+); WSL is not needed. It has not been tested on macOS or Linux.

**Poor fit:** performance, animation, video, 3D or Play services tests, and large or frequent suites. Suggest a cloud VM with KVM for those.

## Account setup (once)

The user does steps 1 and 3; never ask them to paste the code or a password into the chat.

1. **Paid compute units.** Colab forbids SSH without a positive balance, and high-RAM VMs need a paid version: https://colab.research.google.com/signup (the CLI's README names Pro and Pro+; whether Pay As You Go is enough is untested). The VM used about 0.26 units per hour when measured.
2. **Check the PC.** Run `status`. The first run installs the Colab CLI and creates an SSH key, and names anything missing (`adb`, `uv`, OpenSSH). `Not signed in to Colab` is the expected result here for a new user.
3. **Sign in.** The user runs this in their own terminal, opens the link it prints, approves, and pastes the code back into that terminal:
   `pwsh -File "<skill folder>/scripts/colab-android.ps1" login`
4. Run `status` again. It should show the balance.

## Run tests

Tell the user that `start` spends compute units until `stop`. Run `start` and any long suite as background commands.

```powershell
$S = '<skill folder>/scripts/colab-android.ps1'
pwsh -File $S start            # about 8-15 min on a fresh VM
# Shell variables do not persist between agent tool calls, so set these in the same command as the tests:
$env:ANDROID_ADB_SERVER_PORT = 15037; $env:ANDROID_SERIAL = 'emulator-5600,emulator-5602'; $env:JAVA_TOOL_OPTIONS = '-Dddmlib.getprop.timeout.sec=60'; ./gradlew connectedDebugAndroidTest
pwsh -File $S stop             # ends billing
```

- **Before each test run**, run `status` and continue only if it says `Tunnel up` and lists every serial you are about to use. Otherwise run `tunnel`; if that fails, rerun `start`.
- **Serials:** Colab emulators are always 5600 and up. `emulator-5554` means a local emulator: the tunnel dropped and `adb` started a local server on the port. Gradle takes the comma-separated list; plain `adb` takes one, as in `adb -P 15037 -s emulator-5600 shell`.
- **Two emulators do not split the suite:** Gradle runs every test on each one. Use `-Emulators 1` and a single serial if one result is enough.
- **If `start` fails**, the VM may still be billing. Retry once as the table below says; if that fails too, run `stop` and report the error.
- **Finish** with `stop` whether tests passed or failed, unless the user wants the VM kept. Report the balance it prints. If it says STILL RUNNING, run it again.
- **Options:** `-Emulators 1`, `-Image`, `-Session`, `-Port`. Repeat a custom `-Session` or `-Port` on every later command.

## Decisions already tested

| Request or symptom | Answer |
|---|---|
| Use a T4 or A100 to go faster | No. The bottleneck is CPU emulation; the emulator's renderer would not start on a T4. The script's high-RAM CPU VM is also cheaper |
| No `/dev/kvm` | Expected. Do not hunt for a VM type that has it or try to get around the sandbox |
| More than 2 emulators | Capped at 2. Four failed in 2 of 3 runs |
| "System not responding" covers the app | Android's timeouts are too short for this speed. `vm.sh` sets `ro.hw_timeout_multiplier=20` and restarts the framework; hiding the dialog alone does not fix it |
| Gradle: `API level=1. Cannot install split APKs` or `ShellCommandUnresponsiveException getting properties` | `JAVA_TOOL_OPTIONS` above was not set. Android Gradle Plugin 8.1 and older ignore it (8.7+ has it); there, use `adb install` and `am instrument` |
| Tests hit their own timeouts | Lengthen the timeouts in the tests |
| `Colab VM did not respond` or `Upload failed` | Colab connections drop often. Rerun `start`; it reuses the VM |
| `VM setup failed` or `exceeded 35 minutes` | Run `stop`, then `start`: VM speed varies |

Evidence, untested cases and failed approaches: [references/limits.md](references/limits.md). Read it before changing `vm.sh`.
