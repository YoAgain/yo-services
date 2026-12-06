#!/usr/bin/env python3
"""A service on an Oy mesh (Oy spec 4.5). Oy starts this on every node that pins it: `program = "oy_service.py"`,
`args = [["yo/ping"]]`, one folder per service. It starts the two processes systemd starts without the mesh (Yo's
services/systemd): the script's runner (runner.py, on a socket of its own) and the executor (Yo's yo-services, which
has the account); both end when either ends or Oy stops it. Not systemd's sandbox: under Oy both run as Oy's user.

From Oy: OY_SVC_STATE (this node's directory of the service), OY_SVC_HUB, OY_SVC_SOCKET (the executor claims each Yo
there). From the operator, as the service's secrets or its node's env_file: YO_BIN and YO_SERVICES_BIN (the binaries),
YO_HUB_KEYS, YO_TRUST_ROOTS, YO_ZK_PARAMS, and what the service needs (SERVICES_KEY, …). The account is
OY_SVC_STATE/account: made by hand on one node, every other node's links itself."""
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def folder(arg: str) -> Path:
    """The service's folder: inside this checkout, with its NAME.toml and NAME.py."""
    path = (HERE / arg).resolve()
    if HERE not in path.parents or not (path / f"{path.name}.toml").is_file() or not (path / f"{path.name}.py").is_file():
        sys.exit(f"oy_service.py: {arg}: not a service of this checkout")
    return path


def main() -> int:
    if len(sys.argv) != 2:
        sys.exit("usage: oy_service.py FOLDER (Oy starts it, spec 4.5)")
    service = folder(sys.argv[1])
    state = Path(os.environ["OY_SVC_STATE"])
    children: list[subprocess.Popen] = []
    stopping = []

    def stop(*_):
        stopping.append(True)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        script_socket = state / "script.sock"
        script_socket.unlink(missing_ok=True)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(script_socket))
        os.chmod(script_socket, 0o600)
        listener.listen(64)
        # The runner takes its socket as from systemd: fd 3, LISTEN_FDS=1. Of the environment only that, PATH, and the
        # mark Oy finds an instance's processes by (OY_SVC_STATE): none of the secrets.
        children.append(subprocess.Popen(
            [sys.executable, "-I", "-B", str(HERE / "runner.py"), str(service / f"{service.name}.py")],
            pass_fds=(3,), preexec_fn=lambda: os.dup2(listener.fileno(), 3), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, cwd=service,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LISTEN_FDS": "1", "OY_SVC_STATE": str(state)}))
        listener.close()
        (state / "account").mkdir(mode=0o700, exist_ok=True)
        env = {**os.environ, "YO_STATE": str(state / "account"), "SCRIPT_SOCKET": str(script_socket),
               "SERVICES_DB": str(state / "book.sqlite")}
        env.setdefault("YO_HUB", os.environ.get("OY_SVC_HUB", ""))
        children.append(subprocess.Popen([os.environ.get("YO_SERVICES_BIN", "yo-services"), str(service)], env=env,
                                         stdin=subprocess.DEVNULL))
        while not stopping and all(child.poll() is None for child in children):
            time.sleep(0.2)
    finally:
        # One deadline for both, under the 10 s Oy gives before it ends the whole process group itself.
        for child in children:
            if child.poll() is None:
                child.terminate()
        deadline = time.monotonic() + 5
        for child in children:
            try:
                child.wait(max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    # The executor's exit code tells Oy why (2: a wrong setting); any other end is a failure.
    executor = children[1].returncode if len(children) > 1 else None
    return executor or 1


if __name__ == "__main__":
    sys.exit(main())
