# Yo Services

Services you can [Yo](https://github.com/YoAgain/yo). PING and YoGPT run.

| Yo | Does |
|---|---|
| [PING](yo/ping) | Sends back what you send |
| [YoGPT](yo/yogpt) | Thinks for a moment, then sends a picture |

[partner](partner): for another company's service. [IFTTT](partner/ifttt) is planned.

## How it works

To the hub, a service is a user like any other. [Oy](https://github.com/chriopter/Oy) runs every service on every
node the same way: `oy service-host` holds the account, claims each Yo, asks the script and does only what the
service's TOML allows; `oy service-script` runs the script, each Yo in a fork of one Python process. This repository
holds only the services: a folder each, its TOML, its script, its pictures. The script never sees who you are.

```text
                Your phone
                    │
┌───────────────────┴────────────────────┐
│ Hub                                    │
│ Delivers Yos. Cannot read them.        │
└───────────────────┬────────────────────┘
┌───────────────────┴────────────────────┐
│ oy service-host                        │
│ Has the account. Checks with ping.toml │
└───────────────────┬────────────────────┘
┌───────────────────┴────────────────────┐
│ ping.py                                │
│ Decides the answer. No keys, no net.   │
└────────────────────────────────────────┘
```

## How services run on the mesh

Every Oy node runs its own copy of every service, and the node a Yo arrives at answers it, never twice. What a service
remembers (connections, reminders, web calls of a bridge) is shared by the whole mesh. Details:
[Oy spec §4.5](https://github.com/chriopter/Oy/blob/main/protocol/SPEC.md#45-services) and
[YoAgain/yo#37](https://github.com/YoAgain/yo/issues/37).

<details>
<summary>More</summary>

- Each copy is a linked device of the service's account. The copy on the node the Yo came in at claims it first,
  another only 3 s later; one that dies before it answered hands the Yo on after 30 s.
- Reminders are Oy's timers: one fires once, on any node.
- Only a service with `external = true` has an address from outside: `api.justyo.app/NAME/…` (Oy's
  `/v1/svc/NAME/hook/…`), at any node. Every other one: `404`.
- The operator's config names each service and its folder; every service starts the same way (`{oy} service-host`,
  `{oy} service-script`). `oy service add ping yo` starts PING everywhere; secrets with
  `oy service secret set ping NAME`, the value on stdin.
- [test/test_mesh.py](test/test_mesh.py) runs PING, YoGPT, IFTTT and a reminder on three nodes with the real `yo`; IFTTT end to
  end through the API host, each call as IFTTT's Service API and endpoint tests make it, at another node: connect,
  Yo me, a photo, You Yo IFTTT, reconnect, a node down, disconnect from the app. With `OLD_EXECUTOR_BIN` one node runs
  the executor of before (v0.1.3) beside Oy: a rolling update.

</details>

## Build one

Copy [_template](_template) to `GROUP/NAME/` and rename its files to `NAME.toml` and `NAME.py`: the TOML says what it may
do, the script does it, `assets/` holds its pictures. A folder named `_…` is never a service (Oy and oy-deploy refuse
it), so `_template` is never deployed.
`python3 test/test.py` checks it (with `OY_BIN`, an `oy`, also as Oy runs it). All fields are required but `external` and `awake`.

| | |
|---|---|
| `names` | Its Yo names, one or more; `event["name"]` says which was Yoed |
| `about` | What it does |
| `triggers` | `"yo"`: answers a Yo, remembers nobody |
| | `"cron"`: one reminder per Yo, remembers who until then |
| `external` | Optional, `true`: it has an address from outside, `api.justyo.app/NAME/…` |
| `awake` | Optional, `true`: it never sleeps, so its first answer after a quiet while is fast too; about 9 MB a node. Only once every node runs Oy 0.10.1: an older one refuses the definition |

Only of a service that users connect with another one, with `external = true`, as `[bridge]`, all five:

| | |
|---|---|
| `client_id` | Who the other side says it is (OAuth 2); its secret is the server's |
| `return_url` | Where `justyo.co/p/services/NAME` goes back to once the app allowed it |
| `help_url` | Shown to a user who Yos it and is not connected: a picture with its QR code goes back, the script is not asked |
| `call_urls` | Web addresses it may call for a connected user |
| `key_header` | The header with the other side's key; the key itself is the server's |

The other side calls `api.justyo.app/NAME/…` (Oy's web calls of a service, any node): `event["trigger"]` is `"webhook"`. The server keeps two values per
user: the secret such a call carries, which the script never sees, and `event["out"]`, what the other side knows them by
(the same after a reconnect). `event["keyed"]`: the call has the other side's own key. An empty reply is an empty body.

License and everything else: [Yo](https://github.com/YoAgain/yo#readme).
