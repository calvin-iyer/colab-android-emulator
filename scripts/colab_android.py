"""Run Android emulators on a Google Colab VM and drive them with local adb/Gradle.

  login   Sign in to Colab. Interactive: a person must run it in a real terminal.
  start   Create the VM, boot the emulators, open the tunnel. Safe to repeat. Bills until 'stop'.
  tunnel  Reopen the tunnel to a VM that is still running.
  status  Show sessions, balance and connected emulators.
  stop    Close the tunnel and delete the VM.

Usage, from the folder with pyproject.toml: uv run --locked scripts/colab_android.py start
"""

import argparse
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

WINDOWS = os.name == "nt"
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SIGNUP = "https://colab.research.google.com/signup"
FIRST_EMULATOR_PORT = 5600  # must match vm.sh
GIVE_UP_AFTER = 900  # seconds without a working tunnel, for example because Colab reclaimed the VM

# Kept outside the skill folder, so updating or reinstalling the skill cannot orphan a running tunnel.
if os.environ.get("COLAB_ANDROID_STATE"):
    STATE = Path(os.environ["COLAB_ANDROID_STATE"])
elif WINDOWS:
    STATE = Path(os.environ["LOCALAPPDATA"]) / "colab-android-emulator"
else:
    STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "colab-android-emulator"
# The Colab CLI, installed by 'uv run --locked' next to this Python. Tests replace it with a script.
COLAB = [str(Path(sys.executable).parent / ("colab.exe" if WINDOWS else "colab"))]
if os.environ.get("COLAB_ANDROID_FAKE_CLI"):
    COLAB = [sys.executable, os.environ["COLAB_ANDROID_FAKE_CLI"]]
KEY = STATE / "ssh_key"  # made for these VMs only; never one of the user's own keys
THIS = f'uv run --locked --project "{ROOT}" "{HERE / "colab_android.py"}"'


class Fail(Exception):
    pass


def openssh(name):
    # On Windows, not whatever is on PATH: Git's ssh treats NUL as a real file and then rejects each new VM's host key.
    if WINDOWS:
        path = Path(os.environ["SystemRoot"]) / "System32/OpenSSH" / f"{name}.exe"
        found = str(path) if path.exists() else None
    else:
        found = shutil.which(name)
    if not found:
        raise Fail(f"OpenSSH client ({name}) not found" + (": Settings > Optional features" if WINDOWS else ""))
    return found


def child_env():
    """What the Colab CLI and ssh need to run, find the saved login and get through a proxy.

    Nothing else is passed on, so API keys and tokens in the user's environment never reach them.
    """
    env = {
        "PYTHONUTF8": "1",
        "PATH": os.environ.get("PATH"),
        "HOME": os.environ.get("HOME"),
        "USER": os.environ.get("USER"),
        "LOGNAME": os.environ.get("LOGNAME"),
        "LANG": os.environ.get("LANG"),
        "LC_ALL": os.environ.get("LC_ALL"),
        "TMPDIR": os.environ.get("TMPDIR"),
        "XDG_CONFIG_HOME": os.environ.get("XDG_CONFIG_HOME"),
        "XDG_DATA_HOME": os.environ.get("XDG_DATA_HOME"),
        "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR"),
        "DBUS_SESSION_BUS_ADDRESS": os.environ.get("DBUS_SESSION_BUS_ADDRESS"),
        "DISPLAY": os.environ.get("DISPLAY"),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT"),
        "SYSTEMDRIVE": os.environ.get("SYSTEMDRIVE"),
        "WINDIR": os.environ.get("WINDIR"),
        "COMSPEC": os.environ.get("COMSPEC"),
        "PATHEXT": os.environ.get("PATHEXT"),
        "PROGRAMDATA": os.environ.get("PROGRAMDATA"),
        "USERPROFILE": os.environ.get("USERPROFILE"),
        "USERNAME": os.environ.get("USERNAME"),
        "USERDOMAIN": os.environ.get("USERDOMAIN"),
        "APPDATA": os.environ.get("APPDATA"),
        "LOCALAPPDATA": os.environ.get("LOCALAPPDATA"),
        "TEMP": os.environ.get("TEMP"),
        "TMP": os.environ.get("TMP"),
        "HTTP_PROXY": os.environ.get("HTTP_PROXY"),
        "HTTPS_PROXY": os.environ.get("HTTPS_PROXY"),
        "NO_PROXY": os.environ.get("NO_PROXY"),
        "http_proxy": os.environ.get("http_proxy"),
        "https_proxy": os.environ.get("https_proxy"),
        "no_proxy": os.environ.get("no_proxy"),
        "SSL_CERT_FILE": os.environ.get("SSL_CERT_FILE"),
        "COLAB_ANDROID_STATE": os.environ.get("COLAB_ANDROID_STATE"),
        "COLAB_ANDROID_FAKE_CLI": os.environ.get("COLAB_ANDROID_FAKE_CLI"),
    }
    return {name: value for name, value in env.items() if value is not None}


def kill_tree(proc):
    """Kill a process started with start_new_session=True, and everything it started."""
    if WINDOWS:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):  # macOS reports EPERM for a group of zombies
            pass


def install():
    STATE.mkdir(parents=True, exist_ok=True)
    if not shutil.which("adb"):
        raise Fail("adb is not on PATH (Android SDK platform-tools)")
    # adb kills a server whose protocol version differs from its own, which would take down the VM's.
    version = subprocess.run(["adb", "version"], capture_output=True, text=True).stdout
    if "version 1.0.41" not in version:
        raise Fail("adb is too old: update Android SDK platform-tools (needs protocol 1.0.41)")
    openssh("ssh")
    if not Path(COLAB[-1]).exists():
        raise Fail(f"The Colab CLI is missing. Run this script as:  {THIS}")
    if not KEY.exists():
        subprocess.run([openssh("ssh-keygen"), "-q", "-t", "ed25519", "-N", "", "-C", "colab-android", "-f", str(KEY)])
        if not KEY.exists():
            raise Fail(f"Could not create SSH key {KEY}")


def colab(*args, stdin="", seconds=90):
    """Run the Colab CLI with a hard deadline, because its connections sometimes hang forever. Returns (ok, text)."""
    proc = subprocess.Popen(
        [*COLAB, *args], cwd=HERE, env=child_env(), start_new_session=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        out, _ = proc.communicate(stdin.encode(), timeout=seconds)
        note = ""
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            out, _ = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            out = b""
        note = f"\n(killed after {seconds}s)"
    text = out.decode("utf-8", "replace").strip()
    if "Enter the authorization code" in text:
        hint = "" if WINDOWS else (
            "\nIf you did sign in, the login could not be saved: unlock or install a keyring.")
        raise Fail(f"Not signed in to Colab. In a normal terminal, run:  {THIS} login{hint}")
    return not note and proc.returncode == 0, text + note


def on_vm(session, code):
    """Run Python on the VM, retrying dropped or hung connections."""
    for _ in range(4):
        ok, text = colab("exec", "-s", session, "--timeout", "40", stdin=code, seconds=60)
        if ok:
            return text
        time.sleep(3)
    raise Fail(f"Colab VM did not respond. It may still be billing; run 'stop' to end it.\n{text}")


def session_exists(session):
    ok, text = colab("sessions")
    if not ok:
        raise Fail(f"Could not list Colab sessions, so a VM may still be billing. Try again.\n{text}")
    return f"[{session}]" in text


def assert_balance():
    """Colab allows SSH only while the account has a positive compute unit balance."""
    _, text = colab("usage")
    match = re.search(r"Current balance:\s*(-?[\d.,]+)", text)
    if not match:
        raise Fail(f"Could not read the Colab balance:\n{text}")
    if float(match[1].replace(",", "")) <= 0:
        raise Fail(f"No compute units left. Colab does not allow SSH without them: {SIGNUP}")


def port_open(port):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def devices(port):
    """Emulators on the VM. A local adb server never lists these: it only scans ports 5554-5585."""
    if not port_open(port):  # adb would start a local server here
        return []
    try:
        out = subprocess.run(["adb", "-P", str(port), "devices"], capture_output=True, text=True, timeout=20).stdout
    except subprocess.TimeoutExpired:
        return []
    found = re.findall(r"^emulator-(\d+)\s+device\s*$", out, re.M)
    return [f"emulator-{n}" for n in found if int(n) >= FIRST_EMULATOR_PORT]


def is_adb_server(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
            s.sendall(b"000chost:version")
            return s.recv(4) == b"OKAY"
    except OSError:
        return False


def tunnel_file(session):
    return STATE / f"tunnel-{session}.json"


def read_tunnel(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def tunnel_loop(session, port, tunnel_id):
    """Keep the tunnel open until its file is removed or replaced. Runs as a detached background process."""
    def wanted():
        return read_tunnel(tunnel_file(session)).get("id") == tunnel_id

    proxy = [*COLAB, "ssh", "--proxy-mode", "-s", session, "-i", str(KEY)]
    options = {
        "ProxyCommand": " ".join(f'"{a}"' for a in proxy).replace("%", "%%"),
        "IdentitiesOnly": "yes", "BatchMode": "yes", "StrictHostKeyChecking": "no",
        "UserKnownHostsFile": "NUL" if WINDOWS else "/dev/null", "ExitOnForwardFailure": "yes",
        "ServerAliveInterval": "20", "ServerAliveCountMax": "3", "ConnectTimeout": "30",
    }
    command = [openssh("ssh"), "-N", "-L", f"127.0.0.1:{port}:127.0.0.1:5037", "-i", str(KEY)]
    for name, value in options.items():
        command += ["-o", f"{name}={value}"]
    last_good = time.time()
    with open(STATE / f"tunnel-{session}.log", "w") as log:
        while wanted():
            began = time.time()
            ssh = subprocess.Popen([*command, "root@colab"], env=child_env(), start_new_session=True,
                                   stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            while ssh.poll() is None and wanted():
                time.sleep(0.5)
            kill_tree(ssh)
            ssh.wait()
            if time.time() - began > 60:
                last_good = time.time()
            if time.time() - last_good > GIVE_UP_AFTER:
                print("No working connection for 15 minutes, giving up", file=log)
                if wanted():
                    tunnel_file(session).unlink()
                return
            time.sleep(3)


def stop_tunnel(session):
    """Remove the tunnel's file, which makes its background process exit, and wait for the port to close."""
    port = read_tunnel(tunnel_file(session)).get("port")
    tunnel_file(session).unlink(missing_ok=True)
    deadline = time.time() + 10
    while port and port_open(port) and time.time() < deadline:
        time.sleep(0.5)


def start_tunnel(session, port):
    stop_tunnel(session)
    if port_open(port):
        others = [p for p in STATE.glob("tunnel-*.json") if read_tunnel(p).get("port") == port]
        if others or devices(port) or not is_adb_server(port):
            raise Fail(f"Port {port} is already in use; pass --port")
        # A stray local adb server, started by an adb or Gradle command while the tunnel was down.
        subprocess.run(["adb", "-P", str(port), "kill-server"], capture_output=True, timeout=20)
        time.sleep(2)
    tunnel_id = uuid.uuid4().hex
    tunnel_file(session).write_text(json.dumps({"id": tunnel_id, "port": port}))
    # Windows: CREATE_NO_WINDOW and CREATE_NEW_PROCESS_GROUP.
    detach = {"creationflags": 0x08000000 | 0x00000200} if WINDOWS else {"start_new_session": True}
    subprocess.Popen([sys.executable, str(HERE / "colab_android.py"), "_tunnel", "--session", session, "--port", str(port),
                      "--id", tunnel_id], cwd=STATE, env=child_env(), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **detach)
    deadline = time.time() + 90
    while time.time() < deadline:
        found = devices(port)
        if found:
            print(f"Connected: {', '.join(found)}")
            # Gradle's ddmlib gives getprop 2s by default. These emulators need 3-4s, and on timeout it assumes API level 1.
            values = {"ANDROID_ADB_SERVER_PORT": port, "ANDROID_SERIAL": ",".join(found),
                      "JAVA_TOOL_OPTIONS": "-Dddmlib.getprop.timeout.sec=60"}
            line = ("; ".join(f"$env:{k} = '{v}'" for k, v in values.items()) if WINDOWS
                    else "export " + " ".join(f"{k}='{v}'" for k, v in values.items()))
            print(f"Use them in this shell:  {line}")
            print(f"End billing when done:   {THIS} stop --session {session}")
            return
        time.sleep(2)
    raise Fail("Tunnel did not come up in 90s. The VM is still billing; retry 'tunnel' or run 'stop'. "
               f"Log: {STATE / f'tunnel-{session}.log'}")


def start(session, port, emulators, image):
    assert_balance()
    if not session_exists(session):
        ok, text = colab("new", "-s", session, "--high-mem", seconds=180)
        if not ok:
            raise Fail(f"Colab did not allocate a VM (run 'status' to confirm nothing is billing):\n{text}")
    ok, text = colab("upload", "-s", session, "vm.sh", "/content/vm.sh")
    if not ok:
        raise Fail(f"Upload failed. The VM is billing; run 'stop' to end it.\n{text}")
    on_vm(session, f"""
import subprocess
if subprocess.run(['pgrep', '-f', 'bash /content/vm.sh']).returncode:
    s = open('/content/vm.sh').read().replace('\\r', ''); open('/content/vm.sh', 'w').write(s)
    subprocess.Popen(['bash', '/content/vm.sh', '{emulators}', '{image}'], stdout=open('/content/vm.log', 'w'), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
""")
    shown, deadline = 0, time.time() + 35 * 60
    while True:
        lines = [line for line in on_vm(session, "print(open('/content/vm.log').read())").splitlines() if line.strip()]
        for line in lines[shown:]:
            print(f"  {line}", flush=True)
        shown = len(lines)
        if any("] READY " in line for line in lines):
            break
        if any("] FAILED " in line for line in lines):
            raise Fail("VM setup failed. The VM is still running and billing; run 'stop' to end it.")
        if time.time() > deadline:
            raise Fail("VM setup exceeded 35 minutes. Run 'stop' to end billing.")
        time.sleep(15)
    start_tunnel(session, port)


def matching(pattern):
    def check(value):
        if not re.fullmatch(pattern, value):
            raise argparse.ArgumentTypeError(f"{value!r} has characters that are not allowed")
        return value
    return check


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["login", "start", "tunnel", "status", "stop", "_tunnel"],
                        metavar="{login,start,tunnel,status,stop}")
    parser.add_argument("--emulators", type=int, choices=[1, 2], default=2, help="4 is unreliable, see limits.md")
    parser.add_argument("--session", type=matching(r"[A-Za-z0-9_-]+"), default="android")
    parser.add_argument("--port", type=int, default=15037)
    parser.add_argument("--image", type=matching(r"[A-Za-z0-9_.;-]+"),
                        default="system-images;android-34;aosp_atd;x86_64")
    parser.add_argument("--id", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.action == "_tunnel":
        return tunnel_loop(args.session, args.port, args.id)
    sys.stdout.reconfigure(errors="replace")
    install()
    if args.action == "login":
        # Runs in the foreground so the person can paste the code. Prints the balance if already signed in.
        if subprocess.run([*COLAB, "usage"], env=child_env()).returncode:
            raise Fail("Sign-in did not complete")
        colab("usage")  # fails with advice if the login was not saved
    elif args.action == "start":
        start(args.session, args.port, args.emulators, args.image)
    elif args.action == "tunnel":
        start_tunnel(args.session, args.port)
    elif args.action == "status":
        print(colab("sessions")[1])
        print(colab("usage")[1])
        found = devices(args.port)
        print(f"Tunnel up: {', '.join(found)}" if found else "Tunnel down")
    elif args.action == "stop":
        stop_tunnel(args.session)
        print(colab("stop", "-s", args.session)[1])
        print(colab("usage")[1])
        if session_exists(args.session):
            raise Fail(f"Session '{args.session}' is STILL RUNNING and billing. Run stop again.")


if __name__ == "__main__":
    try:
        main()
    except Fail as error:
        sys.exit(f"error: {error}")
    except KeyboardInterrupt:
        sys.exit("Interrupted. If a VM was created it is still billing; run 'stop' to end it.")
