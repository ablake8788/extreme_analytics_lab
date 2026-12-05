#!/usr/bin/env bash
# aws_deploy.sh - deploy a new build on the AWS server (or roll back). Run on the server:
#
#   sudo bash aws_deploy.sh /tmp/extreme_server.zip     deploy this package
#   sudo bash aws_deploy.sh --rollback                  put the newest backup back
#   sudo bash aws_deploy.sh --check                     only run the checks
#
# 4_deploy_to_aws.ps1 on the PC uploads the package and runs this for you.
# Steps: check package -> back up running app -> unpack -> packages -> restart -> checks
#        -> on a failed check, roll back automatically.
# Keeps on the server: config.local.ini, .venv, uploads, results, logs.
# Log: /opt/tal_backups/deploy_<time>.log

set -uo pipefail

APP_DIR=/opt/extreme_analytics_lab
BACKUPS=/opt/tal_backups
APP_USER=tal
SERVICE=extreme-analytics
PORT=5100
KEEP=5
STAMP=$(date +%Y%m%d-%H%M%S)
LOG="$BACKUPS/deploy_$STAMP.log"
KEEP_ITEMS=(config.local.ini .venv uploads results logs .config .cache)

[[ $EUID -eq 0 ]] || { echo "Run with sudo: sudo bash $0 $*"; exit 1; }
mkdir -p "$BACKUPS"
ls -1t "$BACKUPS"/deploy_*.log 2>/dev/null | tail -n +31 | xargs -r rm -f   # keep the last 30 logs
exec > >(tee -a "$LOG") 2>&1

step() { echo; echo "== $* =="; }
ok()   { echo "  OK   $*"; }
bad()  { echo "  FAIL $*"; }
build_of() { python3 -c "import json,sys; print(json.load(open(sys.argv[1])).get('build',0))" "$1" 2>/dev/null || echo 0; }

checks() {   # $1 = expected build (or empty)
  local pass=0 want="${1:-}" b code
  step "Checks"
  sleep 3                                   # a build that crashes at start shows up here
  for i in $(seq 1 30); do
    curl -fs "http://127.0.0.1:$PORT/healthz" >/dev/null && break; sleep 1
  done
  if systemctl is-active -q "$SERVICE"; then ok "service $SERVICE is running"; else bad "service $SERVICE is not running"; pass=1; fi
  if curl -fs "http://127.0.0.1:$PORT/healthz" >/dev/null; then ok "app answers on 127.0.0.1:$PORT"; else bad "app does not answer on 127.0.0.1:$PORT (see $APP_DIR/logs/server.log)"; pass=1; fi
  b=$(build_of "$APP_DIR/app/static/build_info.json")
  if [[ -n "$want" && "$b" != "$want" ]]; then bad "build on disk is $b, expected $want"; pass=1; else ok "build $b"; fi
  web() { curl -s -o /dev/null -w '%{http_code}' -H "Host: localhost" http://127.0.0.1/healthz || true; }
  code=$(web)
  if [[ ! "$code" =~ ^(200|301|308)$ ]]; then systemctl restart nginx 2>/dev/null; sleep 2; code=$(web); fi
  if [[ "$code" == "200" ]]; then ok "nginx forwards to the app (port 80)"
  elif [[ "$code" == "301" || "$code" == "308" ]]; then ok "nginx answers (redirects http to https)"
  else echo "  WARN nginx answered ${code:-nothing} on port 80 - the app is fine; check: sudo systemctl status nginx"; fi
  if [[ -f "$APP_DIR/config.local.ini" ]]; then
    sudo -u "$APP_USER" -H bash -c "cd '$APP_DIR' && .venv/bin/python - <<'PY'
import sys
try:
    from app.services.history_db import load_history_settings, connect
    s = load_history_settings()
    if not s.enabled:
        print('  --   history database switched off ([history] enabled = false)')
    else:
        c = connect(s); c.cursor().execute('SELECT 1').fetchone(); c.close()
        print('  OK   history database', s.server, '/', s.database)
except Exception as exc:
    print('  WARN history database:', str(exc)[:300])
    print('       check [history] in config.local.ini and the RDS security group (port 1433 from this server)')
PY"
  else
    echo "  WARN no $APP_DIR/config.local.ini - create it (see config.local.aws.example), then: sudo systemctl restart $SERVICE"
  fi
  return $pass
}

latest_backup() { ls -1t "$BACKUPS"/app_*.tar.gz 2>/dev/null | head -1; }

restore() {   # $1 = backup file
  step "Roll back to $(basename "$1")"
  systemctl stop "$SERVICE" || true
  find "$APP_DIR" -mindepth 1 -maxdepth 1 $(printf -- "-not -name %s " "${KEEP_ITEMS[@]}") -exec rm -rf {} +
  tar -xzf "$1" -C "$APP_DIR" --exclude=./config.local.ini     # keep the current settings
  chown -R "$APP_USER":"$APP_USER" "$APP_DIR"
  systemctl start "$SERVICE"
  checks "" && echo && echo "ROLLED BACK - $(basename "$1") is running." || echo "ROLLBACK FINISHED WITH PROBLEMS - see above."
}

case "${1:-}" in
  --check) checks ""; exit $? ;;
  --rollback)
    f=$(latest_backup); [[ -n "$f" ]] || { echo "No backup in $BACKUPS."; exit 1; }
    restore "$f"; exit 0 ;;
  ""|-h|--help) sed -n '2,12p' "$0"; exit 0 ;;
esac

ZIP="$1"
echo "== Extreme & Change Analytics Lab - AWS deploy  $(date) =="
[[ -f "$ZIP" ]] || { echo "Package $ZIP not found."; exit 1; }
[[ -d "$APP_DIR" ]] || { echo "$APP_DIR missing - run aws_setup_server.sh first."; exit 1; }

step "1. Package"
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
# The PC makes the zip with Windows paths (app\x.py): unpack with / and refuse anything odd.
python3 - "$ZIP" "$STAGE" <<'PY' || { echo "STOPPED: the package could not be unpacked."; exit 1; }
import sys, zipfile, pathlib
zip_path, dest = sys.argv[1], pathlib.Path(sys.argv[2]).resolve()
with zipfile.ZipFile(zip_path) as z:
    for info in z.infolist():
        name = info.filename.replace("\\", "/")
        if name.endswith("/"):
            continue
        if name.split("/")[-1] == "config.local.ini":
            sys.exit("config.local.ini is inside the package - not deployed")
        target = (dest / name).resolve()
        if dest not in target.parents:
            sys.exit("unsafe path in package: " + name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(z.read(info))
PY
NEW=$(build_of "$STAGE/app/static/build_info.json")
OLD=$(build_of "$APP_DIR/app/static/build_info.json")
for f in app/__init__.py passenger_wsgi.py requirements.txt config.ini; do
  [[ -f "$STAGE/$f" ]] || { echo "STOPPED: $f missing in the package."; exit 1; }
done
[[ "$NEW" != "0" ]] || { echo "STOPPED: no build_info.json in the package - run 1_full_rebuild.ps1 on the PC."; exit 1; }
ok "package build $NEW ($(find "$STAGE" -type f | wc -l) files), running build ${OLD/#0/none}"

step "2. Backup"
BACKUP=""
if [[ -f "$APP_DIR/app/__init__.py" ]]; then
  BACKUP="$BACKUPS/app_b${OLD}_$STAMP.tar.gz"
  tar -czf "$BACKUP" -C "$APP_DIR" $(printf -- "--exclude=./%s " .venv uploads results logs .config .cache) .
  ok "$(basename "$BACKUP") ($(du -h "$BACKUP" | cut -f1)) - code + config.local.ini"
  ls -1t "$BACKUPS"/app_*.tar.gz | tail -n +$((KEEP + 1)) | xargs -r rm -f
else
  ok "first deploy - nothing to back up"
fi

step "3. Install build $NEW"
systemctl stop "$SERVICE" 2>/dev/null || true
for i in $(seq 1 15); do curl -fs "http://127.0.0.1:$PORT/healthz" >/dev/null || break; sleep 1; done
if curl -fs "http://127.0.0.1:$PORT/healthz" >/dev/null; then
  echo "STOPPED: something else still answers on port $PORT after stopping $SERVICE - nothing changed yet."
  echo "         Find it with:  sudo ss -ltnp 'sport = :$PORT'"
  systemctl start "$SERVICE" 2>/dev/null || true
  exit 1
fi
rsync -a --delete $(printf -- "--exclude=/%s " "${KEEP_ITEMS[@]}") "$STAGE"/ "$APP_DIR"/
mkdir -p "$APP_DIR"/{uploads,results,logs}
chown -R "$APP_USER":"$APP_USER" "$APP_DIR"
[[ -f "$APP_DIR/config.local.ini" ]] && chmod 600 "$APP_DIR/config.local.ini"
ok "code copied (kept: ${KEEP_ITEMS[*]})"

step "4. Python packages"
if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
  sudo -u "$APP_USER" -H python3 -m venv "$APP_DIR/.venv"
fi
if sudo -u "$APP_USER" -H "$APP_DIR/.venv/bin/python" -m pip install -q --upgrade pip && \
   sudo -u "$APP_USER" -H "$APP_DIR/.venv/bin/python" -m pip install -q -r "$APP_DIR/requirements.txt" waitress; then
  ok "packages up to date"
else
  bad "pip install failed"
  [[ -n "$BACKUP" ]] && restore "$BACKUP"
  exit 1
fi

step "5. Start"
systemctl start "$SERVICE"
if checks "$NEW"; then
  echo; echo "DEPLOYED build $NEW - all checks passed.   Log: $LOG"
  exit 0
fi
echo; echo "Build $NEW did not pass the checks."
if [[ -n "$BACKUP" ]]; then
  restore "$BACKUP"
else
  echo "First deploy - nothing to roll back to. Fix the problem above and deploy again."
fi
exit 1
