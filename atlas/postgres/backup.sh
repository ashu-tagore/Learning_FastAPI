#!/bin/bash
# Takes one base backup and checks it (lesson 7.6):
#   docker compose run --rm backup
# It never deletes anything: it lists the backups that are old enough for a person to remove.
set -euo pipefail

BACKUPS_KEPT=7
export PGPASSWORD="$PRIMARY_PASSWORD"

# The archive needs this disk too, and Postgres stops when it can't archive for long. A
# failed backup is a pity; one that takes the last space takes the whole site with it
# (lesson 7.13). So: room for this backup, and as much again for the archive.
newest=$(find /backups/base -maxdepth 1 -name "2*" | sort | tail --lines=1)
if [ -n "$newest" ]; then
    needed=$((2 * $(du --summarize --block-size=1M "$newest" | cut --fields=1)))
    free=$(df --output=avail --block-size=1M /backups | tail --lines=1 | tr --delete ' ')
    if [ "$free" -lt "$needed" ]; then
        echo "not enough space: $free MB free, $needed MB needed. No backup was taken." >&2
        exit 1
    fi
fi

# A name of its own for each attempt, so one that was interrupted can't be mistaken for a
# backup, or get in the way of the next.
unfinished=$(mktemp --directory /backups/base/unfinished-XXXXXX)
pg_basebackup --host="$PRIMARY_HOST" --username="$PRIMARY_USER" --pgdata="$unfinished" --checkpoint=fast
# Compares every file with the checksums the server sent along with the backup.
pg_verifybackup --quiet "$unfinished"

# Named by when it finished: a backup can restore any moment after that, and none before.
backup=$(date --utc +%Y%m%dT%H%M%SZ)
mv "$unfinished" "/backups/base/$backup"
echo "backup $backup: $(du --summarize --human-readable "/backups/base/$backup" | cut --fields=1)"

# The names sort by time, so all but the last few are the oldest.
old_backups=$(cd /backups/base && ls -d 2* | head --lines=-"$BACKUPS_KEPT")
if [ -n "$old_backups" ]; then
    echo "older than the newest $BACKUPS_KEPT, and no longer needed:" $old_backups
fi
