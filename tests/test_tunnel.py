"""End-to-end test of colab_android.py without a Colab account.

Real: the script, the OS's ssh client, the tunnel process and adb. Fake: the Colab CLI, the VM's SSH server and its adb.
Run: uv run --locked --group test tests/test_tunnel.py
"""

import asyncio
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import asyncssh

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "colab_android.py"
WINDOWS = os.name == "nt"
sys.path.insert(0, str(SCRIPT.parent))
from colab_android import child_env  # noqa: E402

FAKE_COLAB = r'''
import os, pathlib, socket, sys, threading
def main():
    args, here = sys.argv[1:], pathlib.Path(__file__).parent
    vm = here / "vm"
    if "NOT_PASSED_ON" in os.environ:
        (here / "leaked").touch()
    if (here / "signed_out").exists():
        sys.exit("Enter the authorization code: \nAborted.")
    if args[0] == "usage": print(f"Current balance: {(here / 'balance').read_text()} compute units")
    elif args[0] == "sessions": print("[android] fake" if vm.exists() else "[colab] No active sessions found on server.")
    elif args[0] == "new": vm.touch()
    elif args[0] == "stop": vm.unlink()
    elif args[0] == "upload": assert pathlib.Path(args[3]).exists()
    elif args[0] == "exec":
        if "vm.log" in sys.stdin.read(): print("[1s] booting\n[2s] READY 2")
    elif args[0] == "ssh":
        assert args[1:4] == ["--proxy-mode", "-s", "android"] and pathlib.Path(args[5]).exists(), args
        s = socket.create_connection(("127.0.0.1", int((here / "ssh_port").read_text())))
        def up():
            while data := os.read(0, 65536): s.sendall(data)
            os._exit(0)
        threading.Thread(target=up, daemon=True).start()
        while data := s.recv(65536): os.write(1, data)
        os._exit(0)
main()
'''

connections, adb_requests = [], []


async def fake_adb(reader, writer):
    try:  # like a real adb server, answers one request and closes
        request = (await reader.readexactly(int(await reader.readexactly(4), 16))).decode()
        adb_requests.append(request)
        body = {"host:version": "0029", "host:devices": "emulator-5600\tdevice\nemulator-5602\tdevice\n"}.get(request, "")
        writer.write(f"OKAY{len(body):04x}{body}".encode())
        await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError):
        pass
    finally:
        writer.close()


class Server(asyncssh.SSHServer):
    adb_port = 0

    def connection_made(self, conn):
        self.conn = conn
        connections.append(conn)

    def begin_auth(self, username):
        return False

    def connection_requested(self, dest_host, dest_port, orig_host, orig_port):
        assert (dest_host, dest_port) == ("127.0.0.1", 5037)
        return self.conn.forward_connection("127.0.0.1", self.adb_port)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def is_open(port):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


async def wait_for(what, condition, seconds=40):
    deadline = time.time() + seconds
    while not condition():
        assert time.time() < deadline, f"timed out waiting for: {what}"
        await asyncio.sleep(0.3)


async def main():
    # A space in every path, because macOS and Windows home folders can have one.
    root = Path(tempfile.mkdtemp(prefix="colab android "))
    state, port = root / "state", free_port()
    state.mkdir()
    fake = root / "fake colab.py"
    fake.write_text(FAKE_COLAB)

    adb_server = await asyncio.start_server(fake_adb, "127.0.0.1", 0)
    Server.adb_port = adb_server.sockets[0].getsockname()[1]
    ssh_server = await asyncssh.create_server(
        Server, "127.0.0.1", 0, server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")])
    env = {**child_env(), "HOME": str(root), "USERPROFILE": str(root), "COLAB_ANDROID_STATE": str(state),
           "COLAB_ANDROID_FAKE_CLI": str(fake), "NOT_PASSED_ON": "x"}
    (root / "ssh_port").write_text(str(ssh_server.sockets[0].getsockname()[1]))
    (root / "balance").write_text("10.5")

    async def run(action, *args, ok=True, use_port=port):
        # Output goes to a file: a pipe would also be held open by any background process that leaked it.
        out_file = root / "out.txt"
        with open(out_file, "w") as out:
            code = await asyncio.to_thread(
                lambda: subprocess.run([sys.executable, str(SCRIPT), action, "--port", str(use_port), *args],
                                       env=env, stdout=out, stderr=subprocess.STDOUT, timeout=150).returncode)
        text = out_file.read_text(errors="replace")
        assert (code == 0) == ok, f"{action} {args} returned {code}:\n{text}"
        return text

    try:
        assert "Tunnel down" in await run("status")
        assert not is_open(port), "status started a local adb server"
        (root / "signed_out").touch()
        assert "Not signed in" in await run("status", ok=False)
        (root / "signed_out").unlink()
        (root / "balance").write_text("0.00")
        assert "No compute units" in await run("start", ok=False)
        (root / "balance").write_text("10.5")
        assert not (root / "vm").exists(), "created a VM with no balance"
        await run("start", "--emulators", "4", ok=False)
        await run("start", "--image", "x'; rm", ok=False)
        print("ok   refuses bad input, no login and no balance")

        text = await run("start")
        assert "Connected: emulator-5600, emulator-5602" in text and "ddmlib.getprop.timeout" in text, text
        assert ("$env:ANDROID_SERIAL" if WINDOWS else "export ANDROID_ADB_SERVER_PORT=") in text, text
        assert "Tunnel up: emulator-5600, emulator-5602" in await run("status")
        print("ok   start opens the tunnel")

        before = len(connections)
        connections[-1].abort()
        await wait_for("a new connection", lambda: len(connections) > before)
        await wait_for("the port", lambda: is_open(port))
        assert "Tunnel up" in await run("status")
        print("ok   reconnects after a drop")

        assert "already in use" in await run("tunnel", "--session", "other", ok=False)
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            assert "already in use" in await run("tunnel", "--session", "other", ok=False, use_port=busy.getsockname()[1])
        print("ok   refuses a port that is taken")

        (state / "tunnel-android.json").unlink()
        await wait_for("the background process to exit", lambda: not is_open(port))
        subprocess.run(["adb", "-P", str(port), "start-server"], check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        assert "Tunnel down" in await run("status"), "mistook a local adb server for the tunnel"
        assert "Connected: emulator-5600" in await run("tunnel")
        print("ok   replaces a stray local adb server")

        await run("stop")
        assert not is_open(port) and not (root / "vm").exists()
        count = len(connections)
        await asyncio.sleep(5)
        assert len(connections) == count, "the tunnel came back after stop"
        assert "host:kill" not in adb_requests, "killed the VM's adb server"
        print("ok   stop closes everything")
        assert not (root / "leaked").exists(), "passed the user's API keys to the Colab CLI"
        print("ok   keeps the user's API keys to itself")
    except BaseException:
        for log in state.glob("*.log"):
            print(f"--- {log.name}\n{log.read_text(errors='replace')}")
        raise
    finally:
        for leftover in state.glob("tunnel-*.json"):
            leftover.unlink()
        await asyncio.sleep(2)
        if is_open(port):
            subprocess.run(["adb", "-P", str(port), "kill-server"], capture_output=True, timeout=20)
        shutil.rmtree(root, ignore_errors=True)
    print("PASS")


asyncio.run(main())
