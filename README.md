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
[spec](https://github.com/chriopter/Oy/blob/main/protocol/SPEC.md#45-services)): the same account, each copy a linked device of its own, nothing copied between nodes. Every copy gets
every Yo; one claims it before it answers. The claim is one write the whole mesh sees, so no Yo is answered twice, and
a copy that dies before it answered hands the Yo to another after 30 s. One that dies between its claim's end and the
answer loses that answer (the price of never answering twice).

- Oy starts the copies itself from a table the nodes share: `oy service add ping yo yo/ping` starts PING on every node
  that pins it, `remove` stops it. A copy without an account links itself through its node.
- A node runs only what its operator pinned: `NAME.oy-service.toml` names the program in this repository
  ([oy_service.py](oy_service.py), which starts the script's runner and Yo's executor, the two processes systemd starts
  without the mesh, but without systemd's sandbox: under Oy both run as Oy's user),
  its commit, the app and the arguments allowed. The table holds names and arguments, never commands. Updating a
  service is a new commit in that pin, node by node.

  ```toml
  [services.ping]
  app     = "yo"
  program = "oy_service.py"
  args    = [["yo/ping"]]
  commit  = "COMMIT OF THIS CHECKOUT"
  ```

- Secrets (an API key): `oy service secret set yogpt NAME`, the value on stdin; every copy gets it as an environment
  variable.
- A script changes nothing: Yo's executor claims each Yo before it answers, and without Oy runs as before.
- Not yet on the mesh: what the executor remembers (reminders, connections of a bridge) is still each node's own; a
  service with `cron` or a `[bridge]` stays pinned on one node until it keeps that in Oy's shared state.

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
