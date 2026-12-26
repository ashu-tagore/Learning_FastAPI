#!/bin/bash
# Takes one base backup and checks it (lesson 7.6):
#   docker compose run --rm backup
# It never deletes anything: it lists the backups that are old enough for a person to remove.
set -euo pipefail

BACKUPS_KEPT=7
export PGPASSWORD="$PRIMARY_PASSWORD"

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
