"""PING, YoGPT, IFTTT and a reminder service on an Oy mesh of three nodes on this machine, as Oy runs them (Oy spec
4.5): each node an `oy` of the local mesh (Oy's oy-deploy local), every service started the same way by the node's
runner in this user's systemd, the real `yo` CLI as the account of each instance and of the person who Yos them.

Needs OY_DIR (an Oy checkout), OY_BIN, YO_BIN and YO_SERVICES_BIN (built from Yo with --features oy-inbox), a user
systemd; else skipped. `python3 -m pytest test_mesh.py` (about 5 minutes)."""
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
NEED = ("OY_DIR", "OY_BIN", "YO_BIN", "YO_SERVICES_BIN")
pytestmark = pytest.mark.skipif(not all(os.environ.get(v) for v in NEED), reason="needs " + ", ".join(NEED))
if all(os.environ.get(v) for v in NEED):
    sys.path.insert(0, str(Path(os.environ["OY_DIR"]) / "ops" / "deploy"))
    from oy_deploy import local  # noqa: E402

COMMIT = "0123456789abcdef0123456789abcdef01234567"
LATER = '''import json, sys
event = json.load(sys.stdin)
print(json.dumps([{"send": "yo"}] if event["trigger"] == "cron" else [{"remind": event["now"] + 60}]))
'''
KEY, SECRET = "ifttt-service-key-for-tests", "ifttt-client-secret-for-tests"


def toml_value(value) -> str:
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{k} = {toml_value(v)}" for k, v in value.items()) + " }"
    return json.dumps(value)


def pins(services: dict[str, str]) -> str:
    """The pins file as oy-deploy writes it from the operator's [services] (Oy spec 4.5): every service started the
    same way, the script's runner and Yo's executor, its programs this machine's."""
    start = {
        "script": {"program": "/usr/bin/python3", "argv": ["-I", "-B", "{checkout}/runner.py",
                                                            "{checkout}/{dir}/{name}.py"], "listen": True},
        "main": {"program": os.environ["YO_SERVICES_BIN"], "argv": ["{checkout}/{dir}"],
                 "env": {"YO_BIN": os.environ["YO_BIN"], "SCRIPT_SOCKET": "{runtime}/script.sock",
                         "YO_STATE": "{state}/account", "SERVICES_DB": "{state}/book.sqlite"}},
    }
    out = ['app = "yo"', f'commit = "{COMMIT[:7]}"', f"services = {toml_value(services)}"]
    for proc, p in start.items():
        out.append(f"\n[process.{proc}]")
        out += [f"{k} = {toml_value(v)}" for k, v in p.items()]
    return "\n".join(out) + "\n"


class Mesh:
    def __init__(self, tmp: Path):
        self.root = tmp / "m"
        self.local = local.Local(self.root, os.environ["OY_BIN"], out=lambda _: None)
        self.seen: list[dict] = []

    def node(self, i: int) -> dict:
        return self.local.nodes()[i - 1]

    def dir(self, i: int) -> Path:
        return self.local.dir(self.node(i))

    def oy(self, i: int, *args, stdin: str | None = None) -> str:
        return self.local.run([*args, "--config", "oy.toml"], self.dir(i), stdin=stdin)

    def yo(self, state: Path, i: int, *args) -> dict:
        env = {**os.environ, **self.pins, "YO_STATE": str(state), "YO_HUB": self.local.url(self.node(i)),
               "YO_JSON": "1"}
        r = subprocess.run([os.environ["YO_BIN"], *args], capture_output=True, text=True, env=env, timeout=120)
        try:
            return json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {"stderr": r.stderr}
        except json.JSONDecodeError:
            return {"stdout": r.stdout, "stderr": r.stderr}

    def kill(self, i: int) -> None:
        os.kill(self.local.pid(self.node(i)), signal.SIGKILL)
        (self.dir(i) / "oy.pid").unlink(missing_ok=True)

    def alive(self) -> int:
        return next(i for i in (1, 2, 3) if self.local.pid(self.node(i)))

    def got(self, user: str) -> list[dict]:
        """Everything alice was sent so far (synced at a node that is up)."""
        out = self.yo(self.root / "alice", self.alive(), "sync")
        events = out if isinstance(out, list) else out.get("events", [])
        for event in events:
            if event.get("type") == "message" and event.get("from") == user:
                self.seen.append(event)
        return [e for e in self.seen if e.get("from") == user]

    def wait_for(self, user: str, n: int, timeout: float) -> list[dict]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if len(self.got(user)) >= n:
                return self.got(user)
            time.sleep(1)
        raise AssertionError(f"{n} from {user} within {timeout:.0f} s; got {self.seen}")

    def synced(self, query: str, *args) -> list:
        """A synced table as a node that is up has it."""
        db = self.dir(self.alive()) / "murmur-data" / "app.db"
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as c:
            return c.execute(query, args).fetchall()


def test_yo_services_on_a_mesh():
    # Short paths: the yo CLI's control socket lies in each account's directory (a socket path has 107 bytes at most).
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="oym", dir="/tmp"))
    m = Mesh(tmp)
    try:
        m.local.up()
        m.local.add()
        m.local.add()
        d1 = m.dir(1)
        # The app yo beside demo: its certificate under the mesh's trust root, its group keys; on every node.
        (d1 / "yo").mkdir()
        m.local.run(["trust-root", "server", "../root.key", "2", "yo/server.cert"], d1)
        zk = m.local.run(["zk", "new", "yo/zk.params"], d1).strip()
        for i in (1, 2, 3):
            if i > 1:
                shutil.copytree(d1 / "yo", m.dir(i) / "yo")
            with open(m.dir(i) / "oy.toml", "a") as f:
                f.write('\n[apps.yo]\nserver_certificate = "yo/server.cert"\nzk_params = "yo/zk.params"\nlink = true\n')
        # An OHTTP key (the yo CLI talks through OHTTP only), the same on every node.
        m.local.run(["ohttp", "new", "ohttp-pq.key", "3"], d1)
        for i in (2, 3):
            shutil.copy2(d1 / "ohttp-pq.key", m.dir(i) / "ohttp-pq.key")
        os.environ["YO_OHTTP_PQ_KEY_FILE"] = "ohttp-pq.key"
        m.pins = {"YO_HUB_KEYS": m.local.run(["hub-key", "public", "hub.key"], d1).strip(),
                  "YO_TRUST_ROOTS": (m.root / "root.pub").read_text().strip(), "YO_ZK_PARAMS": zk,
                  "YO_OHTTP_KEYS": m.local.run(["ohttp", "public", "ohttp-pq.key", "3", "--mlkem1024"], d1).strip()}
        # This checkout at a commit, with a service that reminds once, a minute later.
        checkout = m.root / "services"
        shutil.copytree(HERE, checkout, ignore=shutil.ignore_patterns(".git", "__pycache__", ".venv"))
        (checkout / "COMMIT").write_text(COMMIT + "\n")
        (checkout / "yo" / "later").mkdir()
        (checkout / "yo" / "later" / "later.py").write_text(LATER)
        (checkout / "yo" / "later" / "later.toml").write_text(
            'names = ["LATER"]\nabout = "A Yo a minute later."\ntriggers = ["yo", "cron"]\n')
        services = {"ping": ("yo/ping", "PING"), "yogpt": ("yo/yogpt", "YoGPT"),
                    "later": ("yo/later", "LATER"), "ifttt": ("partner/ifttt", "IFTTT")}
        for i in (1, 2, 3):
            (m.dir(i) / "services.toml").write_text(pins({name: folder for name, (folder, _) in services.items()}))
        m.local.down(purge=False)
        m.local.up()  # pins, the app yo and the OHTTP key are read at start
        # Each service's account, made by hand on hub-1 (the first instance); the others link themselves.
        for name, (_, account) in services.items():
            state = d1 / "services" / name / "account"
            state.mkdir(parents=True)
            assert "user" in m.yo(state, 1, "register", account), account
        for name in services:
            for key, value in {**m.pins, **({"SERVICES_KEY": KEY, "SERVICES_CLIENT_SECRET": SECRET}
                                            if name == "ifttt" else {})}.items():
                m.oy(1, "service", "secret", "set", name, key, stdin=value + "\n")
            assert "ok" in m.oy(1, "service", "add", name, "yo")
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            listed = json.loads(m.oy(1, "service", "list"))["services"]
            if all(len([x for x in s["instances"] if x["device"] is not None]) == 3 for s in listed):
                break
            time.sleep(2)
        assert all(len([x for x in s["instances"] if x["device"] is not None]) == 3 for s in listed), listed
        assert {s["here"]["running"] for s in listed} == {True} and {s["sandbox"] for s in listed} == {"user"}

        alice = m.root / "alice"
        alice.mkdir()
        assert "user" in m.yo(alice, 2, "register", "alice_tester", "--human")
        who = {account: m.yo(alice, 2, "whois", account)["user"] for _, account in services.values()}

        # PING: a Yo back, once, from the node it came in at (alice's, hub-2).
        m.yo(alice, 2, "PING")
        m.wait_for(who["PING"], 1, 60)
        time.sleep(8)
        assert len(m.got(who["PING"])) == 1, m.seen
        assert m.synced("SELECT DISTINCT node FROM service_claim WHERE service='ping' AND done=1") == [("hub-2",)]

        # YoGPT: a picture, once.
        m.yo(alice, 3, "YoGPT")
        pictures = m.wait_for(who["YoGPT"], 1, 60)
        time.sleep(8)
        assert len(m.got(who["YoGPT"])) == 1 and pictures[0]["content"] == "photo", m.seen
        assert m.synced("SELECT DISTINCT node FROM service_claim WHERE service='yogpt' AND done=1") == [("hub-3",)]

        # LATER: the reminder is the mesh's; its node dies; another node sends it, once.
        m.yo(alice, 2, "LATER")
        deadline = time.monotonic() + 60
        while not (setter := m.synced("SELECT node FROM service_timer WHERE service='later'")):
            assert time.monotonic() < deadline, "no reminder set"
            time.sleep(1)
        m.kill(int(setter[0][0].split("-")[1]))
        m.wait_for(who["LATER"], 1, 150)
        m.local.up()
        time.sleep(10)
        assert len(m.got(who["LATER"])) == 1, m.seen

        # IFTTT: its call comes to any node; one is down, the next answers (again on 503, as a sender does).
        m.kill(1)
        deadline = time.monotonic() + 60
        while True:
            request = urllib.request.Request(m.local.url(m.node(3)) + "/v1/svc/ifttt/hook/ifttt/v1/status",
                                             headers={"IFTTT-Service-Key": KEY})
            try:
                with urllib.request.urlopen(request, timeout=30) as answer:
                    assert answer.status == 200
                    break
            except urllib.error.HTTPError as refused:
                assert refused.code == 503 and time.monotonic() < deadline, refused.read()
                time.sleep(1)
        wrong = urllib.request.Request(m.local.url(m.node(2)) + "/v1/svc/ifttt/hook/ifttt/v1/status",
                                       headers={"IFTTT-Service-Key": "not-the-key-at-all"})
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(wrong, timeout=30)
        assert refused.value.code == 401
        m.local.up()
    finally:
        os.environ.pop("YO_OHTTP_PQ_KEY_FILE", None)
        m.local.down(purge=False)
        subprocess.run(["systemctl", "--user", "stop", "oy-svc-hub-*"], capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)
