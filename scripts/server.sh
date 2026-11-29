#!/bin/sh
# Run this ON THE SERVER (Ubuntu), inside a clone of this repo. It installs Docker
# if needed, writes the .env file once (admin token and public hostname), starts
# the whole system behind HTTPS and waits until the site answers.
# Safe to run again: it keeps the existing .env and only rebuilds what changed.
# Usage: sh scripts/server.sh
set -e

if ! command -v docker >/dev/null 2>&1; then
    echo "installing Docker..."
    sudo apt-get update -qq
    sudo apt-get install -y -qq docker.io docker-compose-v2 docker-buildx
fi

# Ask the machine for its own public address (the EC2 metadata service).
meta=http://169.254.169.254/latest
session=$(curl -fsS -X PUT "$meta/api/token" -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
ip=$(curl -fsS -H "X-aws-ec2-metadata-token: $session" "$meta/meta-data/public-ipv4")
# sslip.io is a free DNS service: 1-2-3-4.sslip.io resolves to 1.2.3.4. That
# gives the server a hostname, which a certificate needs, without buying a domain.
host=$(echo "$ip" | tr . -).sslip.io

if [ ! -f .env ]; then
    umask 077
    # Use the token handed in by scripts/aws-launch.sh, or make one.
    echo "ADMIN_TOKEN=${ADMIN_TOKEN:-$(openssl rand -hex 24)}" > .env
fi
# The hostname follows the machine's address, which changes if a fixed address
# is attached later (scripts/aws-fixed-ip.sh). The admin token is kept.
token_line=$(grep '^ADMIN_TOKEN=' .env)
umask 077
{
    echo "$token_line"
    echo "SITE_ADDRESS=$host"
} > .env

sudo docker compose --profile app --profile https up -d --build

echo "waiting for https://$host (the first certificate can take a minute)..."
tries=0
until curl -fsS "https://$host/healthz" >/dev/null 2>&1; do
    tries=$((tries + 1))
    if [ "$tries" -gt 60 ]; then
        echo "stop: the site did not answer in 3 minutes. Last log lines:"
        sudo docker compose --profile app --profile https ps -a
        sudo docker compose --profile app --profile https logs --tail 40 migrate api caddy
        exit 1
    fi
    sleep 3
done

echo "done: the site is live at https://$host"
echo "to run the smoke test from your own machine:"
echo "  ADMIN_TOKEN=$(grep '^ADMIN_TOKEN=' .env | cut -d= -f2) uv run python scripts/smoke.py https://$host"
