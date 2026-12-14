# PlexIntel Sora Cleanup Timer

This optional systemd timer removes temporary Sora MP4 files. Use Acorn for a production installation.

OpenWebUI on the NAS streams the returned URL from PlexIntel over HTTP.

Read the existing storage and retention settings from `/opt/plexintel/.env`. The values below illustrate the available settings:

```env
SORA_STORAGE_ROOT=/home/jmnovak/.sora
SORA_RETENTION_HOURS=24
```

`/etc/systemd/system/plexintel-sora-cleanup.service`

```ini
[Unit]
Description=Clean up old PlexIntel Sora video files

[Service]
Type=oneshot
User=jmnovak
WorkingDirectory=/opt/plexintel
EnvironmentFile=/opt/plexintel/.env
ExecStart=/opt/plexintel/plexenv/bin/python -m api.scripts.cleanup_sora_files
```

`/etc/systemd/system/plexintel-sora-cleanup.timer`

```ini
[Unit]
Description=Run PlexIntel Sora cleanup hourly

[Timer]
OnBootSec=10min
OnUnitActiveSec=1h
Persistent=true

[Install]
WantedBy=timers.target
```

If a separate rollout authorizes this optional timer, enable it with:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now plexintel-sora-cleanup.timer
```
