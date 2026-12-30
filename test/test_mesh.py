"""PING, YoGPT, IFTTT and a reminder service on an Oy mesh of three nodes on this machine, as Oy runs them (Oy spec
4.5): each node an `oy` of the local mesh (Oy's oy-deploy local), every service started the same way by the node's
runner in this user's systemd (`oy service-host`, `oy service-script`), the real `yo` CLI as the account of each
instance and of the people who Yo them. IFTTT calls through the services' API host (`/ifttt/…`).

A rolling upgrade: with OLD_EXECUTOR_BIN (the executor of before, yo-services v0.1.3), hub-1 runs PING, YoGPT and the
reminder with it, hub-2 and hub-3 with Oy; the same accounts, claims and state, each Yo answered once. (IFTTT, never
run by the executor of before, is left out then.)

IFTTT end to end: its calls as IFTTT's Service API and endpoint tests make them (https://ifttt.com/docs/api_reference,
https://ifttt.com/docs/testing), each at another node; connecting as the connect page and the app do it; Yo me, with
a photo; You Yo IFTTT (the realtime call, then IFTTT's poll); reconnect; disconnect from the app; a node down.

Needs OY_DIR (an Oy checkout), OY_BIN (its oy) and YO_BIN, a user systemd; else skipped. "Yo me with photo" fetches IFTTT_PHOTO_URL (a public https JPEG; default one of YoGPT's pictures here, on
GitHub). `python3 -m pytest test/test_mesh.py` (about 8 minutes)."""
import base64
import gzip
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent
NEED = ("OY_DIR", "OY_BIN", "YO_BIN")
OLD = os.environ.get("OLD_EXECUTOR_BIN")
API_HOST = "api.services.test"
pytestmark = pytest.mark.skipif(not all(os.environ.get(v) for v in NEED), reason="needs " + ", ".join(NEED))
if all(os.environ.get(v) for v in NEED):
    sys.path.insert(0, str(Path(os.environ["OY_DIR"]) / "ops" / "deploy"))
    from oy_deploy import local  # noqa: E402

COMMIT = "0123456789abcdef0123456789abcdef01234567"
LATER = '''import json, sys
event = json.load(sys.stdin)
print(json.dumps([{"send": "yo"}] if event["trigger"] == "cron" else [{"remind": event["now"] + 60}]))
'''
# IFTTT's side, as its service's settings would hold them: the service key, the client secret, the endpoint tests'
# account and its key.
KEY, SECRET, TEST_KEY = "ifttt-service-key-for-tests", "ifttt-client-secret-for-tests", "ifttt-test-account-key-x"
CLIENT_ID, BACK = "ifttt", "https://ifttt.com/channels/yo/authorize"
PHOTO = os.environ.get("IFTTT_PHOTO_URL",
                       "https://raw.githubusercontent.com/YoAgain/yo-services/main/yo/yogpt/assets/001.jpg")


def toml_value(value) -> str:
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{k} = {toml_value(v)}" for k, v in value.items()) + " }"
    return json.dumps(value)


def pins(services: dict[str, str], proxy: int, old: str | None = None) -> str:
    """The pins file as oy-deploy writes it from the operator's [services] (Oy spec 4.5): every service started the
    same way, by Oy itself (`{oy}`), or, `old`, its main process by the executor of before. Calls out go through
    `proxy`, which only notes where they go (nothing here reaches IFTTT)."""
    main = {"program": old, "argv": ["{checkout}/{dir}"]} if old else \
        {"program": "{oy}", "argv": ["service-host", "{checkout}/{dir}"]}
    start = {
        "script": {"program": "{oy}", "argv": ["service-script", "{checkout}/{dir}/{name}.py"], "listen": True},
        "main": {**main,
                 "env": {"YO_BIN": os.environ["YO_BIN"], "SCRIPT_SOCKET": "{runtime}/script.sock",
                         "YO_STATE": "{state}/account", "SERVICES_DB": "{state}/book.sqlite",
                         "HTTPS_PROXY": f"http://127.0.0.1:{proxy}"}},
    }
    out = ['app = "yo"', f'commit = "{COMMIT[:7]}"', f"services = {toml_value(services)}"]
    for proc, p in start.items():
        out.append(f"\n[process.{proc}]")
        out += [f"{k} = {toml_value(v)}" for k, v in p.items()]
    return "\n".join(out) + "\n"


class Proxy:
    """An HTTPS proxy that takes no call: it notes the host of each CONNECT and refuses it."""

    def __init__(self):
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.asked: list[str] = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(5)
                try:
                    line = conn.recv(4096).split(b"\r\n", 1)[0].decode()
                    self.asked.append(line)
                    conn.sendall(b"HTTP/1.1 403 Forbidden\r\ncontent-length: 0\r\n\r\n")
                except OSError:
                    pass

    def called(self, host: str) -> int:
        return sum(1 for line in self.asked if line.startswith(f"CONNECT {host}:443 "))


class Mesh:
    def __init__(self, tmp: Path):
        self.root = tmp / "m"
        self.local = local.Local(self.root, os.environ["OY_BIN"], out=lambda _: None)
        self.seen: dict[str, list[dict]] = {}

    def node(self, i: int) -> dict:
        return self.local.nodes()[i - 1]

    def dir(self, i: int) -> Path:
        return self.local.dir(self.node(i))

    def url(self, i: int) -> str:
        return self.local.url(self.node(i))

    def oy(self, i: int, *args, stdin: str | None = None) -> str:
        return self.local.run([*args, "--config", "oy.toml"], self.dir(i), stdin=stdin)

    def yo(self, state: Path, i: int, *args):
        env = {**os.environ, **self.pins, "YO_STATE": str(state), "YO_HUB": self.url(i), "YO_JSON": "1"}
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

    def got(self, user: str, state: Path | None = None) -> list[dict]:
        """Everything `state` (alice) was sent by `user` so far (synced at a node that is up)."""
        state = state or self.root / "alice"
        seen = self.seen.setdefault(str(state), [])
        out = self.yo(state, self.alive(), "sync")
        events = out if isinstance(out, list) else out.get("events", [])
        for event in events:
            if event.get("type") == "message" and event.get("from") == user:
                seen.append(event)
        return [e for e in seen if e.get("from") == user]

    def wait_for(self, user: str, n: int, timeout: float, state: Path | None = None) -> list[dict]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if len(self.got(user, state)) >= n:
                return self.got(user, state)
            time.sleep(1)
        raise AssertionError(f"{n} from {user} within {timeout:.0f} s; got {self.seen}")

    def journal(self, service: str) -> str:
        """What the nodes' runners said of a service lately (for a failure's message)."""
        r = subprocess.run(["journalctl", "--user", "--no-pager", "-n", "400", "-o", "cat", "-u", "oy-svc-hub-*"],
                           capture_output=True, text=True)
        return "\n".join(line for line in r.stdout.splitlines() if f" {service}/" in line)[-6000:]

    def synced(self, query: str, *args) -> list:
        """A synced table as a node that is up has it."""
        db = self.dir(self.alive()) / "murmur-data" / "app.db"
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as c:
            return c.execute(query, args).fetchall()


class Ifttt:
    """IFTTT, as its service API calls a service: its headers, its bodies, each call at the node it is told."""

    def __init__(self, mesh: Mesh):
        self.mesh = mesh

    def ask(self, node: int, method: str, path: str, body=None, *, headers=None, form=None, bearer=None,
            service_key=None, again_on_503=True):
        """One call; (status, headers, the JSON body or None, the text)."""
        # As IFTTT calls it: its API URL prefix https://API_HOST/ifttt (the tunnel's one rule to every node).
        url = self.mesh.url(node) + "/ifttt" + path
        head = {"Host": API_HOST, "Accept": "application/json", "Accept-Charset": "utf-8", "Accept-Encoding": "gzip, deflate",
                "X-Request-ID": uuid.uuid4().hex, **(headers or {})}
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
            head["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body).encode()
            head["Content-Type"] = "application/json"
        if bearer is not None:
            head["Authorization"] = f"Bearer {bearer}"
        if service_key is not None:
            head["IFTTT-Service-Key"] = service_key
        deadline = time.monotonic() + 60
        while True:
            request = urllib.request.Request(url, data=data, method=method, headers=head)
            try:
                with NoRedirect().open(request, timeout=40) as answer:
                    status, got, raw = answer.status, dict(answer.headers.items()), answer.read()
            except urllib.error.HTTPError as refused:
                status, got, raw = refused.code, dict(refused.headers.items()), refused.read()
            if status == 503 and again_on_503 and time.monotonic() < deadline:
                time.sleep(1)  # as IFTTT does: later again
                continue
            break
        got = {k.lower(): v for k, v in got.items()}
        if got.get("content-encoding") == "gzip":
            raw = gzip.decompress(raw)
        text = raw.decode()
        try:
            value = json.loads(text) if text else None
        except json.JSONDecodeError:
            value = None
        return status, got, value, text

    # The endpoint test tool's calls, with IFTTT's own key.
    def status(self, node: int, key=KEY):
        return self.ask(node, "GET", "/ifttt/v1/status", service_key=key)

    def setup(self, node: int, key=KEY):
        return self.ask(node, "POST", "/ifttt/v1/test/setup", service_key=key)

    # A user's: with the access token.
    def user_info(self, node: int, token: str):
        return self.ask(node, "GET", "/ifttt/v1/user/info", bearer=token)

    def trigger(self, node: int, token: str, limit=None, realtime=False, **more):
        body = {"trigger_identity": "f1a2b3c4d5e6", "triggerFields": {}, "user": {"timezone": "Europe/Berlin"},
                "ifttt_source": {"id": "123", "url": "https://ifttt.com/myrecipes/personal/123"}, **more}
        if limit is not None:
            body["limit"] = limit
        return self.ask(node, "POST", "/ifttt/v1/triggers/you_yo_ifttt", body, bearer=token,
                        headers={"X-IFTTT-Realtime": "1"} if realtime else None)

    def yo_me(self, node: int, token: str, fields=None, **more):
        body = {"actionFields": fields if fields is not None else {"photo_url": ""},
                "user": {"timezone": "Europe/Berlin"},
                "ifttt_source": {"id": "124", "url": "https://ifttt.com/myrecipes/personal/124"}, **more}
        if fields is False:
            del body["actionFields"]
        return self.ask(node, "POST", "/ifttt/v1/actions/yo_me", body, bearer=token)

    # Connecting: the authorization URL, the connect page's question, the token URL.
    def authorize(self, node: int, state: str, wrong: dict | None = None):
        query = {"client_id": CLIENT_ID, "response_type": "code", "scope": "ifttt", "state": state,
                 "redirect_uri": BACK, **(wrong or {})}
        return self.ask(node, "GET", "/connect?" + urllib.parse.urlencode(query))

    def page_asks(self, node: int, poll: str):
        return self.ask(node, "POST", "/allowed", {"poll": poll}, headers={"Origin": "https://justyo.co"})

    def token(self, node: int, code: str, *, secret=SECRET, basic=False, **more):
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": BACK, **more}
        headers = None
        if basic:
            auth = base64.b64encode(f"{CLIENT_ID}:{secret}".encode()).decode()
            headers = {"Authorization": f"Basic {auth}"}
        else:
            form |= {"client_id": CLIENT_ID, "client_secret": secret}
        return self.ask(node, "POST", "/token", form=form, headers=headers)


class NoRedirect(urllib.request.OpenerDirector):
    """An opener that hands back a redirect as it is (IFTTT's browser follows it, not this)."""

    def __init__(self):
        super().__init__()
        for handler in (urllib.request.HTTPHandler(), urllib.request.HTTPSHandler()):
            self.add_handler(handler)


@pytest.fixture(scope="module")
def mesh():
    # Short paths: the yo CLI's control socket lies in each account's directory (a socket path has 107 bytes at most).
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="oym", dir="/tmp"))
    m = Mesh(tmp)
    m.proxy = Proxy()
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
            # The services' API host: a top-level key, first.
            config = m.dir(i) / "oy.toml"
            config.write_text(f'service_api_host = "{API_HOST}"\n' + config.read_text())
            with open(config, "a") as f:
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
        shutil.copytree(HERE, checkout, ignore=shutil.ignore_patterns(".git", "__pycache__", ".venv", "target"))
        (checkout / "COMMIT").write_text(COMMIT + "\n")
        (checkout / "yo" / "later").mkdir()
        (checkout / "yo" / "later" / "later.py").write_text(LATER)
        (checkout / "yo" / "later" / "later.toml").write_text(
            'names = ["LATER"]\nabout = "A Yo a minute later."\ntriggers = ["yo", "cron"]\n')
        m.services = {"ping": ("yo/ping", "PING"), "yogpt": ("yo/yogpt", "YoGPT"), "later": ("yo/later", "LATER")}
        if not OLD:
            m.services["ifttt"] = ("partner/ifttt", "IFTTT")
        for i in (1, 2, 3):
            (m.dir(i) / "services.toml").write_text(
                pins({name: folder for name, (folder, _) in m.services.items()}, m.proxy.port, OLD if i == 1 else None))
        m.local.down(purge=False)
        m.local.up()  # pins, the app yo and the OHTTP key are read at start
        # Each service's account, made by hand on hub-1 (the first instance); the others link themselves.
        for name, (_, account) in m.services.items():
            state = d1 / "services" / name / "account"
            state.mkdir(parents=True)
            assert "user" in m.yo(state, 1, "register", account), account
        # The account of IFTTT's endpoint tests: a person's, made by hand; its id and a key for it are secrets.
        m.tester = m.root / "tester"
        m.tester.mkdir()
        tester = m.yo(m.tester, 1, "register", "ifttt_tester", "--human")
        assert "user" in tester, tester
        ifttt = {"SERVICES_KEY": KEY, "SERVICES_CLIENT_SECRET": SECRET, "SERVICES_TEST_USER": tester["user"],
                 "SERVICES_TEST_KEY": TEST_KEY}
        for name in m.services:
            for key, value in {**m.pins, **(ifttt if name == "ifttt" else {})}.items():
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
        m.who = {account: m.yo(alice, 2, "whois", account)["user"] for _, account in m.services.values()}
        yield m
    finally:
        os.environ.pop("YO_OHTTP_PQ_KEY_FILE", None)
        m.proxy.server.close()
        if os.environ.get("KEEP_MESH"):  # to look at it afterwards; then stopped and removed by hand
            print(f"\nthe mesh stays: {m.root}")
        else:
            m.local.down(purge=False)
            subprocess.run(["systemctl", "--user", "stop", "oy-svc-hub-*"], capture_output=True)
            shutil.rmtree(tmp, ignore_errors=True)


def test_yo_services_on_a_mesh(mesh):
    m, who = mesh, mesh.who
    # Not declared external: no address from outside, at the hub's route or the API host.
    for url, host in (("/v1/svc/ping/hook/x", None), ("/ping/x", API_HOST), ("/", API_HOST)):
        request = urllib.request.Request(m.url(1) + url, headers={"Host": host} if host else {})
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(request, timeout=10)
        assert refused.value.code == 404, url
    # PING: a Yo back, once, from the node it came in at (alice's, hub-2).
    m.yo(m.root / "alice", 2, "PING")
    m.wait_for(who["PING"], 1, 60)
    time.sleep(8)
    assert len(m.got(who["PING"])) == 1, m.seen
    assert m.synced("SELECT DISTINCT node FROM service_claim WHERE service='ping' AND done=1") == [("hub-2",)]

    # YoGPT: a picture, once.
    m.yo(m.root / "alice", 3, "YoGPT")
    pictures = m.wait_for(who["YoGPT"], 1, 60)
    time.sleep(8)
    assert len(m.got(who["YoGPT"])) == 1 and pictures[0]["content"] == "photo", m.seen
    assert m.synced("SELECT DISTINCT node FROM service_claim WHERE service='yogpt' AND done=1") == [("hub-3",)]

    # LATER: the reminder is the mesh's; its node dies; another node sends it, once.
    m.yo(m.root / "alice", 2, "LATER")
    deadline = time.monotonic() + 60
    while not (setter := m.synced("SELECT node FROM service_timer WHERE service='later'")):
        assert time.monotonic() < deadline, "no reminder set"
        time.sleep(1)
    m.kill(int(setter[0][0].split("-")[1]))
    m.wait_for(who["LATER"], 1, 150)
    m.local.up()
    time.sleep(10)
    assert len(m.got(who["LATER"])) == 1, m.seen


@pytest.mark.skipif(bool(OLD), reason="the executor of before never ran IFTTT")
def test_ifttt_as_ifttt_calls_it(mesh):
    m, who, ifttt = mesh, mesh.who, Ifttt(mesh)
    alice = m.root / "alice"
    bot = who["IFTTT"]

    # Service status and test setup (IFTTT's endpoint tests), with the service key alone.
    status, head, _, text = ifttt.status(3)
    assert (status, text, head.get("cache-control")) == (200, "", "no-store"), (status, text)
    for wrong in ("not-the-key-at-all", None):
        assert ifttt.status(2, key=wrong)[0] == 401
        assert ifttt.setup(1, key=wrong)[0] == 401
    status, head, setup, text = ifttt.setup(2)
    assert status == 200 and head["content-type"].startswith("application/json"), text
    assert setup["data"]["accessToken"] == TEST_KEY, setup
    samples = setup["data"]["samples"]
    assert "you_yo_ifttt" in samples["triggers"] and "yo_me" in samples["actions"], samples

    # The endpoint tests with the test account's token, each at another node.
    token = setup["data"]["accessToken"]
    status, _, info, text = ifttt.user_info(1, token)
    assert status == 200 and info["data"]["id"] and info["data"]["name"], text
    status, _, items, text = ifttt.trigger(2, token)
    data = items["data"]
    assert status == 200 and len(data) >= 3, text
    assert [d["meta"]["timestamp"] for d in data] == sorted((d["meta"]["timestamp"] for d in data), reverse=True)
    assert len({d["meta"]["id"] for d in data}) == len(data)
    assert all(isinstance(d["meta"]["timestamp"], int) and d["received_at"] and d["kind"] for d in data), data
    assert len(ifttt.trigger(3, token, limit=1)[2]["data"]) == 1
    assert ifttt.trigger(1, token, limit=0)[2]["data"] == []
    assert ifttt.trigger(2, token, some_extra_key_x9="extra")[0] == 200, "with extra data"
    assert ifttt.trigger(3, "not-a-token")[0] == 401
    status, _, done, text = ifttt.yo_me(3, token, samples["actions"]["yo_me"])
    assert status == 200 and done["data"][0]["id"], text
    m.wait_for(bot, 1, 60, state=m.tester)
    assert ifttt.yo_me(1, token, {**samples["actions"]["yo_me"], "x_extra": "1"}, extra_top="y")[0] == 200
    assert ifttt.yo_me(2, "not-a-token")[0] == 401
    status, _, error, text = ifttt.yo_me(2, token, fields=False)
    assert status == 400 and error["errors"][0]["message"], text
    assert ifttt.ask(1, "DELETE", "/ifttt/v1/triggers/you_yo_ifttt/trigger_identity/f1a2b3c4d5e6",
                     bearer=token)[0] == 200
    assert ifttt.ask(3, "POST", "/ifttt/v1/actions/no_such_action", {"actionFields": {}}, bearer=token)[0] == 404

    # Not connected yet: her Yo to IFTTT gets the picture of how to connect, and IFTTT is told nothing.
    before = m.proxy.called("realtime.ifttt.com")
    sent = m.yo(alice, 3, "IFTTT")
    assert "error" not in sent and "stderr" not in sent, sent
    try:
        assert m.wait_for(bot, 1, 60)[-1]["content"] == "photo"
    except AssertionError as late:
        raise AssertionError(f"{late}\n{m.journal('ifttt')}") from None
    assert m.proxy.called("realtime.ifttt.com") == before

    # Connect, as IFTTT and the connect page begin it, and alice's app allows it (yo://services/ifttt/connect).
    for wrong in ({"client_id": "someone"}, {"redirect_uri": "https://example.invalid/back"},
                  {"response_type": "token"}, {"state": ""}):
        assert ifttt.authorize(1, "s", wrong)[0] == 400, wrong
    connected = connect(m, ifttt, alice, "state-1&x", (1, 2, 3))
    key = connected["access_token"]
    assert connected["token_type"] == "Bearer" and "refresh_token" not in connected, connected
    status, _, info, text = ifttt.user_info(2, key)
    assert status == 200, text
    out = info["data"]["id"]
    assert out and len(out) <= 200 and out != key and who["IFTTT"] not in out, info
    listed = m.yo(alice, 2, "services")
    assert [(c["name"], c["connected"]) for c in listed] == [("IFTTT", True)], listed
    # Test setup with a user's token besides the service key: never the test account's token.
    status, _, _, text = ifttt.ask(1, "POST", "/ifttt/v1/test/setup", service_key=KEY, bearer=key)
    assert status != 200 and TEST_KEY not in text, (status, text)
    # A refresh token: none was handed out, the access token does not expire (IFTTT's rule for that).
    status, _, refused, _ = ifttt.ask(3, "POST", "/token", form={
        "grant_type": "refresh_token", "refresh_token": key, "client_id": CLIENT_ID, "client_secret": SECRET})
    assert status == 400 and refused["error"] == "unsupported_grant_type", refused

    # Yo me: at another node than the one that took the connect; then with a photo.
    status, _, done, text = ifttt.yo_me(3, key)
    assert status == 200 and done["data"][0]["id"], text
    assert m.wait_for(bot, 2, 60)[-1]["content"] == "yo"
    status, _, done, text = ifttt.yo_me(1, key, {"photo_url": PHOTO})
    assert status == 200, text
    assert m.wait_for(bot, 3, 60)[-1]["content"] == "photo"
    status, _, error, text = ifttt.yo_me(2, key, {"photo_url": 7})
    assert status == 400 and error["errors"][0]["status"] == "SKIP", text

    # You Yo IFTTT: the service tells IFTTT (realtime, through the proxy), IFTTT asks the trigger: her Yo, then her photo.
    before = m.proxy.called("realtime.ifttt.com")
    assert ifttt.trigger(2, key)[2]["data"] == [], "nothing yet"
    m.yo(alice, 3, "IFTTT")
    deadline = time.monotonic() + 60
    while m.proxy.called("realtime.ifttt.com") == before:
        assert time.monotonic() < deadline, f"no realtime call: {m.proxy.asked}"
        time.sleep(1)
    status, _, items, text = ifttt.trigger(1, key, realtime=True)
    assert status == 200 and [d["kind"] for d in items["data"]] == ["yo"], text
    photo = m.root / "photo.jpg"
    shutil.copy(HERE / "yo" / "yogpt" / "assets" / "001.jpg", photo)
    m.yo(alice, 2, "IFTTT", "--photo", str(photo))
    deadline = time.monotonic() + 60
    while len((items := ifttt.trigger(3, key, realtime=True)[2]["data"])) < 2:
        assert time.monotonic() < deadline, items
        time.sleep(1)
    assert [d["kind"] for d in items] == ["photo", "yo"], items
    assert items[0]["meta"]["timestamp"] >= items[1]["meta"]["timestamp"]
    assert ifttt.trigger(2, key, limit=1)[2]["data"] == items[:1]
    assert len(m.got(bot)) == 3, "IFTTT answers her Yo to it with nothing"

    # Reconnect: a new token, the old one gone, the same id at IFTTT.
    again = connect(m, ifttt, alice, "state-2", (3, 1, 2))["access_token"]
    assert again != key and ifttt.user_info(1, key)[0] == 401
    assert ifttt.user_info(3, again)[2]["data"]["id"] == out

    # A node down: IFTTT's calls go to the others.
    m.kill(1)
    assert ifttt.yo_me(2, again)[0] == 200
    m.wait_for(bot, 4, 90)
    assert ifttt.trigger(3, again)[0] == 200
    m.local.up()

    # Disconnect, from the app's Settings › Devices › Services (the core's disconnect, as the CLI's): the bot stops.
    assert "error" not in m.yo(alice, 2, "services", "disconnect", "IFTTT")
    deadline = time.monotonic() + 60
    while (listed := m.yo(alice, 3, "services")) != []:
        assert time.monotonic() < deadline, f"still connected: {listed}"
        m.got(bot)  # her app syncs: the bot's answer, ended
        time.sleep(1)
    for node in (1, 2, 3):
        assert ifttt.user_info(node, again)[0] == 401
        assert ifttt.yo_me(node, again)[0] == 401
        assert ifttt.trigger(node, again)[0] == 401
    before = m.proxy.called("realtime.ifttt.com")
    sent = m.yo(alice, 2, "IFTTT")
    assert "error" not in sent and "stderr" not in sent, sent
    try:
        help = m.wait_for(bot, 5, 90)[-1]
    except AssertionError as late:
        raise AssertionError(f"{late}\n{m.journal('ifttt')}") from None
    assert help["content"] == "photo", "not connected: the picture of how to"
    time.sleep(5)
    assert m.proxy.called("realtime.ifttt.com") == before, "IFTTT is not told of a Yo of hers any more"
    assert len(m.got(bot)) == 5
    # What IFTTT kept of her is gone from the mesh's state; only hashes of keys were ever there.
    rows = m.synced("SELECT key, value FROM service_state WHERE service='ifttt'")
    assert not any(k.startswith(("conn:", "kept:", "key:")) and v is not None for k, v in rows), rows
    assert not any(again in (v or "") or key in (v or "") or again in k or key in k for k, v in rows)


def connect(m: Mesh, ifttt: Ifttt, alice: Path, state: str, nodes: tuple[int, int, int]) -> dict:
    """IFTTT sends alice to the authorization URL at one node; the connect page shows the link and asks another node
    meanwhile; her app allows it (as yo://services/ifttt/connect?code=… does); IFTTT exchanges the code at the
    third. The token's answer."""
    status, head, _, text = ifttt.authorize(nodes[0], state)
    assert status == 303, text
    page, fragment = head["location"].split("#")
    assert page == "https://justyo.co/p/services/ifttt", page
    told = dict(p.split("=", 1) for p in fragment.split("&"))
    code, poll = told["code"], told["poll"]
    assert len(code) == 43 and len(poll) == 43 and code != poll
    # The page asks before she allowed it: waiting (Oy's hook holds the question up to 18 s).
    status, head, said, _ = ifttt.page_asks(nodes[1], poll)
    assert (status, said, head.get("access-control-allow-origin")) == (200, {"request": "waiting"},
                                                                      "https://justyo.co"), said
    preflight = ifttt.ask(nodes[1], "OPTIONS", "/allowed", headers={
        "Origin": "https://justyo.co", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type"})
    assert preflight[0] == 204 and preflight[1]["access-control-allow-origin"] == "https://justyo.co"
    # The app, from the link the page shows (yo://services/ifttt/connect?code=CODE): "Connect IFTTT?" Allow.
    answer = m.yo(alice, nodes[2], "services", "connect", "IFTTT", code)
    assert "error" not in answer, answer
    deadline = time.monotonic() + 60
    while True:
        status, _, said, text = ifttt.page_asks(nodes[1], poll)
        if said and said.get("request") == "allowed":
            break
        assert status == 200 and said == {"request": "waiting"} and time.monotonic() < deadline, text
    back = urllib.parse.urlsplit(said["url"])
    assert f"{back.scheme}://{back.netloc}{back.path}" == BACK, said
    query = dict(urllib.parse.parse_qsl(back.query))
    assert query["state"] == state and set(query) == {"code", "state"}, query
    # IFTTT exchanges the code, at another node: a wrong secret, a wrong code, then the right one, once.
    assert ifttt.token(nodes[2], query["code"], secret="wrong-secret-of-someone")[2] == {"error": "invalid_client"}
    assert ifttt.token(nodes[2], code)[2] == {"error": "invalid_grant"}, "the link's code is not the code"
    status, head, token, text = ifttt.token(nodes[2], query["code"], basic=state == "state-2")
    assert status == 200 and head["content-type"].startswith("application/json"), text
    assert ifttt.token(nodes[0], query["code"])[2] == {"error": "invalid_grant"}, "once"
    assert ifttt.page_asks(nodes[0], poll)[2] == {"request": "over"}
    # Her app is told: connected.
    deadline = time.monotonic() + 60
    while not any(c.get("connected") for c in m.yo(alice, nodes[1], "services") or []):
        m.yo(alice, nodes[1], "sync")
        assert time.monotonic() < deadline, "the app was not told"
        time.sleep(1)
    return token
