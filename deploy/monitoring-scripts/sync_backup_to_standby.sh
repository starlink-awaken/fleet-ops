#!/bin/bash
set -euo pipefail
REMOTE="genesis@100.88.20.78"
SSH_OPTS="-i /opt/genesis/.ssh/id_ed25519 -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=/opt/genesis/.ssh/known_hosts -o ConnectTimeout=10"
rsync -az --delete -e "ssh $SSH_OPTS" /opt/genesis/monitoring/backups/ "$REMOTE:/opt/genesis/monitoring/backups/"
echo "$(date -Is) synced to $REMOTE"
