# Yo Services

Services you can [Yo](https://github.com/YoAgain/yo). PING and YoGPT run.

| Yo | Does |
|---|---|
| [PING](yo/ping) | Sends back what you send |
| [YoGPT](yo/yogpt) | Thinks for a moment, then sends a picture |

[partner](partner): for another company's service. [IFTTT](partner/ifttt) is planned.

## How it works

To the hub, a service is a user like any other. The server runs its script for each Yo; the script never sees who you
are. [runner.py](runner.py) keeps one process per service, the script read and its modules imported once, and runs it
for each Yo in a fork of that: anew every time, without waiting for Python to start.

```text
                Your phone
                    │
┌───────────────────┴────────────────────┐
│ Hub                                    │
│ Delivers Yos. Cannot read them.        │
└───────────────────┬────────────────────┘
┌───────────────────┴────────────────────┐
│ Executor                               │
│ Has the account. Checks with ping.toml │
└───────────────────┬────────────────────┘
┌───────────────────┴────────────────────┐
│ ping.py                                │
│ Decides the answer. No keys, no net.   │
└────────────────────────────────────────┘
```

## How services run on the mesh

Every Oy node runs its own copy of every service, and the node a Yo arrives at answers it, never twice. What a service
remembers (connections, reminders, web calls of a bridge) is shared by the whole mesh. Every service runs the same way,
in one sandbox with the same limits: a service is just its folder here. Details: [Oy spec §4.5](https://github.com/chriopter/Oy/blob/main/protocol/SPEC.md#45-services)
and [YoAgain/yo#37](https://github.com/YoAgain/yo/issues/37).

<details>
<summary>More</summary>

- Each copy is a linked device of the service's account. The copy on the node the Yo came in at claims it first,
  another only 3 s later; one that dies before it answered hands the Yo on after 30 s.
- Reminders are Oy's timers: one fires once, on any node. A bridge's other side (IFTTT) calls `/v1/svc/NAME/hook/…` at
  any node.
- The operator's config names each service and its folder, and how every service starts (this repo's
  [runner.py](runner.py) for the script, the [executor](executor) beside it). `oy service add ping yo` starts PING everywhere;
  secrets with `oy service secret set ping NAME`, the value on stdin.
- [test_mesh.py](test_mesh.py) runs PING, YoGPT, IFTTT and a reminder on three nodes with the real `yo`; IFTTT end to
  end, each call as IFTTT's Service API and endpoint tests make it, at another node: connect, Yo me, a photo, You Yo
  IFTTT, reconnect, a node down, disconnect from the app.

</details>

## The executor

[executor](executor) holds a service's Yo account (`yo listen` underneath), asks the script, and lets through only what
the service's TOML allows. One binary for every service; a release (`yo-services-linux-x86_64` and its `.sha256`) is what
the mesh's operator pins. `cargo test` in `executor/` (its end-to-end test needs `YO_BIN`, a `yo`).
[migrate_book.py](executor/migrate_book.py) moves a book of before onto the mesh.

## Build one

Copy [template](template): `template.toml` says what it may do, `template.py` does it, `assets/` holds its pictures.
`python3 test.py` checks it. All fields are required.

| | |
|---|---|
| `names` | Its Yo names, one or more; `event["name"]` says which was Yoed |
| `about` | What it does |
| `triggers` | `"yo"`: answers a Yo, remembers nobody |
| | `"cron"`: one reminder per Yo, remembers who until then |

Only of a service that users connect with another one (planned), as `[bridge]`, all five:

| | |
|---|---|
| `client_id` | Who the other side says it is (OAuth 2); its secret is the server's |
| `return_url` | Where `justyo.co/p/services/NAME` goes back to once the app allowed it |
| `help_url` | Shown to a user who Yos it and is not connected: a picture with its QR code goes back, the script is not asked |
| `call_urls` | Web addresses it may call for a connected user |
| `key_header` | The header with the other side's key; the key itself is the server's |

The other side calls `hub.justyo.app/v1/svc/NAME/hook/…` (Oy's web calls of a service, any node): `event["trigger"]` is `"webhook"`. The server keeps two values per
user: the secret such a call carries, which the script never sees, and `event["out"]`, what the other side knows them by
(the same after a reconnect). `event["keyed"]`: the call has the other side's own key. An empty reply is an empty body.

License and everything else: [Yo](https://github.com/YoAgain/yo#readme).
