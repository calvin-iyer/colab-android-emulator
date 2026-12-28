"""End-to-end test of colab_android.py without a Colab account.

Real: the script, the OS's ssh client, the tunnel process and adb. Fake: the Colab CLI, the VM's SSH server and its adb.
Run: uv run --locked --group test tests/test_tunnel.py
"""

import asyncio
import json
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
import colab_android  # noqa: E402
from colab_android import child_env  # noqa: E402

FAKE_COLAB = r'''
import os, pathlib, socket, sys, threading
def main():
    args, here = sys.argv[1:], pathlib.Path(__file__).parent
    vm = here / f"vm-{args[args.index('-s') + 1]}" if "-s" in args else None
    if "NOT_PASSED_ON" in os.environ:
        (here / "leaked").touch()
    if (here / "signed_out").exists():
        sys.exit("Enter the authorization code: \nAborted.")
    if args[0] == "usage": print(f"Current balance: {(here / 'balance').read_text()} compute units")
    elif args[0] == "sessions":
        if (here / "no_list").exists(): sys.exit("server error")
        names = [f"[{p.name[3:]}] fake" for p in here.glob("vm-*")]
        print("\n".join(names) or "[colab] No active sessions found on server.")
    elif args[0] == "new": vm.touch()
    elif args[0] == "stop": vm.unlink()
    elif args[0] == "upload": assert pathlib.Path(args[3]).exists()
    elif args[0] == "exec":
        code = sys.stdin.read()
        if "unassign" in code: (here / "limit").write_text(code)
        if "vm.log" in code: print("[1s] booting\n[2s] READY 2")
    elif args[0] == "ssh":
        assert args[1:3] == ["--proxy-mode", "-s"] and pathlib.Path(args[5]).exists(), args
        vm.touch()  # like the real one, creates the VM if it is missing
        s = socket.create_connection(("127.0.0.1", int((here / "ssh_port").read_text())))
        def up():
            while data := os.read(0, 65536): s.sendall(data)
            os._exit(0)
        threading.Thread(target=up, daemon=True).start()
        while data := s.recv(65536): os.write(1, data)
        os._exit(0)
main()
'''

connections, adb_requests, forwards = [], [], {}  # forwards: port that adb has open on the VM -> where the test serves it


async def fake_adb(reader, writer):
    try:  # like a real adb server, answers one request and closes
        request = (await reader.readexactly(int(await reader.readexactly(4), 16))).decode()
        adb_requests.append(request)
        body = {"host:version": "0029", "host:devices": "emulator-5600\tdevice\nemulator-5602\tdevice\n",
                "host:list-forward": "".join(f"emulator-5600 tcp:{p} tcp:9\n" for p in forwards)}.get(request, "")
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
        if dest_host != "127.0.0.1" or dest_port not in (5037, *forwards):
            return False  # refuse, as a real server does when nothing listens there
        return self.conn.forward_connection("127.0.0.1", forwards.get(dest_port, self.adb_port))


async def echo(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()
        if data == b"bye":
            break
    writer.close()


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
    project, other = root / "my app", root / "other" / "my app"
    for folder in (project / "src", other):
        folder.mkdir(parents=True)
    for folder in (project, other):
        (folder / ".git").mkdir()

    adb_server = await asyncio.start_server(fake_adb, "127.0.0.1", 0)
    Server.adb_port = adb_server.sockets[0].getsockname()[1]
    ssh_server = await asyncssh.create_server(
        Server, "127.0.0.1", 0, server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")])
    env = {**child_env(), "HOME": str(root), "USERPROFILE": str(root), "COLAB_ANDROID_STATE": str(state),
           "COLAB_ANDROID_FAKE_CLI": str(fake), "NOT_PASSED_ON": "x"}
    (root / "ssh_port").write_text(str(ssh_server.sockets[0].getsockname()[1]))
    (root / "balance").write_text("10.5")

    async def run(action, *args, ok=True, use_port=port, cwd=project):
        # Output goes to a file: a pipe would also be held open by any background process that leaked it.
        out_file = root / "out.txt"
        with open(out_file, "w") as out:
            code = await asyncio.to_thread(
                lambda: subprocess.run([sys.executable, str(SCRIPT), action, *(["--port", str(use_port)] if use_port else []),
                                        *args], cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT, timeout=150).returncode)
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
        assert not list(root.glob("vm-*")), "created a VM with no balance"
        await run("start", "--emulators", "4", ok=False)
        await run("start", "--image", "x'; rm", ok=False)
        await run("start", "--screen", "1'; rm", ok=False)
        print("ok   refuses bad input, no login and no balance")

        text = await run("start")
        assert "Connected: emulator-5600, emulator-5602" in text and "ddmlib.getprop.timeout" in text, text
        for name, value in {"ADDRESS": "127.0.0.1", "PORT": port}.items():
            assert (f"$env:ANDROID_ADB_SERVER_{name} = '{value}'" if WINDOWS else f" ANDROID_ADB_SERVER_{name}='{value}'") in text, text
        assert WINDOWS or "  export ANDROID_" in text, text
        up = f"Tunnel up on port {port}: emulator-5600, emulator-5602"
        assert up in await run("status")
        assert up in await run("status", use_port=None, cwd=project / "src"), "lost the session or its port in a subfolder"
        print("ok   start opens the tunnel")

        state_now = json.loads(await run("status", "--json"))
        assert state_now["running"] and state_now["tunnel_up"] and state_now["port"] == port, state_now
        assert state_now["serials"] == ["emulator-5600", "emulator-5602"] and state_now["balance"] == 10.5, state_now
        assert abs(state_now["started_at"] - time.time()) < 100 and state_now["stops_at"] is None, state_now
        await run("start", "--max-hours", "25", ok=False)
        assert not (root / "limit").exists(), "set a limit nobody asked for"
        await run("start", "--max-hours", "1.5")
        assert "sleep 5400;" in (root / "limit").read_text()
        assert 5200 < json.loads(await run("status", "--json"))["stops_at"] - time.time() < 5400
        assert "deletes itself in 1." in await run("status")
        print("ok   reports in JSON and limits the hours")

        echo_server = await asyncio.start_server(echo, "127.0.0.1", 0)
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            forwarded = free_port()
            taken, target = busy.getsockname()[1], echo_server.sockets[0].getsockname()[1]
            forwards.update({taken: target, forwarded: target})
            await wait_for("the forwarded port", lambda: is_open(forwarded))
            await asyncio.sleep(1)  # let the relay find the other port taken
        await wait_for("the other forwarded port, once it is free", lambda: is_open(taken))
        data = os.urandom(300_000)
        for _ in range(2):
            reader, writer = await asyncio.open_connection("127.0.0.1", forwarded)
            writer.write(data)
            assert await asyncio.wait_for(reader.readexactly(len(data)), 30) == data
            writer.close()
        reader, writer = await asyncio.open_connection("127.0.0.1", forwarded)
        writer.write(b"bye")  # the far side hangs up first, which keeps the port in TIME_WAIT on Linux and macOS
        assert await asyncio.wait_for(reader.read(), 30) == b"bye"
        writer.close()
        again = dict(forwards)
        forwards.clear()
        await wait_for("the forwarded port to close", lambda: not is_open(forwarded))
        forwards.update(again)
        await wait_for("the forwarded port to open again", lambda: is_open(forwarded))
        forwards.clear()
        await wait_for("the forwarded port to close again", lambda: not is_open(forwarded))
        print("ok   opens forwarded ports on this computer")

        before = len(connections)
        connections[-1].abort()
        await wait_for("a new connection", lambda: len(connections) > before)
        await wait_for("the port", lambda: is_open(port))
        assert "Tunnel up" in await run("status")
        print("ok   reconnects after a drop")

        text = await run("tunnel", "--session", "other", ok=False)
        assert "nothing to connect to" in text and not (root / "vm-other").exists(), text
        (root / "vm-other").touch()
        assert "already in use" in await run("tunnel", "--session", "other", ok=False)
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            assert "already in use" in await run("tunnel", "--session", "other", ok=False, use_port=busy.getsockname()[1])
        (root / "vm-other").unlink()
        print("ok   refuses a port that is taken")

        (vm,), (tunnel,) = root.glob("vm-*"), state.glob("tunnel-*.json")
        text = await run("stop", ok=False, use_port=None, cwd=other)
        assert "nothing was stopped" in text and vm.name[3:] in text and vm.exists(), text
        second_port = free_port()
        await run("start", use_port=second_port, cwd=other)
        assert len(list(root.glob("vm-*"))) == 2, "two projects shared a VM"
        await run("stop", use_port=None, cwd=other)
        assert vm.exists() and not is_open(second_port) and up in await run("status", use_port=None)
        print("ok   keeps two projects apart")

        await run("start", use_port=second_port, cwd=other)
        (deleted,), (its_tunnel,) = set(root.glob("vm-*")) - {vm}, set(state.glob("tunnel-*.json")) - {tunnel}
        deleted.unlink()  # as --max-hours or Colab does
        connections[-1].abort()
        await wait_for("the tunnel of a deleted VM to close", lambda: not its_tunnel.exists())
        await asyncio.sleep(5)
        assert not deleted.exists() and not is_open(second_port), "the tunnel created a new VM"
        assert up in await run("status")
        # The real CLI, with its own function to create a VM replaced: a login on this computer could make it a real one.
        code = ("import sys; from colab_cli.commands import session; session.new = lambda **_: sys.exit('CREATED'); "
                "sys.path.insert(0, sys.argv[1]); import colab_android; colab_android.proxy('gone')")
        refused = await asyncio.to_thread(lambda: subprocess.run(
            [sys.executable, "-c", code, str(SCRIPT.parent)], env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=60))
        assert refused.returncode and "does not create one" in refused.stderr, refused
        print("ok   never creates a VM to reconnect to")

        # In this process, so that it can use its own port range.
        colab_android.STATE, colab_android.PORTS = state, [free_port() for _ in range(6)]
        reconnecting = state / "tunnel-reconnecting.json"
        reconnecting.write_text(json.dumps({"id": "x", "port": colab_android.PORTS[0]}))
        got = await asyncio.gather(*(asyncio.to_thread(colab_android.claim_port, f"s{n}", None, str(n)) for n in range(3)))
        assert len(set(got)) == 3 and colab_android.PORTS[0] not in got, got
        for name in ("reconnecting", "s0", "s1", "s2"):
            (state / f"tunnel-{name}.json").unlink()
        print("ok   gives every session its own port")

        held = colab_android.tunnel_file("held")
        held.write_text('{"port": 1}')
        with open(held):  # Windows refuses to delete a file that is open
            removing = asyncio.create_task(asyncio.to_thread(colab_android.remove_tunnel, "held"))
            await asyncio.sleep(1)
        await removing
        assert not held.exists()
        print("ok   waits for a tunnel file that is in use")

        tunnel.unlink()
        await wait_for("the background process to exit", lambda: not is_open(port))
        subprocess.run(["adb", "-P", str(port), "start-server"], check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        assert "Tunnel down" in await run("status"), "mistook a local adb server for the tunnel"
        assert "Connected: emulator-5600" in await run("tunnel")
        print("ok   replaces a stray local adb server")

        (root / "no_list").touch()
        await run("stop", ok=False)
        assert not is_open(port) and not vm.exists(), "did not try to stop the VM when the session list failed"
        (root / "no_list").unlink()
        assert "No VM is running" in await run("stop")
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
