#!/bin/bash
# Starts a separate server from the backups (lesson 7.6), as the database was at RESTORE_TO,
# or as late as the archived WAL reaches if that is empty. The main database isn't touched.
set -euo pipefail

if [ ! -f "$PGDATA/PG_VERSION" ]; then
    latest_allowed="99999999"
    if [ -n "$RESTORE_TO" ]; then
        latest_allowed=$(date --utc --date="$RESTORE_TO" +%Y%m%dT%H%M%SZ)
    fi
    # The newest backup that finished before that moment.
    backup=$(cd /backups/base && ls | grep '^2' | awk -v latest="$latest_allowed" '$0 <= latest' | tail --lines=1)
    if [ -z "$backup" ]; then
        echo "no backup finished before ${RESTORE_TO:-now}" >&2
        exit 1
    fi
    echo "restoring backup $backup, then WAL up to ${RESTORE_TO:-the end of the archive}"
    cp --recursive "/backups/base/$backup/." "$PGDATA"
    {
        echo "restore_command = 'gzip --decompress --stdout /backups/wal/%f.gz > %p'"
        echo "recovery_target_time = '$RESTORE_TO'"
        # At the target, stop replaying and become an ordinary server that accepts writes.
        echo "recovery_target_action = 'promote'"
    } >> "$PGDATA/postgresql.auto.conf"
    # This empty file tells Postgres to recover from the archive before it opens.
    touch "$PGDATA/recovery.signal"
fi

exec docker-entrypoint.sh "$@"
