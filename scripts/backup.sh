#!/usr/bin/env bash
# Logical backup and restore of the lab database.
#   scripts/backup.sh                 dump labdb from one node, print the file name
#   scripts/backup.sh restore FILE    load a dump through pxc1
# A cluster replicates DROP DATABASE as faithfully as it replicates data, so
# replication is not a backup; this is the copy that survives a bad statement.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

case "${1:-dump}" in
  dump)
    dir=${BACKUP_DIR:-backups}
    mkdir -p "$dir"
    out="$dir/labdb-$(date +%Y%m%d-%H%M%S).sql"
    node=${BACKUP_NODE:-pxc3}
    log "dumping labdb from $node"
    # --skip-add-locks: LOCK TABLES in the dump is refused by pxc_strict_mode=ENFORCING on restore.
    dc exec -T -e MYSQL_PWD="$PXC_ROOT_PASSWORD" "$node" \
      mysqldump -uroot --single-transaction --skip-add-locks --routines --triggers --databases labdb >"$out"
    [ -s "$out" ] || die "dump is empty"
    # shellcheck disable=SC2016  # the backticks are literal, part of the dump syntax
    grep -q 'CREATE TABLE `orders`' "$out" || die "dump has no orders table"
    echo "$out"
    ;;
  restore)
    file=${2:?usage: backup.sh restore FILE}
    [ -s "$file" ] || die "no such dump: $file"
    log "restoring $file through pxc1"
    dc exec -T -e MYSQL_PWD="$PXC_ROOT_PASSWORD" pxc1 mysql -uroot <"$file"
    ;;
  *)
    die "unknown command: $1"
    ;;
esac
