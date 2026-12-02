# 1. One writer, many readers

Status: accepted

## Context

Galera lets every node accept writes. That sounds like free scaling, but writes to the same rows on different nodes conflict at certification time: one transaction wins and the other is rolled back with a deadlock error the application did not expect. Applications rarely retry correctly, and the failures show up under load, in production.

## Decision

HAProxy sends writes to a single node (`pxc1`) and keeps `pxc2` and `pxc3` as `backup` servers that take over only when it is unhealthy. Reads go to a separate port and are spread across every healthy node with `leastconn`.

## Consequences

- Conflicting writes cannot happen between nodes in normal operation, so applications see the behaviour of a single primary.
- Failover is a health-check decision in HAProxy, not a cluster election. It takes a few seconds, during which new writes fail; open sessions on the failed node are closed so clients reconnect.
- Write throughput is that of one node. Teams that need more must shard or accept multi-writer conflicts and handle them in the application.
- Reads from a replica node can be marginally behind the writer. For read-your-writes behaviour set `wsrep_sync_wait` on the session or read from the writer port.
