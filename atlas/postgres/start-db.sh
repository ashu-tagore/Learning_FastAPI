#!/bin/bash
# Starts the main database, after making sure there is somewhere to keep its backups
# (lesson 7.6): a new volume belongs to root, and Postgres archives as the postgres user.
set -euo pipefail

install --directory --owner=postgres --group=postgres /backups/base /backups/wal
exec docker-entrypoint.sh "$@"
