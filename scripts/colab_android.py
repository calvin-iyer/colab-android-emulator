"""Run Android emulators on a Google Colab VM and drive them with local adb/Gradle.

  login   Sign in to Colab. Interactive: a person must run it in a real terminal.
  start   Create the VM, boot the emulators, open the tunnel. Safe to repeat. Bills until 'stop'.
  tunnel  Reopen the tunnel to a VM that is still running.
  status  Show sessions, balance and connected emulators.
  stop    Close the tunnel and delete the VM.

Usage, from the folder with pyproject.toml: uv run --locked scripts/colab_android.py start
"""

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

WINDOWS = os.name == "nt"
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SIGNUP = "https://colab.research.google.com/signup"
FIRST_EMULATOR_PORT = 5600  # must match vm.sh
PORTS = range(15037, 15057)  # tried in order when --port is not given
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
    """What the Colab CLI and ssh need to run and find the saved login.

    Nothing else is passed on, so API keys, tokens and proxy passwords in the user's environment never reach them.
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


def default_session():
    """One name per project folder, so work in different projects cannot reuse or stop each other's VM."""
    here = Path.cwd().resolve()
    project = next((p for p in [here, *here.parents] if (p / ".git").exists()), here)
    name = re.sub(r"[^A-Za-z0-9]+", "-", project.name).strip("-")[:24]
    digest = hashlib.sha256(os.path.normcase(str(project)).encode()).hexdigest()[:6]
    return "-".join(filter(None, ["android", name, digest]))


def running_sessions():
    ok, text = colab("sessions")
    if not ok:
        raise Fail(f"Could not list Colab sessions, so a VM may still be billing. Try again.\n{text}")
    return [name for name in re.findall(r"^\[([^\]]+)\]", text, re.M) if name != "colab"]


def balance():
    _, text = colab("usage")
    match = re.search(r"Current balance:\s*(-?[\d.,]+)", text)
    if not match:
        raise Fail(f"Could not read the Colab balance:\n{text}")
    return float(match[1].replace(",", ""))


def assert_balance():
    """Colab allows SSH only while the account has a positive compute unit balance."""
    if balance() <= 0:
        raise Fail(f"No compute units left. Colab does not allow SSH without them: {SIGNUP}")


def port_open(port):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def devices(port):
    """Emulators on the VM. A local adb server never lists these: it only scans ports 5554-5585."""
    if not port or not port_open(port):  # adb would start a local server here
        return []
    try:
        out = subprocess.run(["adb", "-H", "127.0.0.1", "-P", str(port), "devices"], capture_output=True, text=True, timeout=20).stdout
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


def patiently(action):
    """On Windows a file cannot be read, replaced or deleted while another process has it open, so try for 5 seconds."""
    deadline = time.time() + 5
    while True:
        try:
            return action()
        except PermissionError:
            if time.time() > deadline:
                raise
            time.sleep(0.05)


def read_json(path):
    try:
        return json.loads(patiently(path.read_text))
    except (FileNotFoundError, ValueError):
        return {}


def remove_tunnel(session):
    patiently(lambda: tunnel_file(session).unlink(missing_ok=True))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def receive(s, count):
    data = b""
    while len(data) < count:
        part = s.recv(count - len(data))
        if not part:
            raise OSError("connection closed")
        data += part
    return data


def forwarded_ports(adb_port):
    """Ports that 'adb forward' has open on the VM."""
    with socket.create_connection(("127.0.0.1", adb_port), timeout=10) as s:
        s.sendall(b"0011host:list-forward")
        if receive(s, 4) != b"OKAY":
            raise OSError("adb refused to list forwarded ports")
        text = receive(s, int(receive(s, 4), 16)).decode()
    return {int(port) for port in re.findall(r"^\S+ tcp:(\d+) ", text, re.M)}


class Relay(socketserver.ThreadingTCPServer):
    """Listens on this computer and passes each connection to the same port on the VM."""
    daemon_threads = True
    # Elsewhere a port stays taken for a minute after use without this. On Windows it would share a port that is in use.
    allow_reuse_address = not WINDOWS

    def __init__(self, port, socks_port):
        self.port, self.socks_port = port, socks_port
        super().__init__(("127.0.0.1", port), RelayConnection)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request, client_address):
        pass  # one side hung up


class RelayConnection(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.create_connection(("127.0.0.1", self.server.socks_port()), timeout=30) as vm:
            vm.sendall(b"\x05\x01\x00")  # SOCKS5 without a password, to ssh -D
            receive(vm, 2)
            vm.sendall(b"\x05\x01\x00\x01\x7f\x00\x00\x01" + self.server.port.to_bytes(2, "big"))
            if receive(vm, 10)[1]:
                return
            vm.settimeout(None)
            threading.Thread(target=self.pump, args=(vm, self.request), daemon=True).start()
            self.pump(self.request, vm)

    @staticmethod
    def pump(source, target):
        try:
            while data := source.recv(65536):
                target.sendall(data)
        except OSError:
            pass
        for s in (source, target):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def relay_forwards(adb_port, socks_port, log):
    """'adb forward' opens its port where the adb server is: on the VM. Open the same port on this computer too."""
    relays, busy = {}, set()
    while True:
        time.sleep(0.5)
        try:
            ports = forwarded_ports(adb_port)
        except (OSError, ValueError):
            continue  # the tunnel is reconnecting
        busy &= ports
        for port in relays.keys() - ports:
            relay = relays.pop(port)
            relay.shutdown()
            relay.server_close()
        for port in ports - relays.keys():
            try:
                relays[port] = Relay(port, socks_port)
                busy.discard(port)
            except OSError as error:  # try again next time, but report it once
                if port not in busy:
                    print(f"adb forward: port {port} is not free on this computer: {error}", file=log, flush=True)
                busy.add(port)


def proxy(session):
    """'colab ssh --proxy-mode', except that it never creates a VM. By itself it creates, and bills, a new one when the
    session is gone: deleted by --max-hours, stopped elsewhere or taken back by Colab."""
    from colab_cli import cli
    from colab_cli.commands import ssh

    def refuse(*_, **__):
        sys.exit(f"There is no session '{session}', and the tunnel does not create one")

    if not hasattr(ssh, "_auto_create_session"):
        sys.exit("This version of google-colab-cli may create VMs by itself, so the tunnel does not use it")
    ssh._auto_create_session = refuse
    sys.argv = ["colab", "ssh", "--proxy-mode", "-s", session, "-i", str(KEY)]
    cli.main()


def is_gone(session):
    try:
        return session not in running_sessions()
    except Fail:
        return False  # unknown, so keep trying


def tunnel_loop(session, port, tunnel_id):
    """Keep the tunnel open until its file is removed or replaced. Runs as a detached background process."""
    def wanted():
        return read_json(tunnel_file(session)).get("id") == tunnel_id

    connect = [sys.executable, str(HERE / "colab_android.py"), "_proxy", "--session", session]
    if os.environ.get("COLAB_ANDROID_FAKE_CLI"):
        connect = [*COLAB, "ssh", "--proxy-mode", "-s", session, "-i", str(KEY)]
    options = {
        "ProxyCommand": " ".join(f'"{a}"' for a in connect).replace("%", "%%"),
        "IdentitiesOnly": "yes", "BatchMode": "yes", "StrictHostKeyChecking": "no",
        "UserKnownHostsFile": "NUL" if WINDOWS else "/dev/null", "ExitOnForwardFailure": "yes",
        "ServerAliveInterval": "20", "ServerAliveCountMax": "3", "ConnectTimeout": "30",
    }
    command = [openssh("ssh"), "-N", "-L", f"127.0.0.1:{port}:127.0.0.1:5037", "-i", str(KEY)]
    for name, value in options.items():
        command += ["-o", f"{name}={value}"]
    last_good, socks_port = time.time(), 0
    with open(STATE / f"tunnel-{session}.log", "w") as log:
        threading.Thread(target=relay_forwards, args=(port, lambda: socks_port, log), daemon=True).start()
        while wanted():
            began, socks_port = time.time(), free_port()
            ssh = subprocess.Popen([*command, "-D", f"127.0.0.1:{socks_port}", "root@colab"], env=child_env(), start_new_session=True,
                                   stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            while ssh.poll() is None and wanted():
                time.sleep(0.5)
            kill_tree(ssh)
            ssh.wait()
            if not wanted():
                return  # at once: the relay of a replaced tunnel would take ports from the new one
            if is_gone(session):
                print(f"Session '{session}' no longer exists, closing the tunnel", file=log)
                if wanted():
                    remove_tunnel(session)
                return
            if time.time() - began > 60:
                last_good = time.time()
            if time.time() - last_good > GIVE_UP_AFTER:
                print("No working connection for 15 minutes, giving up", file=log)
                remove_tunnel(session)
                return
            time.sleep(3)


def stop_tunnel(session):
    """Remove the tunnel's file, which makes its background process exit, and wait for the port to close."""
    port = read_json(tunnel_file(session)).get("port")
    remove_tunnel(session)
    deadline = time.time() + 10
    while port and port_open(port) and time.time() < deadline:
        time.sleep(0.5)


def claimed(session, port):
    """Whether another session's tunnel has this port, even if that tunnel is reconnecting and the port is closed."""
    return any(read_json(p).get("port") == port for p in STATE.glob("tunnel-*.json") if p != tunnel_file(session))


def usable(session, port, ours):
    if claimed(session, port):
        return False
    if not port_open(port):
        return True
    if not ours or devices(port) or not is_adb_server(port):
        return False
    # A stray local adb server, started by an adb or Gradle command while the tunnel was down.
    subprocess.run(["adb", "-P", str(port), "kill-server"], capture_output=True, timeout=20)
    time.sleep(2)
    return not port_open(port)


def claim_port(session, port, tunnel_id):
    """Write the tunnel's file. Without a requested port, take this session's last one or else the first free one."""
    ours = port or read_json(tunnel_file(session)).get("port")
    stop_tunnel(session)
    for candidate in [port] if port else dict.fromkeys([*([ours] if ours else []), *PORTS]):
        if not usable(session, candidate, candidate == ours):
            continue
        draft = tunnel_file(session).with_suffix(".new")
        draft.write_text(json.dumps({"id": tunnel_id, "port": candidate}))
        patiently(lambda: draft.replace(tunnel_file(session)))
        # Two starts can pick the same port at once. Each writes before it looks, so at least one sees the other.
        if not claimed(session, candidate):
            return candidate
        remove_tunnel(session)
        time.sleep(random.random())
    raise Fail(f"Port {port} is already in use; pass another --port, or none to have one chosen" if port
               else f"Ports {PORTS[0]}-{PORTS[-1]} are all in use; pass --port")


def start_tunnel(session, port):
    tunnel_id = uuid.uuid4().hex
    port = claim_port(session, port, tunnel_id)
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
            # With an address, adb does not start a local server when the tunnel is down.
            values = {"ANDROID_ADB_SERVER_ADDRESS": "127.0.0.1", "ANDROID_ADB_SERVER_PORT": port,
                      "ANDROID_SERIAL": ",".join(found), "JAVA_TOOL_OPTIONS": "-Dddmlib.getprop.timeout.sec=60"}
            line = ("; ".join(f"$env:{k} = '{v}'" for k, v in values.items()) if WINDOWS
                    else "export " + " ".join(f"{k}='{v}'" for k, v in values.items()))
            print(f"Use them in this shell:  {line}")
            print(f"End billing when done:   {THIS} stop --session {session}")
            return
        time.sleep(2)
    raise Fail("Tunnel did not come up in 90s. The VM is still billing; retry 'tunnel' or run 'stop'. "
               f"Log: {STATE / f'tunnel-{session}.log'}")


def times_file(session):
    return STATE / f"times-{session}.json"


def limit_hours(session, hours):
    """Have the VM delete itself later, even if this computer is off by then. Replaces an earlier limit."""
    seconds = round(hours * 3600)
    on_vm(session, f"""
import subprocess
subprocess.run(['pkill', '-f', '[c]olab-android-limit'])
subprocess.Popen(['bash', '-c', 'sleep {seconds}; until curl -fsS -X POST "http://$TBE_RUNTIME_ADDR/unassign"; do sleep 30; done', 'colab-android-limit'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)
""")
    times_file(session).write_text(json.dumps({**read_json(times_file(session)), "stops_at": int(time.time()) + seconds}))
    print(f"The VM deletes itself in {hours:g} hours", flush=True)


def status(session, port):
    running = running_sessions()
    port = port or read_json(tunnel_file(session)).get("port")
    serials = devices(port)
    times = read_json(times_file(session)) if session in running else {}
    return {"session": session, "running": session in running, "other_sessions": [s for s in running if s != session],
            "tunnel_up": bool(serials), "port": port, "serials": serials, "balance": balance(),
            "started_at": times.get("started_at"), "stops_at": times.get("stops_at")}


def start(session, port, emulators, image, screen, density, max_hours):
    assert_balance()
    print(f"Colab session: {session}", flush=True)
    if session not in running_sessions():
        ok, text = colab("new", "-s", session, "--high-mem", seconds=180)
        if not ok:
            raise Fail(f"Colab did not allocate a VM (run 'status' to confirm nothing is billing):\n{text}")
        times_file(session).write_text(json.dumps({"started_at": int(time.time())}))
    if max_hours:
        limit_hours(session, max_hours)
    for name in ("repair_cpu.py", "vm.sh"):
        ok, text = colab("upload", "-s", session, name, f"/content/{name}")
        if not ok:
            raise Fail(f"Upload failed. The VM is billing; run 'stop' to end it.\n{text}")
    on_vm(session, f"""
import subprocess
if subprocess.run(['pgrep', '-f', 'bash /content/vm.sh']).returncode:
    s = open('/content/vm.sh').read().replace('\\r', ''); open('/content/vm.sh', 'w').write(s)
    subprocess.Popen(['bash', '/content/vm.sh', '{emulators}', '{image}', '{session}', '{screen}', '{density}'], stdout=open('/content/vm.log', 'w'), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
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


def hours(value):
    number = float(value)
    if not 0 < number <= 24:
        raise argparse.ArgumentTypeError("must be above 0 and at most 24")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["login", "start", "tunnel", "status", "stop", "_tunnel", "_proxy"],
                        metavar="{login,start,tunnel,status,stop}")
    parser.add_argument("--emulators", type=int, choices=[1, 2], default=2, help="4 is unreliable, see limits.md")
    parser.add_argument("--session", type=matching(r"[A-Za-z0-9_-]+"), help="default: one per project folder")
    parser.add_argument("--port", type=int, help=f"local adb port; default: the first free one from {PORTS[0]}")
    parser.add_argument("--image", type=matching(r"[A-Za-z0-9_.;-]+"),
                        default="system-images;android-34;aosp_atd;x86_64")
    parser.add_argument("--screen", type=matching(r"[1-9]\d{2,3}x[1-9]\d{2,3}"), default="320x480",
                        metavar="WIDTHxHEIGHT", help="in pixels")
    parser.add_argument("--density", type=int, choices=range(120, 641), default=160, metavar="DPI")
    parser.add_argument("--max-hours", type=hours, metavar="N", help="with start: the VM deletes itself after N hours")
    parser.add_argument("--json", action="store_true", help="with status: one line of JSON for other programs")
    parser.add_argument("--id", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.action == "_tunnel":
        return tunnel_loop(args.session, args.port, args.id)
    if args.action == "_proxy":
        return proxy(args.session)
    session = args.session or default_session()
    sys.stdout.reconfigure(errors="replace")
    install()
    if args.action == "login":
        # Runs in the foreground so the person can paste the code. Prints the balance if already signed in.
        if subprocess.run([*COLAB, "usage"], env=child_env()).returncode:
            raise Fail("Sign-in did not complete")
        colab("usage")  # fails with advice if the login was not saved
    elif args.action == "start":
        start(session, args.port, args.emulators, args.image, args.screen, args.density, args.max_hours)
    elif args.action == "tunnel":
        if session not in running_sessions():
            raise Fail(f"There is no session '{session}', so there is nothing to connect to. Run 'start' to create a VM.")
        start_tunnel(session, args.port)
    elif args.action == "status" and args.json:
        print(json.dumps(status(session, args.port)))
    elif args.action == "status":
        print(colab("sessions")[1])
        print(colab("usage")[1])
        print(f"This project's session: {session}")
        port = args.port or read_json(tunnel_file(session)).get("port")
        found = devices(port)
        print(f"Tunnel up on port {port}: {', '.join(found)}" if found else "Tunnel down")
        times = read_json(times_file(session))
        if session in running_sessions() and times:
            limit = f"deletes itself in {(times['stops_at'] - time.time()) / 3600:.1f} hours" if "stops_at" in times else "runs until 'stop'"
            age = f"up for {(time.time() - times['started_at']) / 3600:.1f} hours, " if "started_at" in times else ""
            print(f"This project's VM: {age}{limit}")
    elif args.action == "stop":
        stop_tunnel(session)
        try:
            running = running_sessions()
        except Fail:
            running = [session]  # the list is unavailable, so try to stop it anyway
        if session not in running:
            if running:
                raise Fail(f"There is no session '{session}', so nothing was stopped. Still billing: {', '.join(running)}. "
                           "If you started one of these, pass its name with --session. Otherwise leave it alone.")
            print(f"There is no session '{session}'. No VM is running.")
            return
        print(colab("stop", "-s", session)[1])
        print(colab("usage")[1])
        if session in running_sessions():
            raise Fail(f"Session '{session}' is STILL RUNNING and billing. Run stop again.")


if __name__ == "__main__":
    try:
        main()
    except Fail as error:
        sys.exit(f"error: {error}")
    except KeyboardInterrupt:
        sys.exit("Interrupted. If a VM was created it is still billing; run 'stop' to end it.")
