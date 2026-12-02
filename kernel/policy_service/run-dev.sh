#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
exec python3 server.py --transport tcp --host 127.0.0.1 --port 8718 --log-file /tmp/ace-policy_service.log
