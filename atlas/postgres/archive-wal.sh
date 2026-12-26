#!/bin/bash
# Postgres runs this for every finished WAL file (archive_command, lesson 7.6) and keeps
# the file until the script succeeds. Arguments: the file's path, and its name.
set -euo pipefail

wal_file="$1"
archived="/backups/wal/$2.gz"

if [ -f "$archived" ]; then
    # After a crash Postgres may offer a file again. The same contents are fine; different
    # contents mean two servers share this archive, and overwriting would ruin one of them.
    gzip --decompress --stdout "$archived" | cmp --quiet - "$wal_file"
    exit
fi

# Under another name until it is complete and on disk: a restore must never find half a file.
gzip --stdout "$wal_file" > "$archived.unfinished"
sync "$archived.unfinished"
mv "$archived.unfinished" "$archived"
