# pxc-ha-lab

[![CI](https://github.com/soheiltaherpoor/pxc-ha-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/soheiltaherpoor/pxc-ha-lab/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A three-node Percona XtraDB Cluster behind HAProxy that you can break on purpose. Four scripted drills kill nodes, cut the network, crash the whole cluster and drop a database, then assert that writes failed over, the isolated node refused stale reads, no node started a split-brain cluster by itself, and a backup brought the data back. CI runs every drill on a real cluster.

## Why

Galera clusters fail in ways that look fine until they are not: a node that restarts and bootstraps a second cluster, a health check that only proves the port is open, a `DROP DATABASE` replicated to every node in milliseconds. Reading about these is easy. This repository makes each one happen in about five minutes so you can see what the cluster does, what HAProxy does, and what you have to do.

## How it fits together

```mermaid
flowchart LR
    app([client]) -->|:13306 writes| ha[HAProxy]
    app -->|:13307 reads| ha
    ha --> n1[pxc1]
    ha --> n2[pxc2]
    ha --> n3[pxc3]
    chk[checker: HTTP 200 or 503 per node] -.->|SHOW STATUS| n1
    chk -.-> n2
    chk -.-> n3
    ha -.->|GET / on :9201-9203| chk
    n1 <-->|Galera replication| n2
    n2 <-->|Galera replication| n3
    n1 <-->|Galera replication| n3
```

- **Writes** go to one node at a time (`pxc1`; `pxc2` and `pxc3` take over only if it is out).
- **Reads** are spread across every healthy node.
- **Health** is decided by a small checker, not by whether the port answers. A node is used only if it is in the Primary component and Synced (or Donor).

## Try it

Needs Docker with Compose v2 and Bash (Linux, macOS, or WSL on Windows). About 2 GB of free memory.

```sh
make up        # build, bootstrap pxc1, join pxc2 and pxc3, start HAProxy (about 3 minutes)
make status    # state of each node as it sees itself
make down      # stop everything and delete the volumes
```

The writer is on `localhost:13306`, the readers on `localhost:13307` and the HAProxy stats page on `http://localhost:18404`. The user is `app`, the password `lab-app-password`, the database `labdb`. These are lab defaults and can be overridden with environment variables (see [SECURITY.md](SECURITY.md)).

## The drills

```sh
make drill DRILL=node-loss
make drills                    # all four, one after another
KEEP_LAB=1 make drill DRILL=partition   # leave the stack running to look around
```

| Drill | What it does | What it asserts |
| --- | --- | --- |
| `node-loss` | `SIGKILL` a standby, then the active writer | The cluster keeps accepting writes; HAProxy moves writes to another node within 30 seconds; both nodes rejoin and every acknowledged row is on all three |
| `partition` | Disconnects one node from the network while it keeps running | It drops out of the Primary component, fails its health check and refuses queries instead of serving stale data; the majority keeps writing; the node rejoins and catches up |
| `full-crash` | `SIGKILL` all three nodes at once, forget the last Primary component, then restart them naively | No node forms a cluster on its own; `scripts/recover.sh` picks the most advanced node, bootstraps from it, and no row is lost |
| `backup-restore` | Dumps the database, then `DROP DATABASE` on one node | The drop reaches every node; restoring the dump brings back an identical table checksum on all three |

## Recovering after every node went down

```sh
make recover
```

`scripts/recover.sh` reads `grastate.dat` from each node's volume. After a crash it asks InnoDB for the last committed position (`mysqld --wsrep-recover`), chooses the node with the highest one, marks it `safe_to_bootstrap: 1`, starts a new cluster from it with the bootstrap override file, lets the others join, and then restarts the first node without the bootstrap flag. The choice is made by `tools/pxclab.py`, which refuses to guess when a position is unknown or when the nodes belong to different clusters. Why this is not automatic is in [ADR 3](docs/decisions/0003-explicit-bootstrap-and-recovery.md).

## What CI proves

| Job | What it checks |
| --- | --- |
| `test` | Python 3.9, 3.12 and 3.13: the health-check decision, the recovery chooser, and cross-file invariants (compose, HAProxy ports, bootstrap flag, CI matrix against the drill list) |
| `lint` | yamllint, `docker compose config`, `haproxy -c` on the real config, ShellCheck |
| `drill` | One job per drill, each on a fresh three-node cluster |

## Limitations

- **Single host.** Three containers on one Docker network. Killing a container is not the same as losing a machine or a rack; there is no disk, kernel or switch failure here.
- **No TLS and default passwords.** Fine for a lab on your machine, not for anything else ([SECURITY.md](SECURITY.md)).
- **Three nodes lose quorum if two fail.** The drills never take down two nodes at once while expecting service. Two failures need an arbitrator or a manual bootstrap, which is the `full-crash` drill.
- **The failover limit is generous.** The drill allows 30 seconds, which covers slow CI machines. HAProxy's checks themselves take a few seconds; read the "writes resumed after Ns" line in the output for the real number on your hardware.
- **The partition drill cuts a node off completely.** It does not test the harder case of a node that can reach its clients but not its peers; the health-check logic for that case is covered by unit tests only.
- **The backup is a logical dump of one database.** It shows the idea, not a production backup strategy: no point-in-time recovery, no encryption, no off-host copy. See [backup-restore-verify](https://github.com/soheiltaherpoor/backup-restore-verify) for backups that prove themselves, and [slo-observability-pack](https://github.com/soheiltaherpoor/slo-observability-pack) for alerting on what you run.
- **Pinned to one image.** `percona/percona-xtradb-cluster:8.0.36-28.1`. Other versions may behave differently, especially around the container entrypoint.

## Design decisions

1. [One writer, many readers](docs/decisions/0001-one-writer-many-readers.md)
2. [A real health check instead of a port check](docs/decisions/0002-http-health-check-not-port-check.md)
3. [Explicit bootstrap and recovery](docs/decisions/0003-explicit-bootstrap-and-recovery.md)

## License

MIT. See [LICENSE](LICENSE).
