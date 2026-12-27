# Android emulators on Google Colab

[![Sponsor on GitHub](https://img.shields.io/badge/Sponsor-GitHub-EA4AAA?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/calvin-iyer)
[![Buy me a coffee](https://img.shields.io/badge/Buy%20me%20a%20coffee-support-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/calvin.iyer)

An [agent skill](https://agentskills.io) and Python script that boot Android 34 emulators on a Google Colab VM and
connect them to `adb` and Gradle on your Windows, macOS or Linux computer.

Colab VMs have no KVM, so Android runs in software emulation: slower than a local emulator, but good enough for occasional
functional UI tests. It does not suit performance, animation, video or 3D tests, or large suites. The GPU is not used.

## Requirements

- [uv](https://docs.astral.sh/uv/), an OpenSSH client, and `adb` on `PATH`
- Android Gradle Plugin 8.7+ if you test through Gradle
- A paid Colab account with compute units. Colab
  [does not allow SSH](https://research.google.com/colaboratory/faq.html) without a positive balance

The script uses Google's [Colab CLI](https://github.com/googlecolab/google-colab-cli), which officially supports Linux
and macOS. The version installed here also worked on Windows.

**What has been tested:** full runs on real Colab VMs from Windows 11. On macOS and Linux, the
[automated tests](tests/test_tunnel.py) cover the script and its SSH tunnel against a stand-in for Colab; a run on a real
Colab VM from those systems has not been done yet.

## Install in Claude Code

```
/plugin install colab-android-emulator --marketplace calvin-iyer/colab-android-emulator
```

Or as a plain skill:

```bash
git clone https://github.com/calvin-iyer/colab-android-emulator ~/.claude/skills/colab-android-emulator
```

Then ask, for example, "run my instrumented tests on Colab".

## Use without an agent

From this folder:

```bash
uv run scripts/colab_android.py login    # once: open the link it prints, approve, paste the code back
uv run scripts/colab_android.py start    # 2 emulators, about 8-15 minutes; billing starts
# Paste the environment variables it prints, then run your tests from your project:
./gradlew connectedDebugAndroidTest
uv run scripts/colab_android.py stop     # billing ends
```

| Command | Does |
|---|---|
| `login` | Signs in to Colab and shows your balance |
| `start` | Creates the VM, boots the emulators, opens the tunnel. Safe to repeat |
| `tunnel` | Reopens the tunnel to a VM that is still running |
| `status` | Shows sessions, balance and connected emulators |
| `stop` | Closes the tunnel and deletes the VM |

**Always set the variables it prints.** If the tunnel is down, `adb` quietly starts a local server on the same port, and
without `ANDROID_SERIAL` your tests could run on an emulator on your own computer.

On Linux without a keyring the login cannot be saved. Sign in with gcloud as the
[Colab CLI describes](https://github.com/googlecolab/google-colab-cli), and set `COLAB_ANDROID_AUTH=adc`. This route is
untested.

## What it leaves on your computer

- The Colab CLI and tunnel files, in `%LOCALAPPDATA%\colab-android-emulator` on Windows or
  `~/.local/state/colab-android-emulator` elsewhere
- `~/.ssh/id_ed25519_colab`: an SSH key with no passphrase, used only for these VMs
- Your Colab login, in the system's credential store

Measurements, open problems and what did not work: [references/limits.md](references/limits.md).

## Credit

The pattern of renting a Colab VM through a self-healing SSH tunnel comes from
[alesha-pro/tools](https://github.com/alesha-pro/tools/tree/main/colab-g4-glm53). Not affiliated with Google.

[MIT licence](LICENSE)
