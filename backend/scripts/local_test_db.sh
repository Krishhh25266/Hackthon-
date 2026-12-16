#!/usr/bin/env bash
# Start a disposable local Postgres for the `db`-marked integration tests.
# Usage:  scripts/local_test_db.sh start|stop
# Then:   export TEST_DATABASE_ADMIN_URL=postgresql://postgres@localhost:54329/postgres
set -euo pipefail
PGBIN="${PGBIN:-$(ls -d /usr/lib/postgresql/*/bin 2>/dev/null | sort -V | tail -1)}"
PGDATA="${PGDATA:-/var/tmp/be-pg/data}"
PORT="${PGPORT:-54329}"
run() { if [ "$(id -u)" = 0 ]; then su postgres -c "$*"; else bash -c "$*"; fi; }

case "${1:-start}" in
  start)
    if [ ! -d "$PGDATA" ]; then
      mkdir -p "$(dirname "$PGDATA")"
      [ "$(id -u)" = 0 ] && chown postgres "$(dirname "$PGDATA")"
      run "$PGBIN/initdb -D $PGDATA -U postgres --auth=trust" >/dev/null
    fi
    run "$PGBIN/pg_ctl -D $PGDATA -o '-p $PORT -k /tmp -c listen_addresses=localhost' -l $PGDATA/../log -w start"
    echo "export TEST_DATABASE_ADMIN_URL=postgresql://postgres@localhost:$PORT/postgres"
    ;;
  stop) run "$PGBIN/pg_ctl -D $PGDATA -w stop" ;;
  *) echo "usage: $0 start|stop" >&2; exit 2 ;;
esac
