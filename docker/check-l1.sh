#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
cd "$(dirname "$0")/.."
img="${IMG:-ace-agent:dev}"
if [[ "${1:-}" != --offline ]]; then
    [[ $# == 0 ]] || { echo "usage: bash docker/check-l1.sh [--offline]" >&2; exit 2; }
    docker build -f docker/Dockerfile -t "$img" .
else
    [[ $# == 1 ]] || exit 2
fi
docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$img"
docker run --pull=never --rm --network none --read-only --tmpfs /tmp:rw,nosuid,nodev,size=32m \
    --cap-drop ALL --security-opt no-new-privileges --user 65534:65534 \
    --entrypoint python3 "$img" docker/smoke.py
