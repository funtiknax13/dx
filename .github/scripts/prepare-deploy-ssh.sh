#!/usr/bin/env bash
set -euo pipefail

if [[ -z "${DEPLOY_HOST:-}" || -z "${DEPLOY_USER:-}" ]]; then
  echo '::error::DEPLOY_HOST and DEPLOY_USER must both be configured in repository secrets.'
  exit 1
fi

if [[ "$DEPLOY_HOST" == *://* || "$DEPLOY_HOST" == */* || "$DEPLOY_HOST" == *@* || "$DEPLOY_HOST" =~ [[:space:]] ]]; then
  echo '::error::DEPLOY_HOST must contain only an IP address or hostname, without a URL, username, port, or whitespace.'
  exit 1
fi

mkdir -p "$HOME/.ssh"
chmod 700 "$HOME/.ssh"
scan_file="$(mktemp)"
trap 'rm -f -- "$scan_file"' EXIT

for attempt in 1 2 3; do
  echo "Reading SSH host keys on port 22 (attempt $attempt/3)…"
  # -T limits individual probes; timeout also bounds DNS resolution and the
  # combined wait across key types. Never write an empty/failed scan as trusted.
  if timeout 25s ssh-keyscan -T 10 -H "$DEPLOY_HOST" > "$scan_file"; then
    if [[ -s "$scan_file" ]] && ssh-keygen -l -f "$scan_file" > /dev/null; then
      cat "$scan_file" >> "$HOME/.ssh/known_hosts"
      chmod 600 "$HOME/.ssh/known_hosts"
      echo 'SSH host keys received. Continuing deployment.'
      exit 0
    fi
    echo '::warning::SSH host-key lookup returned no valid keys.'
  else
    scan_status=$?
    echo "::warning::SSH host-key lookup failed with exit code $scan_status."
  fi
  if [[ "$attempt" -lt 3 ]]; then
    sleep 5
  fi
done

echo '::error::Could not obtain SSH host keys after 3 attempts. Check DEPLOY_HOST, sshd on port 22, server availability, and firewall access from GitHub Actions. File synchronization and backend deployment have not started.'
exit 1
