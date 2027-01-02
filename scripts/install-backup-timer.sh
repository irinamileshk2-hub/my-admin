#!/usr/bin/env bash
set -euo pipefail
cat > /etc/systemd/system/my-admin-backup.service <<'UNIT'
[Unit]
Description=My Admin database backup and restore verification
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
ExecStart=/bin/bash /opt/my-admin/scripts/backup.sh --verify-restore
TimeoutStartSec=900
UNIT
cat > /etc/systemd/system/my-admin-backup.timer <<'UNIT'
[Unit]
Description=Daily My Admin backup

[Timer]
OnCalendar=*-*-* 02:30:00 UTC
Persistent=true
RandomizedDelaySec=300

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now my-admin-backup.timer
echo MY_ADMIN_BACKUP_TIMER_ENABLED
cat > /etc/systemd/system/my-admin-watch.service <<'UNIT'
[Unit]
Description=My Admin container and backup checks
After=docker.service
[Service]
Type=oneshot
ExecStart=/bin/bash /opt/my-admin/scripts/watch-health.sh
TimeoutStartSec=100
UNIT
cat > /etc/systemd/system/my-admin-watch.timer <<'UNIT'
[Unit]
Description=My Admin health checks
[Timer]
OnBootSec=2min
OnUnitActiveSec=2min
AccuracySec=10s
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now my-admin-watch.timer
echo MY_ADMIN_WATCH_ENABLED
