#!/usr/bin/env bash
# aws_setup_server.sh - ONE-TIME setup of a new AWS EC2 server (Ubuntu 24.04 LTS) for
# Extreme & Change Analytics Lab. Safe to run again (it only adds what is missing).
#
# Run on the server (4_deploy_to_aws.ps1 -Setup does this for you from the PC):
#   sudo bash aws_setup_server.sh                                   # app + nginx on http
#   sudo bash aws_setup_server.sh --domain app.titaniumanalyses.com --email you@company.com
#                                                                    # ...plus a free HTTPS certificate
# What it installs:
#   1. Python 3 + venv, nginx, rsync, unzip, firewall (ufw)
#   2. Microsoft ODBC Driver 18 for SQL Server + sqlcmd (to reach Amazon RDS for SQL Server)
#   3. user "tal" (runs the app, no login), folders /opt/extreme_analytics_lab and /opt/tal_backups
#   4. systemd service "extreme-analytics" (waitress on 127.0.0.1:5100, starts on boot, restarts on crash)
#   5. nginx site forwarding port 80/443 to the app (uploads up to 50 MB, long reports allowed)
#   6. optional: HTTPS certificate from Let's Encrypt (certbot), renewed automatically
# The app itself is installed by aws_deploy.sh (next step). No passwords are asked or stored here.

set -euo pipefail

APP_DIR=/opt/extreme_analytics_lab
BACKUPS=/opt/tal_backups
APP_USER=tal
SERVICE=extreme-analytics
PORT=5100
DOMAIN=""
EMAIL=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --domain) DOMAIN="${2:-}"; shift 2 ;;
    --email)  EMAIL="${2:-}"; shift 2 ;;
    *) echo "Unknown option $1"; exit 2 ;;
  esac
done

step() { echo; echo "== $* =="; }
ok()   { echo "  OK   $*"; }
[[ $EUID -eq 0 ]] || { echo "Run with sudo: sudo bash $0 $*"; exit 1; }
. /etc/os-release
echo "== Extreme & Change Analytics Lab - AWS server setup ($PRETTY_NAME) =="
[[ "$ID" == "ubuntu" ]] || echo "  Note: written for Ubuntu 24.04 - this is $PRETTY_NAME"

step "1. System packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q python3 python3-venv python3-dev build-essential nginx rsync unzip curl gnupg ufw ca-certificates
ok "python $(python3 --version | cut -d' ' -f2), nginx, rsync"

step "2. Microsoft ODBC Driver 18 for SQL Server"
if ! odbcinst -q -d 2>/dev/null | grep -q "ODBC Driver 18 for SQL Server"; then
  curl -fsSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor --yes -o /usr/share/keyrings/microsoft-prod.gpg
  curl -fsSL "https://packages.microsoft.com/config/ubuntu/${VERSION_ID}/prod.list" -o /etc/apt/sources.list.d/mssql-release.list
  apt-get update -q
  ACCEPT_EULA=Y apt-get install -y -q msodbcsql18 mssql-tools18 unixodbc-dev
fi
grep -q mssql-tools18 /etc/profile.d/mssql.sh 2>/dev/null || echo 'export PATH="$PATH:/opt/mssql-tools18/bin"' > /etc/profile.d/mssql.sh
ok "$(odbcinst -q -d | grep -m1 'SQL Server') installed (sqlcmd: /opt/mssql-tools18/bin/sqlcmd)"

step "3. App user and folders"
id "$APP_USER" &>/dev/null || useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
mkdir -p "$APP_DIR"/{uploads,results,logs} "$BACKUPS"
chown -R "$APP_USER":"$APP_USER" "$APP_DIR"
chmod 750 "$APP_DIR"
chmod 700 "$BACKUPS"
ok "$APP_DIR (owner $APP_USER), backups in $BACKUPS"

step "4. Service $SERVICE"
cat > /etc/systemd/system/$SERVICE.service <<EOF
[Unit]
Description=Extreme & Change Analytics Lab (waitress on 127.0.0.1:$PORT)
After=network-online.target
Wants=network-online.target

[Service]
User=$APP_USER
Group=$APP_USER
WorkingDirectory=$APP_DIR
Environment=APP_MODE=server
Environment=PYTHONUNBUFFERED=1
Environment=MPLBACKEND=Agg
ExecStart=$APP_DIR/.venv/bin/python -m waitress --listen=127.0.0.1:$PORT --threads=8 passenger_wsgi:application
Restart=always
RestartSec=5
StandardOutput=append:$APP_DIR/logs/server.log
StandardError=append:$APP_DIR/logs/server.log
# hardening: the app can write only to its own folder
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=true
ReadWritePaths=$APP_DIR

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null
ok "service installed and enabled (starts after the first deploy)"

step "5. nginx"
SITE=/etc/nginx/sites-available/$SERVICE
NAME="${DOMAIN:-_}"
if [[ -f $SITE ]] && grep -q "managed by Certbot" $SITE; then
  ok "nginx site already has HTTPS (certbot) - left as it is"
else
  cat > $SITE <<EOF
  server {
      listen 80;
      listen [::]:80;
      server_name $NAME;

      client_max_body_size 50m;          # uploads (config.ini [data] max_upload_mb = 25)
      proxy_read_timeout 900s;           # long analyses and AI reports
      proxy_send_timeout 900s;
      send_timeout 900s;

      location / {
          proxy_pass http://127.0.0.1:$PORT;
          proxy_set_header Host \$host;
          proxy_set_header X-Real-IP \$remote_addr;
          proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
          proxy_set_header X-Forwarded-Proto \$scheme;
          proxy_buffering off;
      }
  }
EOF
  ln -sf /etc/nginx/sites-available/$SERVICE /etc/nginx/sites-enabled/$SERVICE
  rm -f /etc/nginx/sites-enabled/default
fi
nginx -t -q
systemctl enable --now nginx >/dev/null
systemctl reload nginx
ok "nginx forwards port 80 to 127.0.0.1:$PORT (server_name $NAME)"

step "6. Firewall"
ufw allow OpenSSH >/dev/null
ufw allow 'Nginx Full' >/dev/null
ufw --force enable >/dev/null
ok "open: SSH (22), HTTP (80), HTTPS (443). Port $PORT stays private."

if [[ -n "$DOMAIN" ]]; then
  step "7. HTTPS certificate for $DOMAIN"
  apt-get install -y -q certbot python3-certbot-nginx
  if [[ -z "$EMAIL" ]]; then
    echo "  Skipped: add --email you@company.com (Let's Encrypt sends expiry notices there)."
  elif ! getent hosts "$DOMAIN" >/dev/null; then
    echo "  Skipped: $DOMAIN does not resolve yet. Point its DNS A record to this server, then run:"
    echo "    sudo certbot --nginx -d $DOMAIN -m $EMAIL --agree-tos --redirect -n"
  else
    certbot --nginx -d "$DOMAIN" -m "$EMAIL" --agree-tos --redirect -n || \
      echo "  certbot failed - check that $DOMAIN points to this server and ports 80/443 are open in the AWS security group."
  fi
fi

echo
echo "SETUP DONE."
echo "Next:"
echo "  1. put the server settings in $APP_DIR/config.local.ini (see config.local.aws.example):"
echo "       sudo nano $APP_DIR/config.local.ini"
echo "  2. deploy the app from the PC:  .\\4_deploy_to_aws.ps1 -Server <server address> -Key <key.pem>"
