#!/usr/bin/env python3
"""Helpers for recovering a Galera cluster after every node went down.

Decides which node may safely bootstrap a new cluster. Pure functions plus a
tiny CLI, so the decision is testable without Docker:

    pxclab.py choose < nodes.json     prints the node to bootstrap from
    pxclab.py set-safe < grastate.dat prints the file with safe_to_bootstrap: 1

nodes.json maps a node name to {"grastate": <file text>, "recovered": <text
that may contain "Recovered position: uuid:seqno">}.
"""
import json
import re
import sys

ZERO_UUID = "00000000-0000-0000-0000-000000000000"
RECOVERED_RE = re.compile(r"Recovered position:\s*([0-9a-fA-F-]{36}):(-?\d+)")


def parse_grastate(text):
    """Parse the contents of grastate.dat."""
    fields = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    if "uuid" not in fields:
        raise ValueError("grastate.dat has no uuid line")
    try:
        seqno = int(fields.get("seqno", "-1"))
        safe = int(fields.get("safe_to_bootstrap", "0"))
    except ValueError as exc:
        raise ValueError("grastate.dat has a non-numeric field: %s" % exc)
    return {"uuid": fields["uuid"], "seqno": seqno, "safe_to_bootstrap": safe}


def parse_recovered(text):
    """Find 'Recovered position: uuid:seqno' in mysqld --wsrep-recover output."""
    found = RECOVERED_RE.findall(text or "")
    if not found:
        return None
    uuid, seqno = found[-1]
    return uuid, int(seqno)


def choose_bootstrap(nodes):
    """Pick the node to bootstrap from.

    nodes: {name: {"grastate": dict from parse_grastate,
                   "recovered": (uuid, seqno) or None}}
    Returns (name, reason). Raises ValueError when no safe choice exists.
    """
    if not nodes:
        raise ValueError("no nodes given")
    positions = {}
    uuids = set()
    for name, info in sorted(nodes.items()):
        state = info["grastate"]
        seqno = state["seqno"]
        uuid = state["uuid"]
        if seqno < 0 and info.get("recovered"):
            rec_uuid, seqno = info["recovered"]
            if uuid == ZERO_UUID:
                uuid = rec_uuid
        if uuid != ZERO_UUID:
            uuids.add(uuid)
        positions[name] = seqno
    unknown = sorted(n for n, s in positions.items() if s < 0)
    if unknown:
        raise ValueError(
            "cannot determine the last committed position of: %s "
            "(run mysqld --wsrep-recover on them)" % ", ".join(unknown)
        )
    if len(uuids) > 1:
        raise ValueError(
            "nodes belong to different clusters (%s); refusing to pick one"
            % ", ".join(sorted(uuids))
        )
    flagged = sorted(n for n, i in nodes.items() if i["grastate"]["safe_to_bootstrap"] == 1)
    if flagged:
        top_flagged = max(positions[n] for n in flagged)
        best = sorted(n for n in flagged if positions[n] == top_flagged)[0]
        return best, "safe_to_bootstrap is already 1 (seqno %d)" % top_flagged
    top = max(positions.values())
    best = sorted(n for n, s in positions.items() if s == top)[0]
    return best, "highest committed seqno %d" % top


def set_safe_to_bootstrap(text):
    """Return grastate.dat text with safe_to_bootstrap set to 1."""
    if re.search(r"^safe_to_bootstrap:", text, re.M):
        return re.sub(r"^safe_to_bootstrap:.*$", "safe_to_bootstrap: 1", text, flags=re.M)
    return text.rstrip("\n") + "\nsafe_to_bootstrap: 1\n"


def _cmd_choose():
    raw = json.load(sys.stdin)
    nodes = {}
    for name, info in raw.items():
        nodes[name] = {
            "grastate": parse_grastate(info["grastate"]),
            "recovered": parse_recovered(info.get("recovered", "")),
        }
    name, reason = choose_bootstrap(nodes)
    print(name)
    print("bootstrap node: %s (%s)" % (name, reason), file=sys.stderr)


def main(argv):
    if len(argv) != 2 or argv[1] not in ("choose", "set-safe"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        if argv[1] == "choose":
            _cmd_choose()
        else:
            sys.stdout.write(set_safe_to_bootstrap(sys.stdin.read()))
    except (ValueError, KeyError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
