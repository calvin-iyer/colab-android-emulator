#!/usr/bin/env bash
# Runs ON the Colab VM: installs the Android SDK and boots N emulators without KVM.
# Usage: vm.sh <emulator-count> <system-image-package>
# Prints "READY <count>" or "FAILED <reason>" as its last line. Safe to re-run.
set -u
COUNT="$1"; IMAGE="$2"; BOOT_DEADLINE=1200
export ANDROID_I_WANT_MY_TCG=yes # emulator 37+ refuses "-accel off" without this
export ANDROID_HOME=/content/sdk ANDROID_SDK_ROOT=/content/sdk
export PATH="$ANDROID_HOME/cmdline-tools/latest/bin:$ANDROID_HOME/platform-tools:$ANDROID_HOME/emulator:$PATH"
say() { echo "[${SECONDS}s] $*"; }
die() { say "FAILED $*"; exit 1; }

say "VM: $(nproc) vCPU, $(sed -n 's/^model name[^:]*: //p' /proc/cpuinfo | head -1)"
mkdir -p "$ANDROID_HOME/cmdline-tools"
if [ ! -x "$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" ]; then
  say "installing system libraries and SDK tools"
  export DEBIAN_FRONTEND=noninteractive
  { timeout 240 apt-get -qq update && timeout 300 apt-get -qq install -y libpulse0 libnss3 libxcomposite1 libxcursor1 \
    libxi6 libxtst6 libxkbfile1 libxdamage1 libasound2t64 libgl1; } >/tmp/apt.log 2>&1 || die "apt (see /tmp/apt.log)"
  rm -rf /tmp/clt
  timeout 180 curl -fsSLo /tmp/clt.zip https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip \
    && echo "2d2d50857e4eb553af5a6dc3ad507a17adf43d115264b1afc116f95c92e5e258  /tmp/clt.zip" | sha256sum -c --quiet \
    && python3 -m zipfile -e /tmp/clt.zip /tmp/clt && chmod +x /tmp/clt/cmdline-tools/bin/* \
    && mv /tmp/clt/cmdline-tools "$ANDROID_HOME/cmdline-tools/latest" || die "command-line tools download"
fi
yes 2>/dev/null | timeout 120 sdkmanager --licenses >/dev/null 2>&1
timeout 600 sdkmanager platform-tools emulator "$IMAGE" >/tmp/sdk.log 2>&1 || die "sdkmanager (see /tmp/sdk.log)"
timeout 30 adb start-server >/dev/null 2>&1

ask() { timeout 15 adb -s "emulator-$1" shell "$2" 2>/dev/null | tr -d '\r'; }

# Android's service and watchdog timeouts assume a fast CPU. Without this they fire during boot: core services
# restart in a loop and a "System not responding" dialog covers every app. The property is read when the
# framework starts, so set it as soon as adb answers and restart the framework.
stretch_timeouts() {
  local port="$1"
  timeout 30 adb -s "emulator-$port" root >/dev/null 2>&1; sleep 3
  timeout 60 adb -s "emulator-$port" wait-for-device
  ask "$port" 'setprop ro.hw_timeout_multiplier 20; stop; setprop sys.boot_completed 0; start'
  [ "$(ask "$port" 'getprop ro.hw_timeout_multiplier')" = 20 ]
}

boot() { # port; exit 0 once Android is fully up
  local port="$1" start=$SECONDS pid=""
  export ANDROID_AVD_HOME="/content/avd-$port"
  if ! pgrep -f "qemu-system.*-port $port " >/dev/null; then
    rm -rf "$ANDROID_AVD_HOME"; mkdir -p "$ANDROID_AVD_HOME"
    echo no | timeout 60 avdmanager create avd -f -n t -k "$IMAGE" >/dev/null 2>&1 || { say "$port: AVD creation failed"; return 1; }
    # One virtual core each: software emulation runs all virtual cores on one host thread.
    nohup emulator -port "$port" -avd t -accel off -gpu swiftshader_indirect -no-window -no-audio -no-boot-anim \
      -no-snapshot -no-metrics -cores 1 -memory 3072 -skin 320x480 >"/tmp/emulator-$port.log" 2>&1 </dev/null &
    pid=$!
  fi
  local stretched=""
  [ "$(ask "$port" 'getprop ro.hw_timeout_multiplier')" = 20 ] && stretched=1
  until [ -n "$stretched" ] && [ "$(ask "$port" 'getprop sys.boot_completed')" = 1 ]; do
    if [ -z "$stretched" ] && [ "$(ask "$port" 'echo up')" = up ]; then
      stretch_timeouts "$port" && stretched=1 && say "$port: timeouts stretched, framework restarting"
    fi
    [ -z "$pid" ] || kill -0 "$pid" 2>/dev/null || { say "$port: emulator exited (see /tmp/emulator-$port.log)"; return 1; }
    [ $((SECONDS - start)) -lt "$BOOT_DEADLINE" ] || { say "$port: no boot in ${BOOT_DEADLINE}s"; return 1; }
    sleep 5
  done
  ask "$port" 'settings put global hide_error_dialogs 1; for k in window_animation_scale transition_animation_scale animator_duration_scale; do settings put global $k 0; done; am broadcast -a android.intent.action.CLOSE_SYSTEM_DIALOGS' >/dev/null
  timeout 30 adb -s "emulator-$port" unroot >/dev/null 2>&1; sleep 3
  timeout 60 adb -s "emulator-$port" wait-for-device
  sleep 2
  if ask "$port" 'dumpsys window | grep mCurrentFocus' | grep -q 'Not Responding'; then say "$port: a 'not responding' dialog is stuck on screen"; return 1; fi
  say "emulator-$port booted"
}

# Ports 5600+ are outside the 5554-5585 range adb scans, so these serials never match an emulator on the user's PC.
say "booting $COUNT emulator(s), this takes several minutes"
pids=()
for ((i = 0; i < COUNT; i++)); do boot $((5600 + 2 * i)) & pids+=($!); done
up=0
for p in "${pids[@]}"; do wait "$p" && up=$((up + 1)); done
[ "$up" -eq "$COUNT" ] || die "$up of $COUNT emulators booted"
say "READY $up"
