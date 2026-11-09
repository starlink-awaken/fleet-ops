#!/bin/sh
# Read-only, local-only factual metadata (no network, no SSH, no sudo, no secrets).
# Run only after explicit permission on the target device. Review output before sharing.
set -u
echo '==== HOST OBSERVATION (LOCAL ONLY) ===='
date -u '+observed_at_utc=%Y-%m-%dT%H:%M:%SZ'
uname -srm
if [ "$(uname -s)" = 'Darwin' ]; then
  sw_vers 2>/dev/null || true
  sysctl -n hw.model 2>/dev/null || true
  sysctl -n hw.memsize 2>/dev/null || true
  sysctl -n machdep.cpu.brand_string 2>/dev/null || true
  df -h / 2>/dev/null || true
  echo 'Service owner and process SHA require separate AUTHORIZED evidence; this script does not inspect Keychain or process env.'
else
  if [ -r /etc/os-release ]; then grep -E '^(NAME|VERSION|ID)=' /etc/os-release || true; fi
  if command -v lscpu >/dev/null 2>&1; then lscpu | grep -E '^(Architecture|CPU\(s\)|Model name):' || true; fi
  if command -v free >/dev/null 2>&1; then free -h || true; fi
  if command -v lsblk >/dev/null 2>&1; then lsblk -o NAME,SIZE,TYPE,FSTYPE 2>/dev/null || true; fi
  df -h / 2>/dev/null || true
  if command -v pveversion >/dev/null 2>&1; then pveversion 2>/dev/null || true; fi
fi
echo '==== END: user must attach source, actual host identity and VERIFIED proof separately ===='
