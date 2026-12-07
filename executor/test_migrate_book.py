"""migrate_book.py against a book of the executor's own schema (read from src/book.rs) and of the schema before, and a
fake Oy socket that keeps state rows with versions and timers as Oy does. `python3 -B test_migrate_book.py`."""
import contextlib
import http.server
import io
import json
import os
import re
import socketserver
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

import migrate_book

HERE = Path(__file__).resolve().parent
NOW = 1_800_000_000
# The schema before 11/2026, as old executors left it.
OLD = """CREATE TABLE services_yos (id INTEGER PRIMARY KEY, bot TEXT NOT NULL,
    way TEXT NOT NULL CHECK (way IN ('received', 'sent')), at INTEGER NOT NULL, user TEXT,
    cron_due INTEGER CHECK (cron_due IS NULL OR way = 'received'), cron_done INTEGER,
    CHECK (cron_due IS NOT NULL OR (user IS NULL AND cron_done IS NULL))) STRICT"""


def schema() -> str:
    """TABLE and INDEXES of src/book.rs, so this test follows the executor's schema."""
    rust = (HERE / "src" / "book.rs").read_text()
    table = re.search(r'const TABLE: &str = "(.*?)";', rust, re.S).group(1).replace("NAME", "services_yos")
    indexes = re.search(r'const INDEXES: &str = "(.*?)";', rust, re.S).group(1)
    return table + "\n" + indexes


class FakeOy(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path: str):
        self.state: dict[str, tuple[str | None, int]] = {}
        self.timers: dict[str, dict] = {}
        self.puts = 0
        self.timer_puts = 0
        self.lock = threading.Lock()
        super().__init__(path, Handler)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def address_string(self):
        return "local"

    def answer(self, status: int, body: dict | None = None):
        data = json.dumps(body or {}).encode()
        self.send_response(status)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self) -> dict:
        return json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")

    def do_GET(self):
        key = self.path.removeprefix("/state/")
        value, version = self.server.state.get(key, (None, 0))
        self.answer(200 if value is not None else 404, {"value": value, "version": version})

    def do_DELETE(self):
        self.server.timers.pop(self.path.removeprefix("/timers/"), None)
        self.answer(204)

    def do_PUT(self):
        s, body = self.server, self.body()
        with s.lock:
            if self.path.startswith("/timers/"):
                s.timers[self.path.removeprefix("/timers/")] = body
                s.timer_puts += 1
                return self.answer(204)
            key = self.path.removeprefix("/state/")
            _, version = s.state.get(key, (None, 0))
            if body["version"] != version:
                return self.answer(409, {"version": version})
            s.state[key] = (body["value"], version + 1)
            s.puts += 1
            self.answer(200, {"version": version + 1})


def book(path: Path, ddl: str, rows: list[str]) -> None:
    db = sqlite3.connect(path)
    db.executescript(ddl)
    for row in rows:
        db.execute(row)
    db.commit()
    db.close()


ROWS = [
    "INSERT INTO services_salts VALUES ('YoGPT', x'0102'), ('PING', x'0909')",
    "INSERT INTO services_secrets VALUES ('YoGPT', 'anna', x'aa', 'OUT-A'), ('PING', 'bob', x'bb', 'OUT-B')",
    "INSERT INTO services_requests (bot, link, poll, salt, state, at) VALUES ('YoGPT', 'L', x'01', x'02', 's', 1)",
    # anna: two Yos kept, one too old; a reminder waiting, one done, one far too late (carl), and plain traffic.
    f"INSERT INTO services_yos (bot, way, at, user, kind) VALUES ('YoGPT', 'received', {NOW - 10}, 'anna', 'yo')",
    f"INSERT INTO services_yos (bot, way, at, user, kind) VALUES ('YoGPT', 'received', {NOW - 5}, 'anna', 'photo')",
    f"INSERT INTO services_yos (bot, way, at, user, kind) VALUES ('YoGPT', 'received', {NOW - 8 * 86400}, 'anna', 'yo')",
    f"INSERT INTO services_yos (bot, way, at, user, cron_due) VALUES ('YoGPT', 'received', {NOW - 60}, 'dora', {NOW + 600})",
    f"INSERT INTO services_yos (bot, way, at, user, cron_due, cron_done) VALUES ('YoGPT', 'received', 1, 'emil', 5, 6)",
    f"INSERT INTO services_yos (bot, way, at, user, cron_due) VALUES ('YoGPT', 'received', 1, 'carl', {NOW - 2 * 86400})",
    f"INSERT INTO services_yos (bot, way, at) VALUES ('YoGPT', 'sent', {NOW - 1})",
    f"INSERT INTO services_yos (bot, way, at) VALUES ('PING', 'received', {NOW - 1})",
]


class Migrate(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="mb", dir="/tmp"))
        self.db = self.dir / "book.sqlite"
        self.oy = FakeOy(str(self.dir / "oy.sock"))
        threading.Thread(target=self.oy.serve_forever, daemon=True).start()

    def tearDown(self):
        self.oy.shutdown()
        self.oy.server_close()
        for f in self.dir.iterdir():
            f.unlink()
        self.dir.rmdir()

    def run_it(self, *more: str) -> tuple[int, list[dict]]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = migrate_book.main([str(self.db), "YoGPT", "--now", str(NOW), *more])
        return code, [json.loads(line) for line in out.getvalue().splitlines()]

    def value(self, key: str):
        return json.loads(self.oy.state[key][0])

    def test_what_the_mesh_book_reads_and_nothing_else(self):
        book(self.db, schema(), ROWS)
        code, lines = self.run_it("--socket", str(self.oy.server_address))
        self.assertEqual((code, self.oy.puts), (2, 0), "dora's reminder waits: nothing is written before it is sent")
        self.assertFalse(lines[-1]["written"])
        sqlite3.connect(self.db, isolation_level=None).execute("UPDATE services_yos SET cron_done = 1 WHERE user = 'dora'")
        code, lines = self.run_it("--socket", str(self.oy.server_address))
        self.assertEqual(code, 0)
        self.assertEqual(set(self.oy.state), {"salt", "conn:anna", "key:aa", "kept:anna"})
        self.assertEqual(self.value("salt"), "0102")
        self.assertEqual(self.value("conn:anna"), {"key": "aa", "out": "OUT-A"})
        self.assertEqual(self.value("key:aa"), "anna")
        kept = self.value("kept:anna")
        self.assertEqual([k["kind"] for k in kept], ["photo", "yo"], "newest first, the too old one left")
        self.assertTrue(all(isinstance(k["id"], str) and isinstance(k["at"], int) for k in kept))
        self.assertEqual((self.oy.timers, self.oy.timer_puts), ({}, 0), "no timer is ever set")
        summary = lines[-1]
        self.assertEqual((summary["connections"], summary["kept"], summary["reminders_waiting"], summary["requests_left"],
                          summary["traffic_rows_left"], summary["conflicts"]), (1, 2, 0, 1, 7, 0))
        self.assertNotIn("anna", json.dumps(lines[:-1]), "no user in what it prints")
        # Again: nothing changes, nothing is a conflict.
        puts = self.oy.puts
        code, lines = self.run_it("--socket", str(self.oy.server_address))
        self.assertEqual((code, self.oy.puts), (0, puts))
        self.assertTrue(all(l["done"] == "same" for l in lines[:-1]))
        self.assertEqual(sqlite3.connect(self.db).execute("SELECT count(*) FROM services_yos").fetchone()[0], 8)

    def test_a_row_of_the_mesh_is_never_overwritten(self):
        book(self.db, schema(), ROWS)
        self.oy.state["conn:anna"] = (json.dumps({"key": "cc", "out": "NEWER"}), 3)
        self.oy.state["salt"] = (json.dumps("ffff"), 1)
        sqlite3.connect(self.db, isolation_level=None).execute("UPDATE services_yos SET cron_done = 1 WHERE user = 'dora'")
        code, lines = self.run_it("--socket", str(self.oy.server_address))
        self.assertEqual(code, 1)
        self.assertEqual(self.value("conn:anna"), {"key": "cc", "out": "NEWER"})
        self.assertEqual(self.value("salt"), "ffff")
        self.assertNotIn("key:aa", self.oy.state, "no index of a connection the mesh has otherwise")
        self.assertEqual(lines[-1]["conflicts"], 2)

    def test_what_the_mesh_deleted_since_stays_deleted(self):
        book(self.db, schema(), ROWS)
        self.oy.state["conn:anna"] = (None, 2)  # connected once, disconnected since
        self.oy.state["salt"] = (None, 2)
        sqlite3.connect(self.db, isolation_level=None).execute("UPDATE services_yos SET cron_done = 1 WHERE user = 'dora'")
        code, lines = self.run_it("--socket", str(self.oy.server_address))
        self.assertEqual((code, lines[-1]["conflicts"]), (1, 2))
        self.assertEqual((self.oy.state["conn:anna"], self.oy.state["salt"]), ((None, 2), (None, 2)))
        self.assertNotIn("key:aa", self.oy.state, "no index of a connection that is gone")
        self.assertNotIn("kept:anna", self.oy.state)

    def test_dry_run_writes_nothing_and_the_old_schema_has_nothing_to_take(self):
        book(self.db, schema(), ROWS)
        code, lines = self.run_it()
        self.assertEqual((code, self.oy.puts, self.oy.timers), (2, 0, {}))
        self.assertTrue(all(l["done"] == "would write" for l in lines[:-1]) and not lines[-1]["written"])
        os.unlink(self.db)
        book(self.db, OLD, [f"INSERT INTO services_yos (bot, way, at) VALUES ('YoGPT', 'received', {NOW})"])
        code, lines = self.run_it("--socket", str(self.oy.server_address))
        self.assertEqual((code, len(lines), self.oy.puts), (0, 1, 0))
        self.assertEqual(lines[0]["traffic_rows_left"], 1)

    def test_a_legacy_connection_table_with_pending_rows(self):
        """services_secrets of before (src/book.rs, a_book_of_before_is_taken_over): a pending row has no key."""
        book(self.db, OLD + """;
            CREATE TABLE services_secrets (bot TEXT NOT NULL, user TEXT NOT NULL, code BLOB, code_at INTEGER,
            key BLOB UNIQUE, out TEXT, PRIMARY KEY (bot, user)) STRICT;
            INSERT INTO services_secrets VALUES ('YoGPT', 'a', NULL, NULL, x'0a', 'o'), ('YoGPT', 'b', x'01', 1, NULL, NULL);""",
             [])
        code, lines = self.run_it("--socket", str(self.oy.server_address))
        self.assertEqual((code, lines[-1]["connections"]), (0, 1))
        self.assertEqual(set(self.oy.state), {"conn:a", "key:0a"})


if __name__ == "__main__":
    unittest.main()
