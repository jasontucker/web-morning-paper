#!/bin/bash
# Rebuild the image and recreate the container (on Unraid).
set -euo pipefail
cd "$(dirname "$0")"
docker build -t newspaper:local .
cd /boot/config/plugins/compose.manager/projects/newspaper
docker compose -p newspaper up -d --force-recreate
