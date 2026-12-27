#!/bin/bash
# Breaks a running Atlas without telling you how (lesson 7.15). Don't read on if you still
# want to play: the answers are below.
#
#   docker compose --profile app --profile monitoring up -d --wait
#   drill/gameday.sh start      # break something, at random; or: start 3
#   drill/gameday.sh reveal     # say what it was
#   drill/gameday.sh repair     # undo it
#
# It only stops, freezes or blocks things. It deletes nothing.
set -euo pipefail
cd "$(dirname "$0")/.."

CURRENT=drill/.current
FAULTS=6

break_it() {
    case "$1" in
        1) docker compose kill worker ;;
        2) docker compose kill pgbouncer ;;
        3) docker compose pause db-replica ;;
        # Like a psql window that somebody forgot, for up to an hour.
        4) docker compose exec -d db psql -U atlas -c "BEGIN; LOCK TABLE users; SELECT pg_sleep(3600)" ;;
        5) docker compose pause redis ;;
        6) docker compose pause ollama ;;
        *) echo "there are faults 1 to $FAULTS" >&2; return 1 ;;
    esac
}

describe() {
    case "$1" in
        1) echo "the worker was killed" ;;
        2) echo "PgBouncer, between the API and the database, was killed" ;;
        3) echo "the replica was frozen: it accepts connections and never answers" ;;
        4) echo "a forgotten transaction holds a lock on the table users" ;;
        5) echo "Redis was frozen: it accepts connections and never answers" ;;
        6) echo "the model server was frozen: it accepts connections and never answers" ;;
    esac
}

repair() {
    case "$1" in
        1) docker compose start worker ;;
        2) docker compose start pgbouncer ;;
        3) docker compose unpause db-replica ;;
        4) docker compose exec -T db psql -U atlas -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE query LIKE 'BEGIN; LOCK TABLE users%'" ;;
        5) docker compose unpause redis ;;
        6) docker compose unpause ollama ;;
    esac
}

case "${1:-}" in
    start)
        if [ -f "$CURRENT" ]; then
            echo "something is broken already: find it, or run reveal and repair" >&2
            exit 1
        fi
        if ! curl --silent --fail --max-time 5 --output /dev/null http://localhost:8000/ready; then
            echo "Atlas isn't well even before the drill: start it first (see the top of this file)" >&2
            exit 1
        fi
        fault=${2:-$((RANDOM % FAULTS + 1))}
        break_it "$fault" > /dev/null 2>&1 || { echo "couldn't break anything with '$fault'" >&2; exit 1; }
        echo "$fault" > "$CURRENT"
        echo "$(date +%T) something is broken. Good luck."
        ;;
    reveal | repair)
        [ -f "$CURRENT" ] || { echo "nothing is broken by this script" >&2; exit 1; }
        fault=$(cat "$CURRENT")
        echo "fault $fault: $(describe "$fault")"
        if [ "$1" = repair ]; then
            # It may be repaired already, by you.
            repair "$fault" > /dev/null 2>&1 || true
            rm "$CURRENT"
            echo "$(date +%T) repaired"
        fi
        ;;
    *)
        echo "usage: drill/gameday.sh start [1-$FAULTS] | reveal | repair" >&2
        exit 1
        ;;
esac
