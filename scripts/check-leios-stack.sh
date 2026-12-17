#!/usr/bin/env bash
# Fail before paying for a run if an image rebuild/publication is incomplete.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
TESTNET=${1:?usage: check-leios-stack.sh TESTNET_DIRECTORY}
REV=$(sed -n 's/^ARG LEIOS_NODE_REV=//p' "$ROOT/components/gov-cli/Dockerfile")
[[ "$REV" =~ ^[0-9a-f]{40}$ ]] || { echo "invalid source pin" >&2; exit 1; }
for component in gov-configurator tx-firehose; do
  other=$(sed -n 's/^ARG LEIOS_NODE_REV=//p' "$ROOT/components/$component/Dockerfile")
  [[ "$REV" == "$other" ]] || { echo "$component source differs from gov-cli" >&2; exit 1; }
done
config=$(docker compose -f "$TESTNET/docker-compose.yaml" config --format json)
for service in p1 gov-cli gov-configurator tx-firehose; do
  image=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["services"][sys.argv[1]]["image"])' "$service" <<< "$config")
  [[ "$image" == *@sha256:* ]] || { echo "$service image must be immutable" >&2; exit 1; }
  docker pull "$image"
  actual=$(docker image inspect "$image" --format '{{ index .Config.Labels "io.cardano.leios.node-revision" }}')
  [[ "$actual" == "$REV" ]] || {
    echo "$service revision is $actual; expected $REV. Finish publishing/re-pinning before running." >&2
    exit 1
  }
done
echo "Pinned Leios node, CLI, genesis generator and firehose match $REV"
