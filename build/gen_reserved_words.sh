#!/usr/bin/env bash
# gen_reserved_words.sh -- regenerate orchestrator/reserved_words.py
#
# Maintainer tool (MIGTK-53). Not shipped to customers, not run at assess
# time. Run it when a new MariaDB release needs covering, then review and
# commit the diff.
#
# It asks live servers instead of reading documentation, because the reserved
# set moves between releases in both directions. Each MariaDB target: list
# every keyword, try each as a column name in a scratch schema (rwprobe), keep
# the ones rejected with error 1064. Each MySQL source supplies its own
# reserved set from information_schema.KEYWORDS (8.0.13+). A word is listed
# when a target reserves it and a source does not.
#
# Usage:
#   MYSQL_PORTS="3328 3329" MARIADB_PORTS="3311 3312 3313" build/gen_reserved_words.sh
#
# Environment: GEN_HOST (127.0.0.1), GEN_USER (root), MARIADB_BIN (mariadb),
# MYSQL_PWD (if needed), OUT (orchestrator/reserved_words.py).
# Sandboxes only: rwprobe is created and dropped on every MariaDB target.
set -euo pipefail
export LC_ALL=C

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${OUT:-$ROOT/orchestrator/reserved_words.py}"
CLIENT="${MARIADB_BIN:-mariadb}"
GEN_HOST="${GEN_HOST:-127.0.0.1}"
GEN_USER="${GEN_USER:-root}"
MYSQL_PORTS="${MYSQL_PORTS:-}"
MARIADB_PORTS="${MARIADB_PORTS:-}"

die() { echo "ERROR: $*" >&2; exit 1; }
[[ -n "$MYSQL_PORTS" && -n "$MARIADB_PORTS" ]] || die "set MYSQL_PORTS and MARIADB_PORTS"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
q() { local port="$1"; shift; "$CLIENT" -h"$GEN_HOST" -P"$port" -u"$GEN_USER" "$@"; }
: > "$WORK/versions.txt"

for s in $MYSQL_PORTS; do
  ver="$(q "$s" -N -e "SELECT VERSION()" 2>/dev/null)" || die "cannot connect to MySQL on port $s"
  q "$s" -N -e "SELECT UPPER(WORD) FROM information_schema.KEYWORDS WHERE RESERVED" \
    2>/dev/null | sort -u > "$WORK/mysql_$s.txt" || true
  n="$(wc -l < "$WORK/mysql_$s.txt")"
  (( n > 100 )) || die "MySQL $ver on port $s returned $n reserved words; needs 8.0.13+"
  printf 'mysql\t-\t%s\n' "$ver" >> "$WORK/versions.txt"
  echo "MySQL   $ver (port $s): $n reserved words"
done

for p in $MARIADB_PORTS; do
  ver="$(q "$p" -N -e "SELECT VERSION()" 2>/dev/null)" || die "cannot connect to MariaDB on port $p"
  ver="$(printf '%s' "${ver#5.5.5-}" | sed -E 's/^([0-9]+\.[0-9]+\.[0-9]+).*/\1/')"
  series="$(printf '%s' "$ver" | sed -E 's/^([0-9]+\.[0-9]+).*/\1/')"

  q "$p" -N -e "SELECT UPPER(WORD) FROM information_schema.KEYWORDS" 2>/dev/null \
    | grep -E '^[A-Z_][A-Z0-9_]*$' | sort -u > "$WORK/kw_$p.txt" || true
  nkw="$(wc -l < "$WORK/kw_$p.txt")"
  (( nkw > 100 )) || die "MariaDB $ver on port $p returned $nkw keywords; needs 10.6.3+"

  q "$p" -e "DROP DATABASE IF EXISTS rwprobe; CREATE DATABASE rwprobe" 2>/dev/null \
    || die "cannot create scratch schema rwprobe on port $p"
  # One statement per line: the error's line number maps back to the keyword.
  awk '{printf "CREATE TABLE rwprobe.t%d (%s INT);\n", NR, $0}' "$WORK/kw_$p.txt" > "$WORK/probe_$p.sql"
  q "$p" --force < "$WORK/probe_$p.sql" 2>&1 >/dev/null \
    | grep -oE 'ERROR 1064 \(42000\) at line [0-9]+' | grep -oE '[0-9]+$' \
    | while read -r n; do sed -n "${n}p" "$WORK/kw_$p.txt"; done \
    | sort -u > "$WORK/res_$p.txt" || true
  q "$p" -e "DROP DATABASE IF EXISTS rwprobe" 2>/dev/null || true

  nres="$(wc -l < "$WORK/res_$p.txt")"
  (( nres > 100 )) || die "MariaDB $ver on port $p: only $nres reserved words found; probe failed"
  printf 'mariadb\t%s\t%s\n' "$series" "$ver" >> "$WORK/versions.txt"
  echo "MariaDB $ver (port $p): $nkw keywords, $nres reserved as column names"

  : >> "$WORK/mdbonly_${series}.txt"
  for s in $MYSQL_PORTS; do
    comm -23 "$WORK/res_$p.txt" "$WORK/mysql_$s.txt" >> "$WORK/mdbonly_${series}.txt"
  done
  sort -u -o "$WORK/mdbonly_${series}.txt" "$WORK/mdbonly_${series}.txt"
done

python3 "$ROOT/build/gen_reserved_words.py" "$WORK" "$OUT"
python3 "$ROOT/build/sync_reserved_sql.py"
