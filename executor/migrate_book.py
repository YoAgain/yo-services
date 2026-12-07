"""One service's book from SQLite (the executor before Oy ran it) into the mesh's shared state and timers, as the
executor keeps them there (src/book.rs, mesh_book): its salt, who is connected, what connected users sent, the
reminders that wait. Requests to connect last minutes and are not taken; the anonymous traffic (a row per Yo, no user)
stays in the SQLite file.

  python3 -I migrate_book.py BOOK BOT                  what would be written (nothing is)
  python3 -I migrate_book.py BOOK BOT --socket SOCKET  written through that instance's Oy socket (OY_SVC_SOCKET)

BOOK is read only. BOT is the account's name the rows carry (e.g. YoGPT). A row already on the mesh is never
overwritten: the same value is fine, another is reported and the run ends with 1. Run it again: what is there stays.
Prints one JSON line per write (users only as a short hash) and a summary.
"""
import argparse
import hashlib
import http.client
import json
import socket
import sqlite3
import sys
import time

# As src/book.rs.
KEPT_S = 7 * 86_400
TOO_LATE_S = 86_400
ASKED = 50


def tables(db: sqlite3.Connection) -> set[str]:
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}


def plan(path: str, bot: str, now: int) -> tuple[list[tuple[str, str, object]], dict]:
    """The writes: ("state", KEY, VALUE) and ("timer", ID, {"due": MS, "data": USER}); and what was counted."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    have = tables(db)
    writes: list[tuple[str, str, object]] = []
    counts = {"salt": 0, "connections": 0, "kept": 0, "reminders": 0, "requests_left": 0, "traffic_rows_left": 0}
    if "services_salts" in have:
        for (salt,) in db.execute("SELECT salt FROM services_salts WHERE bot = ?", (bot,)):
            writes.append(("state", "salt", salt.hex()))
            counts["salt"] = 1
    connected = set()
    if "services_secrets" in have:
        for user, key, out in db.execute(
                "SELECT user, key, out FROM services_secrets WHERE bot = ? ORDER BY user", (bot,)):
            writes.append(("state", f"conn:{user}", {"key": key.hex(), "out": out}))
            writes.append(("state", f"key:{key.hex()}", user))
            connected.add(user)
            counts["connections"] += 1
    if "services_requests" in have:
        counts["requests_left"] = db.execute(
            "SELECT count(*) FROM services_requests WHERE bot = ?", (bot,)).fetchone()[0]
    if "services_yos" in have:
        cols = columns(db, "services_yos")
        if "kind" in cols:
            kept: dict[str, list] = {}
            for rowid, user, kind, at in db.execute(
                    "SELECT id, user, kind, at FROM services_yos WHERE bot = ? AND user IS NOT NULL AND kind IS NOT NULL"
                    " AND at > ? ORDER BY at DESC, id DESC", (bot, now - KEPT_S)):
                if user in connected and len(kept.setdefault(user, [])) < ASKED:
                    kept[user].append({"id": str(rowid), "kind": kind, "at": at})
            for user in sorted(kept):
                writes.append(("state", f"kept:{user}", kept[user]))
                counts["kept"] += len(kept[user])
        for user, due in db.execute(
                "SELECT user, max(cron_due) FROM services_yos WHERE bot = ? AND user IS NOT NULL"
                " AND cron_due IS NOT NULL AND cron_done IS NULL AND cron_due > ? GROUP BY user ORDER BY user",
                (bot, now - TOO_LATE_S)):
            writes.append(("state", f"rem:{user}", due))
            writes.append(("timer", f"remind:{user}", {"due": due * 1000, "data": user}))
            counts["reminders"] += 1
        counts["traffic_rows_left"] = db.execute(
            "SELECT count(*) FROM services_yos WHERE bot = ?", (bot,)).fetchone()[0]
    db.close()
    return writes, counts


class Oy:
    """The instance's Oy socket: HTTP/1.1, JSON, one request per connection (as src/mesh.rs)."""

    def __init__(self, path: str):
        self.path = path

    def ask(self, method: str, target: str, body: object = None) -> tuple[int, dict]:
        class Conn(http.client.HTTPConnection):
            def connect(conn):
                conn.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                conn.sock.settimeout(30)
                conn.sock.connect(self.path)

        for _ in range(60):
            c = Conn("localhost")
            try:
                data = None if body is None else json.dumps(body).encode()
                c.request(method, target, body=data, headers={"content-type": "application/json"} if data else {})
                r = c.getresponse()
                text = r.read()
                if r.status == 503:
                    time.sleep(0.5)
                    continue
                return r.status, (json.loads(text) if text.strip() else {})
            finally:
                c.close()
        raise SystemExit(f"{target}: Oy answers 503 for 30 s")

    def state(self, key: str) -> tuple[object, int]:
        status, answer = self.ask("GET", f"/state/{key}")
        value = json.loads(answer["value"]) if status == 200 and isinstance(answer.get("value"), str) else None
        return value, int(answer.get("version", 0))

    def put_if_absent(self, key: str, value: object) -> str:
        """written, same, or other (there already, another value, or deleted on the mesh since: left as it is)."""
        while True:
            old, version = self.state(key)
            if old is not None:
                return "same" if old == value else "other"
            if version != 0:
                # Written once and deleted since (a disconnect, a reminder sent): the mesh's word stands.
                return "other"
            status, _ = self.ask("PUT", f"/state/{key}", {"value": json.dumps(value), "version": version})
            if status == 200:
                return "written"
            if status != 409:
                raise SystemExit(f"state {key}: refused ({status})")

    def timer(self, ident: str, body: dict) -> str:
        status, _ = self.ask("PUT", f"/timers/{ident}", body)
        if status not in (200, 204):
            raise SystemExit(f"timer {ident}: refused ({status})")
        return "written"


def shown(key: str) -> str:
    """A key without its user: the part after ':' as a short hash."""
    kind, _, rest = key.partition(":")
    return f"{kind}:{hashlib.sha256(rest.encode()).hexdigest()[:10]}" if rest else kind


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("book")
    p.add_argument("bot")
    p.add_argument("--socket", help="the instance's Oy socket: write (without: only show)")
    p.add_argument("--now", type=int, default=None, help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    now = a.now if a.now is not None else int(time.time())
    writes, counts = plan(a.book, a.bot, now)
    oy = Oy(a.socket) if a.socket else None
    others = 0
    written: set[str] = set()
    kept_conn: set[str] = set()
    # Reminders' timers after their markers; the index of a key after its connection (as the executor writes them).
    for kind, key, value in writes:
        if oy is None:
            done = "would write"
        elif kind == "state" and key.startswith(("key:", "kept:")) and f"conn:{value if key.startswith('key:') else key[5:]}" not in kept_conn:
            # An index or what was kept, only of a connection the mesh has as this book has it.
            done = "left"
        elif kind == "state":
            done = oy.put_if_absent(key, value)
            if done == "written":
                written.add(key)
            if key.startswith("conn:") and done in ("written", "same"):
                kept_conn.add(key)
        else:
            # A timer only for a marker this run wrote itself (from never written): a timer of an earlier run, or the
            # executor's own, is never replaced (a new occurrence would end a claim of it).
            marker_key = key.replace("remind:", "rem:", 1)
            done = oy.timer(key, value) if marker_key in written else "left"
            # The executor may have set a reminder of its own between the marker and this timer: then its due wins.
            marker, _ = oy.state(marker_key)
            if done == "written" and marker != value["due"] // 1000:
                if isinstance(marker, int):
                    oy.timer(key, {"due": marker * 1000, "data": value["data"]})
                else:
                    oy.ask("DELETE", f"/timers/{key}")
                done = "other"
        others += done == "other"
        print(json.dumps({"kind": kind, "key": shown(key), "done": done}))
    print(json.dumps({"bot": a.bot, "written": oy is not None, **counts, "conflicts": others}))
    return 1 if others else 0


if __name__ == "__main__":
    sys.exit(main())
