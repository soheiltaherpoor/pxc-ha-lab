# 3. Explicit bootstrap and recovery

Status: accepted

## Context

Starting a Galera node with the bootstrap flag creates a new cluster from that node's data. If another node holds newer data, or the cluster is still alive, the result is two clusters, or the silent loss of every transaction the other nodes committed later. A container that keeps the flag in its command line does this on every restart.

## Decision

- The normal compose definition never contains the bootstrap flag. It lives in a separate file, `compose.bootstrap.yaml`, used only to create a cluster from one node.
- Every node's configuration lists all peers as its cluster address. A node that cannot reach any peer therefore refuses to start instead of forming a one-node cluster.
- After a bootstrap, the node is recreated without the flag, so a later restart rejoins instead of re-bootstrapping.
- After a full outage, `scripts/recover.sh` chooses the bootstrap node from evidence: `safe_to_bootstrap` where a clean shutdown set it, otherwise the highest position found by `mysqld --wsrep-recover`. `tools/pxclab.py` refuses to choose when a position is unknown or when nodes report different cluster UUIDs.
- Containers use `restart: "no"`, so a crash does not trigger an automatic restart of every node at the same moment.

## Consequences

- A full outage needs a human to run one command. That is deliberate: the cost of waiting a few minutes is small compared with picking the wrong node.
- The recovery procedure is tested by the `full-crash` drill, including the check that a naive restart of all nodes does not form a cluster.
- Galera can sometimes re-form the cluster by itself after a crash: it keeps the last Primary component in `gvwstate.dat` and, if every member comes back together, restores it (`pc.recovery`). That is not something to rely on. A clean stop of everything, a missing node or a lost file leaves no such memory, so the drill deletes the file to test the case that needs an operator.
- Real deployments usually use a supervisor with the same rules (an operator, or systemd units with the bootstrap step kept out of the unit file). The rule that matters is the same: no automatic bootstrap.
- If the position cannot be read, the script stops with a message instead of guessing; the operator then decides, knowing what is at stake.
