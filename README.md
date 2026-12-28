# Android emulators on Google Colab

[![Sponsor on GitHub](https://img.shields.io/badge/Sponsor-GitHub-EA4AAA?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/calvin-iyer)
[![Buy me a coffee](https://img.shields.io/badge/Buy%20me%20a%20coffee-support-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/calvin.iyer)

An [agent skill](https://agentskills.io) and Python script that boot Android 34 emulators on a Google Colab VM and
connect them to `adb` and Gradle on your Windows, macOS or Linux computer.

Colab VMs have no KVM, so Android runs in software emulation: slower than a local emulator, but good enough for occasional
functional UI tests. It does not suit performance, animation, video or 3D tests, or large suites. The GPU is not used.

**Can your own computer run emulators?** On Windows, use the sister skill
[local-android-emulators](https://github.com/calvin-iyer/local-android-emulators) first. It is faster and costs nothing, gives
every coding agent its own emulator, and suggests this Colab skill when your PC has no room for another one.

## Requirements

- [uv](https://docs.astral.sh/uv/), an OpenSSH client, and `adb` on `PATH`
- Android Gradle Plugin 8.7+ if you test through Gradle
- A Colab account with compute units, from a Google AI subscription or a paid Colab plan. Colab
  [does not allow SSH](https://research.google.com/colaboratory/faq.html) without a positive balance

The script uses Google's [Colab CLI](https://github.com/googlecolab/google-colab-cli), which officially supports Linux
and macOS. The version installed here also worked on Windows.

**What has been tested:** full runs on real Colab VMs from Windows 11. On macOS and Linux, the
[automated tests](tests/test_tunnel.py) cover the script and its SSH tunnel against a stand-in for Colab; a run on a real
Colab VM from those systems has not been done yet.

### You may already have the compute units

If you pay for a Google AI plan, Colab compute units are
[included with the plan](https://one.google.com/about/google-ai-plans/) at no extra cost:

| Plan | Compute units per month | Used with this skill |
|---|---|---|
| Google AI Plus | 50 | Untested |
| Google AI Pro | 200 | Yes |
| Google AI Ultra | 1,000 or 2,000, depending on the tier | Untested |

The VM used 0.26 units per hour when measured, so 200 units is roughly 770 hours if you use Colab for nothing else.

For AI Pro, [Google says](https://support.google.com/googleone/answer/14534406) the units are only for people aged 18 or
over in the countries it lists, go to the family plan manager only, and are not part of trial memberships. Check your
balance with `status` before relying on them. Without a Google AI plan, you need a
[paid Colab plan](https://colab.research.google.com/signup).

## Install in Claude Code

```
/plugin install colab-android-emulator --marketplace calvin-iyer/colab-android-emulator
```

To use it as a plain skill instead, copy this repository into `~/.claude/skills/colab-android-emulator`.

Then ask, for example, "run my instrumented tests on Colab".

## Use without an agent

From this folder:

```bash
uv run --locked scripts/colab_android.py login    # once: open the link it prints, approve, paste the code back
uv run --locked scripts/colab_android.py start --max-hours 3    # 2 emulators, about 8-17 minutes; billing starts
# Paste the environment variables it prints, then run your tests from your project:
./gradlew connectedDebugAndroidTest
uv run --locked scripts/colab_android.py stop     # billing ends
```

| Command | Does |
|---|---|
| `login` | Signs in to Colab and shows your balance |
| `start` | Creates the VM, boots the emulators, opens the tunnel. Safe to repeat |
| `tunnel` | Reopens the tunnel to a VM that is still running |
| `status` | Shows sessions, balance and connected emulators |
| `stop` | Closes the tunnel and deletes the VM |

Each project folder gets its own Colab session and local port, so run every command for a VM from the same folder, or name
the session yourself with `--session`. From another folder, use the full path of this one:
`uv run --locked --project <this folder> <this folder>/scripts/colab_android.py start`.

The default image has no home screen, notification shade or Settings app. For those, use
`--image "system-images;android-34;default;x86_64"`. The screen is 320x480 unless you pass, for example,
`--screen 1080x2400 --density 420`. `flutter run`, Flutter integration tests and
`adb forward` work through the tunnel; `adb reverse` and `adb emu` do not. [SKILL.md](SKILL.md) has the details.

**Always set the variables it prints.** Without the address, `adb` quietly starts a local server when the tunnel is down, and
without `ANDROID_SERIAL` your tests could run on an emulator on your own computer.

On Linux you need a keyring, or the login cannot be saved.

## What it leaves on your computer

- Tunnel files and an SSH key used only for these VMs, in `%LOCALAPPDATA%\colab-android-emulator` on Windows or
  `~/.local/state/colab-android-emulator` elsewhere
- Google's Colab CLI, in a `.venv` folder inside this one. Every package is pinned by hash in `uv.lock`
- Your Colab login, which Google's CLI keeps in the system's credential store

It sends nothing to its author and has no analytics. It talks to Google Colab under your own login, and to PyPI
once to fetch the pinned packages.

Measurements, open problems and what did not work: [references/limits.md](references/limits.md).

## Credit

The pattern of renting a Colab VM through a self-healing SSH tunnel comes from
[alesha-pro/tools](https://github.com/alesha-pro/tools/tree/main/colab-g4-glm53). Not affiliated with Google.

[MIT licence](LICENSE)
