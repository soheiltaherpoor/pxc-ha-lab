#!/usr/bin/env bash
# Failure drills against a real three-node cluster. Each drill builds its own
# cluster from scratch, breaks something, and asserts on what a user would see.
#   tests/drills.sh node-loss|partition|full-crash|backup-restore
#   tests/drills.sh all
# KEEP_LAB=1 leaves the stack running afterwards for inspection.
set -euo pipefail
# shellcheck source=../scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/../scripts/lib.sh"

DRILLS="node-loss partition full-crash backup-restore"

fail() { echo "FAIL: $*" >&2; exit 1; }

assert_counts() { # expected node...
  local expected=$1 n got
  shift
  for n in "$@"; do
    got=$(row_count "$n")
    [ "$got" = "$expected" ] || fail "$n has $got rows, expected $expected"
  done
}

checksum_is() { [ "$(sql "$1" "CHECKSUM TABLE labdb.orders" | awk '{print $2}')" = "$2" ]; }

drill_node_loss() {
  lab_up
  log "writing 20 rows through the writer port"
  local i
  for i in $(seq 1 20); do insert_row "$i" before; done

  log "SIGKILL pxc3, a standby: the cluster must keep working"
  dc kill pxc3
  wait_until "cluster size 2" 90 cluster_size_is pxc1 2
  insert_row 21 pxc3-down
  [ "$(reader_sql 'SELECT COUNT(*) FROM orders')" = 21 ] || fail "readers do not see 21 rows"

  # Two of three nodes down is no quorum, so bring pxc3 back before the next failure.
  log "restarting pxc3 and waiting for it to catch up"
  dc start pxc3
  wait_cluster pxc1 3 300
  wait_until "pxc3 passes its health check" 60 checker_is 9203 200

  log "SIGKILL pxc1, the active writer: HAProxy must move writes to another node"
  local start=$SECONDS
  dc kill pxc1
  until insert_row 22 writer-down 2>/dev/null; do
    ((SECONDS - start < 45)) || fail "no node accepted writes 45s after the writer died"
    sleep 1
  done
  local failover=$((SECONDS - start))
  log "writes resumed after ${failover}s"
  ((failover <= 30)) || fail "failover took ${failover}s, limit is 30s"

  log "restarting pxc1: it must rejoin and catch up"
  dc start pxc1
  wait_until "pxc1 is Synced" 300 node_synced pxc1
  wait_cluster pxc2 3 120
  assert_counts 22 pxc1 pxc2 pxc3
  log "node-loss: ok (failover ${failover}s, 22 of 22 acknowledged rows on all nodes)"
}

drill_partition() {
  lab_up
  local i
  for i in $(seq 1 10); do insert_row "$i" before; done

  local cid ip net
  cid=$(dc ps -q pxc3)
  net=${PROJECT}_lab
  ip=$(docker inspect -f "{{(index .NetworkSettings.Networks \"$net\").IPAddress}}" "$cid")
  [ -n "$ip" ] || fail "could not find the IP of pxc3 on $net"

  log "cutting pxc3 off the network (it keeps running)"
  docker network disconnect "$net" "$cid"
  wait_until "pxc3 loses quorum" 120 var_is pxc3 wsrep_cluster_status non-Primary
  wait_until "pxc3 is marked down by its health check" 60 checker_is 9203 503

  log "the isolated node must refuse to serve possibly stale data"
  if sql pxc3 "SELECT COUNT(*) FROM labdb.orders" >/dev/null 2>&1; then
    fail "pxc3 answered a query while outside the Primary component"
  fi

  log "the majority must keep accepting writes"
  insert_row 11 during-partition
  [ "$(reader_sql 'SELECT COUNT(*) FROM orders')" = 11 ] || fail "readers do not see 11 rows"

  log "healing the partition"
  docker network connect --ip "$ip" --alias pxc3 "$net" "$cid"
  wait_until "pxc3 is Synced again" 300 node_synced pxc3
  wait_cluster pxc1 3 120
  wait_until "pxc3 passes its health check" 60 checker_is 9203 200
  assert_counts 11 pxc1 pxc2 pxc3
  log "partition: ok (isolated node refused queries, majority kept writing, node rejoined)"
}

drill_full_crash() {
  lab_up
  local i n
  for i in $(seq 1 15); do insert_row "$i" before; done

  log "SIGKILL all three nodes at once"
  dc kill pxc1 pxc2 pxc3

  # Galera remembers the last Primary component in gvwstate.dat. If every member of
  # it comes back together it re-forms the cluster by itself (pc.recovery), which is
  # fine. A stale or missing file, a lost node or a clean stop of everything leaves
  # no such memory; that is the case that needs an operator, so model it here.
  local vol
  for n in pxc1 pxc2 pxc3; do
    vol=${PROJECT}_${n}-data
    docker run --rm --entrypoint rm -v "$vol:/var/lib/mysql" "$PXC_IMAGE" -f /var/lib/mysql/gvwstate.dat
  done

  log "naive restart of every node: nobody may create a cluster on its own"
  dc up -d --no-deps pxc1 pxc2 pxc3
  sleep 75
  for n in pxc1 pxc2 pxc3; do
    if var_is "$n" wsrep_cluster_status Primary 2>/dev/null; then
      fail "$n formed a Primary component by itself, risking a split brain"
    fi
  done
  dc kill pxc1 pxc2 pxc3 || true

  log "running the recovery procedure"
  bash scripts/recover.sh
  wait_cluster pxc1 3 300
  assert_counts 15 pxc1 pxc2 pxc3
  wait_until "writes through HAProxy" 120 insert_row 16 after-recovery
  log "full-crash: ok (no automatic bootstrap, recovery kept all 15 rows)"
}

drill_backup_restore() {
  lab_up
  local i
  for i in $(seq 1 30); do insert_row "$i" before; done
  local before file
  before=$(sql pxc2 "CHECKSUM TABLE labdb.orders" | awk '{print $2}')

  file=$(bash scripts/backup.sh)
  log "dump written to $file"

  log "dropping the database: every node must lose it, because replication is not a backup"
  sql pxc1 "DROP DATABASE labdb"
  if sql pxc3 "USE labdb" >/dev/null 2>&1; then
    fail "labdb still exists on pxc3 after DROP DATABASE on pxc1"
  fi

  bash scripts/backup.sh restore "$file"
  wait_until "the restored table to match on pxc3" 60 checksum_is pxc3 "$before" \
    || fail "table checksum on pxc3 differs from before the drop (was $before)"
  assert_counts 30 pxc1 pxc2 pxc3
  log "backup-restore: ok (30 rows restored, table checksum identical on every node)"
}

finish() {
  local status=$?
  if [ "$status" -ne 0 ]; then
    lab_diagnostics
  fi
  if [ "${KEEP_LAB:-0}" != 1 ]; then
    lab_down >/dev/null 2>&1 || true
  fi
  exit "$status"
}

run_one() {
  case "$1" in
    node-loss) drill_node_loss ;;
    partition) drill_partition ;;
    full-crash) drill_full_crash ;;
    backup-restore) drill_backup_restore ;;
    *) echo "unknown drill: $1 (known: $DRILLS, all)" >&2; exit 2 ;;
  esac
}

main() {
  [ $# -eq 1 ] || { echo "usage: $0 <drill>|all   drills: $DRILLS" >&2; exit 2; }
  trap finish EXIT
  if [ "$1" = all ]; then
    local d
    for d in $DRILLS; do
      lab_down >/dev/null 2>&1 || true
      run_one "$d"
    done
  else
    run_one "$1"
  fi
}

main "$@"
