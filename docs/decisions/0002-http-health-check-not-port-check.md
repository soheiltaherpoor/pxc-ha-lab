# 2. A real health check instead of a port check

Status: accepted

## Context

HAProxy's built-in `mysql-check` and plain TCP checks only prove that something accepts connections. A Galera node that has lost quorum, or is still joining, accepts connections and then rejects queries; a check that only looks at the port keeps sending it traffic.

## Decision

A small checker container (`checker/pxc_check.py`) queries each node's `wsrep_*` status variables and answers HTTP 200 only if the node is in the Primary component, `wsrep_ready` is `ON`, and the node is Synced, or Donor when `ALLOW_DONOR=1`. HAProxy uses `option httpchk` against one checker port per node. An unreachable node is unhealthy too.

The checker runs as a separate container rather than inside the database containers, so killing or restarting a node does not take its health endpoint along, and nothing has to be added to the vendor image. The decision itself is a pure function with unit tests.

## Consequences

- An isolated or joining node leaves rotation within a few check intervals, and the `partition` drill asserts this.
- Allowing Donor keeps a node serving while it feeds a joiner. That avoids losing the only writer during a state transfer, at the price of slightly slower responses on that node. Set `ALLOW_DONOR=0` to be stricter.
- The checker needs a database account. It is created without privileges beyond `USAGE`, which is enough for `SHOW STATUS`.
- One more component to run and monitor. A checker that is down makes every node look unhealthy, so HAProxy then serves nothing, which fails safe but loudly.
