#!/bin/bash
# Update LP Buddy on the VPS. Refuses to run anywhere else.
# Moves the search log out of data/ once, then pulls and rebuilds.
set -euo pipefail

# Defaults match the live VPS. Override with LP_BUDDY_ROOT and LP_BUDDY_ACTIVITY_DIR.
root="${LP_BUDDY_ROOT:-/opt/apps/lp-buddy}"
activity_dir="${LP_BUDDY_ACTIVITY_DIR:-/opt/apps/lp-buddy-activity}"
cd "$root"
if [ "$(git rev-parse --show-toplevel)" != "$root" ] || [ ! -f docker-compose.prod.yml ]; then
  echo "This deploy only runs in $root"
  exit 1
fi

compose=(docker compose -f docker-compose.yml -f docker-compose.prod.yml)

snapshot() {
  python3 - "$1" << 'PY'
import os, sqlite3, sys
path = sys.argv[1]
if not os.path.isfile(path):
    print("missing")
    raise SystemExit(0)
st = os.stat(path)
print(f"inode={st.st_ino} size={st.st_size}")
conn = sqlite3.connect(path)
for table in ("searches", "link_clicks"):
    count, latest = conn.execute(f"SELECT COUNT(*), MAX(id) FROM {table}").fetchone()
    print(f"{table} count={count} max_id={latest}")
conn.close()
PY
}

echo "BEFORE"
git rev-parse --short HEAD
git status -sb
if [ -f data/activity.sqlite ]; then
  echo "log data/activity.sqlite"
  snapshot data/activity.sqlite
fi
if [ -f "$activity_dir/activity.sqlite" ]; then
  echo "log $activity_dir/activity.sqlite"
  snapshot "$activity_dir/activity.sqlite"
fi

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "Tracked files have local changes. Deploy stopped."
  exit 1
fi

git pull --ff-only
echo "PULLED $(git rev-parse --short HEAD)"

mkdir -p "$activity_dir"
if [ -f data/activity.sqlite ] && [ -f "$activity_dir/activity.sqlite" ]; then
  echo "A log is in data/ and in $activity_dir. Deploy stopped so neither copy is replaced."
  exit 1
fi

if [ -f data/activity.sqlite ]; then
  echo "Moving the search log out of data/"
  "${compose[@]}" stop app
  python3 - << 'PY'
import sqlite3
conn = sqlite3.connect("data/activity.sqlite")
conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
conn.close()
PY
  mv data/activity.sqlite "$activity_dir/activity.sqlite"
  for suffix in -wal -shm; do
    if [ -f "data/activity.sqlite$suffix" ]; then
      mv "data/activity.sqlite$suffix" "$activity_dir/activity.sqlite$suffix"
    fi
  done
fi

if [ ! -f "$activity_dir/activity.sqlite" ]; then
  echo "No search log to keep. Deploy stopped."
  exit 1
fi

"${compose[@]}" up -d --build
echo "AFTER"
snapshot "$activity_dir/activity.sqlite"
"${compose[@]}" ps
