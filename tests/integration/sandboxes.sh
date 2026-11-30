#!/usr/bin/env bash
# Deploy, start, stop, or redeploy MySQL and MariaDB instances.
#
#   ./sandboxes.sh            deploy if missing, start if stopped
#   ./sandboxes.sh stop       stop all instances
#   ./sandboxes.sh status     show version per port
#   ./sandboxes.sh delete     stop and remove all instances
#   ./sandboxes.sh redeploy   delete and freshly deploy all instances
#
# Most instances are mariadb-shell sandboxes. Vendor "container" runs a
# podman/docker image instead, for versions with no sandbox package or no
# aarch64 bintar (11.4).
#
# Override defaults via env vars if needed (e.g. ARCH=x86 SERVERS=/opt/bins ./sandboxes.sh):

set -u

ARCH="${ARCH:-arm}"                                        # arm | x86
PASSWORD="${PASSWORD:-abc}"
SERVERS="${SERVERS:-$HOME/servers}"
SANDBOX_DIR="${SANDBOX_DIR:-$HOME/.mariadb-shell/sandboxes}"
CONTAINER="${CONTAINER:-podman}"                           # podman | docker
export MARIADB_SANDBOX_NO_SYNC=1

# port:vendor:series_or_version:server_id
# 5.7 has no aarch64 build; 3327 only deploys on an x86 host (ARCH=x86 SERVERS=...).
# 11.4 has no aarch64 bintar, so it runs as a container (image mariadb:<ver>).
INSTANCES=(
  "3327:mysql:5.7:57"
  "3328:mysql:8.0:80"
  "3329:mysql:8.4:84"
  "3310:container:11.4:114"
  "3311:mariadb:11.8.9:118"
  "3312:mariadb:12.3.3:123"
  "3313:mariadb:13.1.1:131"
)

pkg_path() {
  local vendor="$1" ver="$2"
  if [ "$vendor" = "mariadb" ]; then
    echo "$SERVERS/mariadb-${ver}-linux-glibc2.34-${ARCH}-64bit-sandbox"
  else
    local mysql_arch="aarch64"
    [ "$ARCH" = "x86" ] && mysql_arch="x86_64"
    # Matches any patch release in the series (e.g. mysql-8.4.4-linux-glibc2.28-aarch64)
    local match
    match=$(compgen -G "$SERVERS/mysql-${ver}.*-linux-*-${mysql_arch}" | sort -V | tail -n 1)
    echo "${match:-$SERVERS/mysql-${ver}-linux-glibc2.28-${mysql_arch}}"
  fi
}

is_running() {
  local pidfile="$SANDBOX_DIR/$1/$1.pid"
  [ -f "$pidfile" ] || return 1
  kill -0 "$(cat "$pidfile")" 2>/dev/null
}

# ---------- container helpers ----------

cname()  { echo "mdb-$1"; }
cimage() { echo "mariadb:$1"; }

# running | exited | created | "" (absent)
container_state() {
  $CONTAINER inspect -f '{{.State.Status}}' "$(cname "$1")" 2>/dev/null
}

container_run() {
  local port="$1" ver="$2" server_id="$3"
  $CONTAINER run -d --name "$(cname "$port")" \
    -p "127.0.0.1:$port:3306" \
    -e MARIADB_ROOT_PASSWORD="$PASSWORD" \
    "$(cimage "$ver")" \
    --server-id="$server_id" \
    --log-bin=mariadb-bin \
    --binlog-format=ROW \
    --binlog-row-image=FULL \
    --innodb-flush-log-at-trx-commit=0 \
    --sync-binlog=0 >/dev/null
}

up_container() {
  local port="$1" ver="$2" server_id="$3"
  case "$(container_state "$port")" in
    running)
      echo "UP     $port (container $ver) — already running" ;;
    exited)
      echo "START  $port (container $ver)"
      $CONTAINER start "$(cname "$port")" >/dev/null ;;
    created)
      # Never ran — usually a failed port bind. Clear it and run fresh.
      echo "RESET  $port (container $ver) — removing stale container"
      $CONTAINER rm -f "$(cname "$port")" >/dev/null 2>&1
      echo "DEPLOY $port (container $ver)"
      container_run "$port" "$ver" "$server_id" ;;
    *)
      echo "DEPLOY $port (container $ver)"
      container_run "$port" "$ver" "$server_id" ;;
  esac
}

# ---------- sandbox deploy ----------

deploy_instance() {
  local port="$1" vendor="$2" ver="$3" server_id="$4" path="$5"
  local opts_py=""

  if [ "$vendor" = "mysql" ]; then
    local keyring_dir="$SANDBOX_DIR/keyrings/$port"
    mkdir -p "$keyring_dir"

    if [ "$ver" = "5.7" ] || [ "$ver" = "8.0" ]; then
      opts_py="'early-plugin-load=keyring_file.so', 'keyring_file_data=$keyring_dir/keyring',"
    else
      # MySQL 8.4 uses component_keyring_file manifests instead of keyring_file.so
      printf '{"components": "file://component_keyring_file"}\n' > "$path/bin/mysqld.my"
      printf '{"path": "%s/component_keyring_file", "read_only": false}\n' "$keyring_dir" \
        > "$path/lib/plugin/component_keyring_file.cnf"
      opts_py="'mysql-native-password=ON',"
    fi

    opts_py="$opts_py 'log-bin=mysql-bin', 'binlog-format=ROW', 'gtid-mode=ON', 'enforce-gtid-consistency=ON', 'innodb-flush-log-at-trx-commit=0', 'sync-binlog=0'"
  else
    opts_py="'log-bin=mariadb-bin', 'binlog-format=ROW', 'innodb-flush-log-at-trx-commit=0', 'sync-binlog=0'"
  fi

  mariadb-shell --py -e "
sandbox.deploy($port, {
    'password': '$PASSWORD',
    'sandboxDir': '$SANDBOX_DIR',
    'mariadbdPath': '$path',
    'serverId': $server_id,
    'ssl': False,
    'mariadbdOptions': [$opts_py],
})
"
}

# ---------- actions ----------

do_up() {
  for i in "${INSTANCES[@]}"; do
    IFS=: read -r port vendor ver server_id <<< "$i"

    if [ "$vendor" = "container" ]; then
      up_container "$port" "$ver" "$server_id"
      continue
    fi

    path=$(pkg_path "$vendor" "$ver")

    if [ ! -d "$path" ]; then
      echo "SKIP   $port ($vendor $ver) — server package not found at $path"
      continue
    fi

    if [ -d "$SANDBOX_DIR/$port" ]; then
      if is_running "$port"; then
        echo "UP     $port ($vendor $ver) — already running"
      else
        echo "START  $port ($vendor $ver)"
        mariadb-shell -- sandbox start "$port" --sandbox-dir="$SANDBOX_DIR"
      fi
    else
      echo "DEPLOY $port ($vendor $ver)"
      deploy_instance "$port" "$vendor" "$ver" "$server_id" "$path"
    fi
  done
}

do_stop() {
  for i in "${INSTANCES[@]}"; do
    IFS=: read -r port vendor ver _ <<< "$i"

    if [ "$vendor" = "container" ]; then
      if [ "$(container_state "$port")" = running ]; then
        echo "STOP   $port ($vendor $ver)"
        $CONTAINER stop "$(cname "$port")" >/dev/null
      else
        echo "DOWN   $port ($vendor $ver) — not running"
      fi
      continue
    fi

    if is_running "$port"; then
      echo "STOP   $port ($vendor $ver)"
      mariadb-shell -- sandbox stop "$port" --sandbox-dir="$SANDBOX_DIR"
    else
      echo "DOWN   $port ($vendor $ver) — not running"
    fi
  done
}

do_delete() {
  do_stop
  for i in "${INSTANCES[@]}"; do
    IFS=: read -r port vendor ver _ <<< "$i"

    if [ "$vendor" = "container" ]; then
      if [ -n "$(container_state "$port")" ]; then
        echo "DELETE $port ($vendor $ver)"
        $CONTAINER rm -f "$(cname "$port")" >/dev/null 2>&1
      fi
      continue
    fi

    if [ -d "$SANDBOX_DIR/$port" ]; then
      echo "DELETE $port ($vendor $ver)"
      mariadb-shell -- sandbox delete "$port" --sandbox-dir="$SANDBOX_DIR"
    fi
  done
  rm -rf "$SANDBOX_DIR/keyrings"
}

do_status() {
  for i in "${INSTANCES[@]}"; do
    IFS=: read -r port vendor ver _ <<< "$i"
    local ver_out
    printf '%s\t%-9s\t' "$port" "$vendor"
    ver_out=$(mariadb-shell "root:$PASSWORD@127.0.0.1:$port" --sql \
      -e "SELECT VERSION()" 2>/dev/null | tail -n 1)
    printf '%s\n' "${ver_out:-not reachable}"
  done
}

case "${1:-up}" in
  up)       do_up ;;
  stop)     do_stop ;;
  delete)   do_delete ;;
  redeploy) do_delete && do_up ;;
  status)   do_status ;;
  *)        echo "usage: $0 [up|stop|status|delete|redeploy]"; exit 1 ;;
esac
