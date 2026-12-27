# Android emulators on Google Colab

An [agent skill](https://agentskills.io) and PowerShell script that boot Android 34 emulators on a Google Colab VM and
connect them to `adb` and Gradle on your Windows PC.

Colab VMs have no KVM, so Android runs in software emulation: slower than a local emulator, but good enough for occasional
functional UI tests. It does not suit performance, animation, video or 3D tests, or large suites. The GPU is not used.

## Requirements

- Windows with PowerShell 7.3+, its OpenSSH client, [uv](https://docs.astral.sh/uv/), and `adb` on `PATH`
- Android Gradle Plugin 8.7+ if you test through Gradle
- A paid Colab account with compute units. Colab
  [does not allow SSH](https://research.google.com/colaboratory/faq.html) without a positive balance

The script uses Google's [Colab CLI](https://github.com/googlecolab/google-colab-cli), which does not officially support
Windows. The version it installs worked in testing.

## Install as a Claude Code skill

```powershell
git clone https://github.com/calvin-iyer/colab-android-emulator "$HOME\.claude\skills\colab-android-emulator"
```

Then ask, for example, "run my instrumented tests on Colab".

## Use without an agent

From this folder:

```powershell
./scripts/colab-android.ps1 login    # once: open the link it prints, approve, paste the code back
./scripts/colab-android.ps1 start    # 2 emulators, about 8-15 minutes; billing starts
# Paste the $env: settings it prints, then run your tests from your project:
./gradlew connectedDebugAndroidTest
./scripts/colab-android.ps1 stop     # billing ends
```

| Command | Does |
|---|---|
| `login` | Signs in to Colab and shows your balance |
| `start` | Creates the VM, boots the emulators, opens the tunnel. Safe to repeat |
| `tunnel` | Reopens the tunnel to a VM that is still running |
| `status` | Shows sessions, balance and connected emulators |
| `stop` | Closes the tunnel and deletes the VM |

**Always set the variables it prints.** If the tunnel is down, `adb` quietly starts a local server on the same port, and
without `ANDROID_SERIAL` your tests could run on an emulator on your PC.

## What it leaves on your PC

- `%LOCALAPPDATA%\colab-android-emulator`: the Colab CLI and tunnel files
- `~\.ssh\id_ed25519_colab`: an SSH key with no passphrase, used only for these VMs
- Your Colab login, in Windows Credential Manager

Measurements, open problems and what did not work: [references/limits.md](references/limits.md).

## Credit

The pattern of renting a Colab VM through a self-healing SSH tunnel comes from
[alesha-pro/tools](https://github.com/alesha-pro/tools/tree/main/colab-g4-glm53). Not affiliated with Google.

[MIT licence](LICENSE)
