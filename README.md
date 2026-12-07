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

Every Oy node runs its own copy of every service ([Oy #1](https://github.com/chriopter/Oy/issues/1),
[spec](https://github.com/chriopter/Oy/blob/main/protocol/SPEC.md#45-services)): the same account, each copy a linked device of its own. Every copy gets every Yo; the one on the node
the Yo came in at claims it first, another only 3 s later. The claim is one write the whole mesh sees, so no Yo is
answered twice, and a copy that dies before it answered hands the Yo to another after 30 s. One that dies between its
claim's end and the answer loses that answer (the price of never answering twice).

- What a service remembers is the mesh's, not a node's: who is connected to a bridge, its requests to connect, what a
  connected user sent, and reminders (Oy's timers: one fires once, on any node, also when the node that set it is gone).
- The other side of a bridge (IFTTT) calls `/v1/svc/NAME/hook/…` at any node, not the entrance: what the entrance
  handed on, Oy hands on. The entrance keeps only the catalog. (Behind the proxy, `api.justyo.app/NAME/…` maps there.)
- Oy starts the copies from the pins in [oy/](oy): the script's runner and Yo's executor, as processes of the node's
  one sandboxed runner (a systemd unit, user `oy-svc`), each in a cgroup of its own with its limits, so one cannot
  starve another. All services of a node share that sandbox (user, network, files): fine, it is all our own code.
  `oy service add ping yo yo/ping ping` starts PING on every node that pins it. The table holds names and arguments,
  never commands; updating a service is a new commit in its pins, node by node.
- Secrets (`YO_HUB_KEYS`, an API key, a bridge's `SERVICES_KEY`): `oy service secret set ping NAME`, the value on stdin.
- [test_mesh.py](test_mesh.py) runs PING, YoGPT, IFTTT and a reminder on three nodes with the real `yo`.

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
| `return_url` | Where `justyo.co/services/NAME` goes back to once the app allowed it |
| `help_url` | Shown to a user who Yos it and is not connected: a picture with its QR code goes back, the script is not asked |
| `call_urls` | Web addresses it may call for a connected user |
| `key_header` | The header with the other side's key; the key itself is the server's |

The other side calls `api.justyo.app/NAME/…`: `event["trigger"]` is `"webhook"`. The server keeps two values per
user: the secret such a call carries, which the script never sees, and `event["out"]`, what the other side knows them by
(the same after a reconnect). `event["keyed"]`: the call has the other side's own key. An empty reply is an empty body.

License and everything else: [Yo](https://github.com/YoAgain/yo#readme).
