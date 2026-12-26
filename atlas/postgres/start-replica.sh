#!/bin/bash
# Starts a streaming replica of the db service (lesson 7.5). The first start copies the
# whole primary; later starts find the copy and carry on from where it stopped.
set -euo pipefail

if [ ! -d "$PGDATA" ]; then
    echo "no copy yet: copying the primary"
    primary=(--host="$PRIMARY_HOST" --username="$PRIMARY_USER")
    export PGPASSWORD="$PRIMARY_PASSWORD"

    # A slot makes the primary keep the WAL this replica hasn't received yet. It outlives
    # the replica's volume, so it may already exist when the copy is made again.
    psql "${primary[@]}" --quiet --output=/dev/null -c "SELECT pg_create_physical_replication_slot('atlas_replica')
        WHERE NOT EXISTS (SELECT 1 FROM pg_replication_slots WHERE slot_name = 'atlas_replica')"

    # Copied under another name and renamed when complete, so an interrupted copy is never
    # mistaken for a database.
    unfinished="$PGDATA.unfinished"
    rm -rf "$unfinished"
    # --write-recovery-conf records how to reach the primary, and marks the copy a standby.
    pg_basebackup "${primary[@]}" --pgdata="$unfinished" --slot=atlas_replica \
        --write-recovery-conf --checkpoint=fast
    chown -R postgres:postgres "$unfinished"
    mv "$unfinished" "$PGDATA"
fi

# The image's own start script, which switches to the postgres user.
exec docker-entrypoint.sh "$@"
