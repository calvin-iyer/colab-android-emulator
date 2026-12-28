#!/usr/bin/env bash
# Runs ON the Colab VM: installs the Android SDK and boots N emulators without KVM.
# Usage: vm.sh <emulator-count> <system-image-package> <avd-name> <width>x<height> <dpi>
# Prints "READY <count>" or "FAILED <reason>" as its last line. Safe to re-run.
set -u
COUNT="$1"; IMAGE="$2"; NAME="$3"; SCREEN="$4"; DENSITY="$5"; BOOT_DEADLINE=1200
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

# The emulator's software CPU gets some instructions wrong. Repair it, then have every device prove it before it is used.
QEMU="$ANDROID_HOME/emulator/qemu/linux-x86_64/qemu-system-x86_64-headless"
if fault=$(python3 -I /content/repair_cpu.py "$QEMU" 2>&1); then say "software CPU repaired"; else say "software CPU not repaired: $fault"; fi
cat >/tmp/cpucheck.c <<'C'
/* Each instruction must give the same result with one register twice as with two registers holding the same value. */
#include <stdio.h>
#include <string.h>
static const short in[8] __attribute__((aligned(16))) = {1, -20, 300, 4000, -32768, 32767, 7, 30000};
static int bad;
#define CHECK(op) { char one[16], two[16]; \
  __asm__("movdqa %2,%%xmm1; movdqa %2,%%xmm2; movdqa %2,%%xmm3; " op " %%xmm1,%%xmm1; " op " %%xmm3,%%xmm2; " \
          "movdqu %%xmm1,%0; movdqu %%xmm2,%1" : "=m"(one), "=m"(two) : "m"(in) : "xmm1", "xmm2", "xmm3"); \
  if (memcmp(one, two, 16)) { printf("%s ", op); bad = 1; } }
int main(void) {
  CHECK("phaddw") CHECK("phaddd") CHECK("phaddsw") CHECK("phsubw") CHECK("phsubd") CHECK("phsubsw")
  puts(bad ? "wrong" : "sound");
  return 0;
}
C
gcc -static -O1 -mssse3 -o /content/cpucheck /tmp/cpucheck.c 2>/tmp/gcc.log || die "CPU test did not compile (see /tmp/gcc.log)"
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

# What this image can show, so a missing home screen is known before a test needs it.
describe() {
  local port="$1" packages home missing=""
  packages=$(timeout 60 adb -s "emulator-$port" shell pm list packages 2>/dev/null | tr -d '\r')
  home=$(timeout 60 adb -s "emulator-$port" shell cmd package query-activities --brief -a android.intent.action.MAIN -c android.intent.category.HOME 2>/dev/null)
  if [ -z "$packages" ] || [ -z "$home" ]; then echo "contents unknown"; return; fi
  # These answer as the home app too: a setup step, an empty stand-in and the Settings fallback.
  grep '/' <<<"$home" | grep -qvE 'sdksetup|fakesystemapp|FallbackHome|provision' || missing="launcher"
  grep -qx 'package:com.android.systemui' <<<"$packages" || missing="${missing:+$missing, }System UI"
  grep -qx 'package:com.android.settings' <<<"$packages" || missing="${missing:+$missing, }Settings"
  echo "$(ask "$port" 'getprop ro.build.flavor'), missing: ${missing:-nothing}"
}

boot() { # port; exit 0 once Android is fully up
  local port="$1" start=$SECONDS pid=""
  export ANDROID_AVD_HOME="/content/avd-$port"
  local settings="$IMAGE $NAME $SCREEN $DENSITY $(md5sum <"$QEMU")" running="qemu-system.*-port $port "
  if pgrep -f "$running" >/dev/null && [ "$(cat "$ANDROID_AVD_HOME/settings" 2>/dev/null)" != "$settings" ]; then
    say "$port: settings changed, booting a new emulator"
    pkill -9 -f "$running"
    for _ in {1..20}; do pgrep -f "$running" >/dev/null || break; sleep 1; done
  fi
  if ! pgrep -f "$running" >/dev/null; then
    rm -rf "$ANDROID_AVD_HOME"; mkdir -p "$ANDROID_AVD_HOME"
    echo no | timeout 60 avdmanager create avd -f -n "$NAME" -k "$IMAGE" >/dev/null 2>&1 || { say "$port: AVD creation failed"; return 1; }
    # The emulator ignores -dpi-device, so the density has to be in the AVD's own file.
    sed -i '/^hw\.lcd\.density/d' "$ANDROID_AVD_HOME/$NAME.avd/config.ini"
    echo "hw.lcd.density=$DENSITY" >>"$ANDROID_AVD_HOME/$NAME.avd/config.ini"
    echo "$settings" >"$ANDROID_AVD_HOME/settings"
    # One virtual core each: software emulation runs all virtual cores on one host thread.
    nohup emulator -port "$port" -avd "$NAME" -accel off -gpu swiftshader_indirect -no-window -no-audio -no-boot-anim \
      -no-snapshot -no-metrics -cores 1 -memory 3072 -skin "$SCREEN" >"/tmp/emulator-$port.log" 2>&1 </dev/null &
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
  # Bluetooth keeps restarting on the stock image and takes most of the only core.
  ask "$port" 'cmd bluetooth_manager disable' >/dev/null
  ask "$port" 'settings put global hide_error_dialogs 1; for k in window_animation_scale transition_animation_scale animator_duration_scale; do settings put global $k 0; done; am broadcast -a android.intent.action.CLOSE_SYSTEM_DIALOGS' >/dev/null
  timeout 30 adb -s "emulator-$port" unroot >/dev/null 2>&1; sleep 3
  timeout 60 adb -s "emulator-$port" wait-for-device
  sleep 2
  if ask "$port" 'dumpsys window | grep mCurrentFocus' | grep -q 'Not Responding'; then say "$port: a 'not responding' dialog is stuck on screen"; return 1; fi
  timeout 60 adb -s "emulator-$port" push /content/cpucheck /data/local/tmp/cpucheck >/dev/null 2>&1
  local cpu; cpu=$(ask "$port" '/data/local/tmp/cpucheck; rm -f /data/local/tmp/cpucheck')
  if [ "$cpu" != sound ]; then say "$port: the software CPU calculates wrongly, so test results would be wrong: ${cpu:-no answer}"; return 1; fi
  say "emulator-$port booted: $(describe "$port")"
}

# Ports 5600+ are outside the 5554-5585 range adb scans, so these serials never match an emulator on the user's PC.
say "booting $COUNT emulator(s), this takes several minutes"
pids=()
for ((i = 0; i < COUNT; i++)); do boot $((5600 + 2 * i)) & pids+=($!); done
up=0
for p in "${pids[@]}"; do wait "$p" && up=$((up + 1)); done
[ "$up" -eq "$COUNT" ] || die "$up of $COUNT emulators booted"
say "READY $up"
