#!/usr/bin/env bash
# Shared helpers for the lab scripts. Source this file; do not run it.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# shellcheck disable=SC2034  # used by the scripts that source this file
PROJECT=pxc-ha-lab
PXC_IMAGE=${PXC_IMAGE:-percona/percona-xtradb-cluster:8.0.36-28.1}
export PXC_IMAGE
export PXC_ROOT_PASSWORD=${PXC_ROOT_PASSWORD:-lab-root-password}
export PXC_XTRABACKUP_PASSWORD=${PXC_XTRABACKUP_PASSWORD:-lab-sst-password}
export LAB_CHECK_PASSWORD=${LAB_CHECK_PASSWORD:-lab-check-password}
LAB_APP_PASSWORD=${LAB_APP_PASSWORD:-lab-app-password}

log() { printf '== %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

dc() { docker compose "$@"; }
# The bootstrap layer is only ever used to create a cluster from one node.
dcb() { docker compose -f compose.yaml -f compose.bootstrap.yaml "$@"; }

# Run SQL as root directly on one node.
sql() {
  local node=$1
  shift
  dc exec -T -e MYSQL_PWD="$PXC_ROOT_PASSWORD" "$node" mysql -uroot -N -B -e "$*"
}

# Run SQL as the application user through HAProxy (writer port, then reader port).
# Run a command for at most 20 seconds (GNU timeout; gtimeout on macOS with coreutils).
bounded() {
  if command -v timeout >/dev/null 2>&1; then timeout 20 "$@"
  elif command -v gtimeout >/dev/null 2>&1; then gtimeout 20 "$@"
  else "$@"
  fi
}

# Bounded on purpose: a drill that waits for a failover must be able to notice that
# a connection through HAProxy is stuck instead of blocking until CI cancels it.
app_sql() {
  bounded docker compose exec -T -e MYSQL_PWD="$LAB_APP_PASSWORD" client \
    mysql --connect-timeout=5 -h haproxy -P 3306 -uapp -N -B labdb -e "$*"
}
reader_sql() {
  bounded docker compose exec -T -e MYSQL_PWD="$LAB_APP_PASSWORD" client \
    mysql --connect-timeout=5 -h haproxy -P 3307 -uapp -N -B labdb -e "$*"
}

status_var() { sql "$1" "SHOW GLOBAL STATUS LIKE '$2'" | awk '{print $2}'; }
var_is() { [ "$(status_var "$1" "$2")" = "$3" ]; }
node_synced() { var_is "$1" wsrep_local_state_comment Synced; }
cluster_size_is() { var_is "$1" wsrep_cluster_size "$2"; }
row_count() { sql "$1" "SELECT COUNT(*) FROM labdb.orders"; }

# HTTP status the checker reports for a node (by its checker port), 0 if unreachable.
checker_code() {
  dc exec -T checker python -c '
import sys, urllib.request as u, urllib.error as e
try:
    print(u.urlopen("http://127.0.0.1:%s/" % sys.argv[1], timeout=5).status)
except e.HTTPError as x:
    print(x.code)
except Exception:
    print(0)
' "$1"
}
checker_is() { [ "$(checker_code "$1")" = "$2" ]; }

# True once Docker's health check (a TCP ping on 127.0.0.1) passes. On a node's very
# first start the image's entrypoint runs a temporary server that listens only on a
# socket, and with --wsrep-new-cluster that server is already a Galera node that
# reports Synced. Joining it is a trap: it shuts down, the real server then refuses to
# bootstrap (safe_to_bootstrap: 0) and the joiners are left with no cluster. The TCP
# health check only passes for the final server, so wait for it before anything else.
container_healthy() {
  [ "$(docker inspect -f '{{.State.Health.Status}}' "$(dc ps -q "$1")" 2>/dev/null)" = healthy ]
}

# wait_until "what" SECONDS command args...
wait_until() {
  local what=$1 timeout=$2
  shift 2
  local end=$((SECONDS + timeout))
  until "$@" >/dev/null 2>&1; do
    if ((SECONDS >= end)); then
      echo "timeout after ${timeout}s waiting for: $what" >&2
      return 1
    fi
    sleep 2
  done
}

wait_cluster() { # node size seconds
  wait_until "$1 sees $2 nodes" "$3" cluster_size_is "$1" "$2"
  wait_until "$1 is Synced" "$3" node_synced "$1"
}

# Idempotent on purpose: a retry after an ambiguous failure must not create an error.
insert_row() { app_sql "INSERT INTO orders (id, note) VALUES ($1, '$2') ON DUPLICATE KEY UPDATE note = VALUES(note)"; }

# Start from one node's data as a new cluster, then restart that node normally
# so no container keeps the bootstrap flag. Other nodes join afterwards.
bootstrap_from() {
  local node=$1
  log "bootstrapping a new cluster from $node"
  dcb up -d --no-deps "$node"
  wait_until "$node is Synced" 300 node_synced "$node"
  local other
  for other in pxc1 pxc2 pxc3; do
    [ "$other" = "$node" ] && continue
    dc up -d --no-deps "$other"
  done
  for other in pxc1 pxc2 pxc3; do
    [ "$other" = "$node" ] && continue
    wait_until "$other is Synced" 600 node_synced "$other"
  done
  wait_until "$node sees 3 nodes" 120 cluster_size_is "$node" 3
  log "recreating $node without the bootstrap flag"
  dc up -d --no-deps --force-recreate "$node"
  wait_cluster "$node" 3 300
}

lab_up() {
  log "building the checker image"
  dc build checker
  log "starting pxc1 as the first node"
  dcb up -d --no-deps pxc1
  wait_until "pxc1 is running its final server" 300 container_healthy pxc1
  wait_until "pxc1 is Synced" 300 node_synced pxc1
  log "creating the lab database and users"
  sql pxc1 "
    CREATE DATABASE IF NOT EXISTS labdb;
    CREATE TABLE IF NOT EXISTS labdb.orders (
      id BIGINT NOT NULL PRIMARY KEY,
      note VARCHAR(64) NOT NULL,
      created TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) ENGINE=InnoDB;
    CREATE USER IF NOT EXISTS 'app'@'%' IDENTIFIED WITH mysql_native_password BY '$LAB_APP_PASSWORD';
    GRANT ALL ON labdb.* TO 'app'@'%';
    CREATE USER IF NOT EXISTS 'haproxy_check'@'%' IDENTIFIED WITH mysql_native_password BY '$LAB_CHECK_PASSWORD';
  "
  log "joining pxc2 and pxc3"
  dc up -d --no-deps pxc2 pxc3
  wait_until "pxc2 is Synced" 600 node_synced pxc2
  wait_until "pxc3 is Synced" 600 node_synced pxc3
  wait_until "three nodes" 120 cluster_size_is pxc1 3
  log "recreating pxc1 without the bootstrap flag"
  dc up -d --no-deps --force-recreate pxc1
  wait_cluster pxc1 3 300
  log "starting the checker, HAProxy and the client"
  dc up -d --no-deps checker client
  dc up -d --no-deps haproxy
  wait_until "a write through HAProxy" 120 app_sql "SELECT 1"
  log "cluster is up: writer :${LAB_WRITER_PORT:-13306}, readers :${LAB_READER_PORT:-13307}, stats :${LAB_STATS_PORT:-18404}"
}

lab_down() { dc down -v --remove-orphans; }

lab_diagnostics() {
  echo "---- docker compose ps" >&2
  dc ps -a >&2 || true
  local svc
  for svc in pxc1 pxc2 pxc3 haproxy checker; do
    echo "---- logs: $svc (last 60 lines)" >&2
    dc logs --no-color --tail 60 "$svc" >&2 || true
  done
}
