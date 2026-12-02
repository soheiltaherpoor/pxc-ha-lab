#!/usr/bin/env bash
# Bring the cluster back after every node went down (power loss, SIGKILL, host crash).
#
# Why this is a script and not an automatic restart: a node that restarts on its
# own cannot know whether it holds the newest data. Starting a new cluster from the
# wrong node silently throws away every transaction the others committed later.
# This script finds the most advanced node, marks it safe to bootstrap, and starts
# the rest as joiners.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

NODES=(pxc1 pxc2 pxc3)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

volume_of() { printf '%s_%s-data' "$PROJECT" "$1"; }

log "making sure no node is running"
dc stop -t 5 "${NODES[@]}" >/dev/null 2>&1 || true

echo '{' >"$tmp/nodes.json"
first=1
for n in "${NODES[@]}"; do
  vol=$(volume_of "$n")
  log "reading grastate.dat of $n"
  grastate=$(docker run --rm --entrypoint cat -v "$vol:/var/lib/mysql" "$PXC_IMAGE" /var/lib/mysql/grastate.dat) \
    || die "cannot read grastate.dat of $n; is the volume $vol there?"
  recovered=""
  if grep -q '^seqno: *-1' <<<"$grastate" && ! grep -q '^safe_to_bootstrap: *1' <<<"$grastate"; then
    log "$n crashed: asking InnoDB for its last committed position"
    recovered=$(docker run --rm --entrypoint mysqld -v "$vol:/var/lib/mysql" "$PXC_IMAGE" \
      --user=mysql --wsrep-recover --log-error-verbosity=3 2>&1 || true)
  fi
  [ "$first" = 1 ] || echo ',' >>"$tmp/nodes.json"
  first=0
  python3 - "$n" "$grastate" "$recovered" >>"$tmp/nodes.json" <<'PY'
import json, sys
name, grastate, recovered = sys.argv[1:4]
sys.stdout.write(json.dumps(name) + ":" + json.dumps({"grastate": grastate, "recovered": recovered}))
PY
done
echo '}' >>"$tmp/nodes.json"

chosen=$(python3 tools/pxclab.py choose <"$tmp/nodes.json") || die "no safe bootstrap node; see the message above"

log "marking $chosen safe to bootstrap"
vol=$(volume_of "$chosen")
docker run --rm --entrypoint cat -v "$vol:/var/lib/mysql" "$PXC_IMAGE" /var/lib/mysql/grastate.dat \
  | python3 tools/pxclab.py set-safe >"$tmp/grastate.new"
docker run --rm -i --entrypoint sh -v "$vol:/var/lib/mysql" "$PXC_IMAGE" \
  -c 'cat > /var/lib/mysql/grastate.dat' <"$tmp/grastate.new"

bootstrap_from "$chosen"
dc up -d --no-deps checker client haproxy
log "recovered: $chosen led, the others rejoined"
