#!/usr/bin/env python3
"""HTTP health check for Galera nodes.

One listener per node, like the xinetd clustercheck script but able to watch
several nodes from one container. HAProxy asks "GET /" and treats 200 as
"send traffic here". The decision is a pure function so it can be tested
without a database.
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SYNCED = 4
DONOR = 2
STATUS_VARS = (
    "wsrep_cluster_status",
    "wsrep_ready",
    "wsrep_local_state",
    "wsrep_local_state_comment",
    "wsrep_cluster_size",
)


def decide(status, allow_donor=True):
    """Return (healthy, reason) for a dict of wsrep status variables."""
    cluster = status.get("wsrep_cluster_status", "")
    if cluster != "Primary":
        return False, "cluster status is %s, not Primary" % (cluster or "unknown")
    ready = status.get("wsrep_ready", "")
    if ready != "ON":
        return False, "wsrep_ready is %s" % (ready or "unknown")
    try:
        state = int(status.get("wsrep_local_state", ""))
    except ValueError:
        return False, "wsrep_local_state is missing"
    comment = status.get("wsrep_local_state_comment", "unknown")
    if state == SYNCED:
        return True, "Synced"
    if state == DONOR and allow_donor:
        return True, "Donor/Desynced (allowed)"
    return False, "node state is %s" % comment


def parse_nodes(spec):
    """'pxc1:9201,pxc2:9202' -> [('pxc1', 9201), ('pxc2', 9202)]"""
    nodes = []
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        host, _, port = item.partition(":")
        if not host or not port.isdigit():
            raise ValueError("bad node spec %r, expected host:port" % item)
        nodes.append((host, int(port)))
    if not nodes:
        raise ValueError("NODES is empty")
    return nodes


def fetch_status(host, user, password, timeout=2):
    import pymysql  # imported here so the unit tests do not need it

    conn = pymysql.connect(
        host=host, port=3306, user=user, password=password,
        connect_timeout=timeout, read_timeout=timeout,
    )
    try:
        with conn.cursor() as cur:
            names = ",".join("'%s'" % n for n in STATUS_VARS)
            cur.execute("SHOW GLOBAL STATUS WHERE Variable_name IN (%s)" % names)
            return {k.lower(): v for k, v in cur.fetchall()}
    finally:
        conn.close()


def make_handler(host, user, password, allow_donor):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                status = fetch_status(host, user, password)
                healthy, reason = decide(status, allow_donor)
            except Exception as exc:  # unreachable, refused, timed out: not healthy
                status, healthy, reason = {}, False, "cannot query node: %s" % exc
            body = json.dumps({"node": host, "healthy": healthy, "reason": reason, "status": status}).encode()
            self.send_response(200 if healthy else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    return Handler


def main():
    nodes = parse_nodes(os.environ.get("NODES", ""))
    user = os.environ.get("CHECK_USER", "haproxy_check")
    password = os.environ.get("CHECK_PASSWORD", "")
    allow_donor = os.environ.get("ALLOW_DONOR", "1") == "1"
    servers = [
        ThreadingHTTPServer(("0.0.0.0", port), make_handler(host, user, password, allow_donor))
        for host, port in nodes
    ]
    import threading

    for srv in servers[1:]:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("checking %s" % ", ".join("%s on :%d" % n for n in nodes), flush=True)
    servers[0].serve_forever()


if __name__ == "__main__":
    sys.exit(main())
