#!/usr/bin/env bash
# Build locally by default. Explicit --push publishes and pins the registry digest.
set -euo pipefail
if [[ $# -gt 1 || ( $# -eq 1 && "$1" != "--push" ) ]]; then
  echo "usage: $0 [--push]" >&2
  exit 2
fi
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
REPO=ghcr.io/saratomaz/cardano-node-tests-antithesis/cardano-node-leios
WORKFLOW="$ROOT/.github/workflows/cardano-node-governance.yaml"
REV=$(sed -n 's/^ARG LEIOS_NODE_REV=//p' "$ROOT/components/gov-cli/Dockerfile")
[[ "$REV" =~ ^[0-9a-f]{40}$ ]] || { echo "invalid pinned Leios revision" >&2; exit 1; }
for component in gov-configurator tx-firehose; do
  other=$(sed -n 's/^ARG LEIOS_NODE_REV=//p' "$ROOT/components/$component/Dockerfile")
  [[ "$REV" == "$other" ]] || { echo "$component source pin differs from gov-cli" >&2; exit 1; }
done
PREVIOUS=$(python3 - "$WORKFLOW" "$REPO" <<'PY'
import pathlib, re, sys
matches = re.findall(re.escape(sys.argv[2]) + r'@sha256:[0-9a-f]{64}', pathlib.Path(sys.argv[1]).read_text())
if len(matches) != 1:
    raise SystemExit("expected one pinned Leios image; refusing ambiguous publication")
print(matches[0])
PY
)
WORKDIR=$(mktemp -d)
cleanup() {
  find "$WORKDIR" -type d -exec chmod u+w '{}' +
  rm -rf "$WORKDIR"
}
trap cleanup EXIT
nix build --accept-flake-config --no-write-lock-file --builders "" --max-jobs 0 \
  --out-link "$WORKDIR/node" "github:IntersectMBO/cardano-node/${REV}#cardano-node"
NODE_OUT=$(readlink -f "$WORKDIR/node")
mkdir -p "$WORKDIR/context/nix/store"
nix-store --query --requisites "$NODE_OUT" > "$WORKDIR/runtime-paths"
while IFS= read -r path; do cp -a "$path" "$WORKDIR/context/nix/store/"; done < "$WORKDIR/runtime-paths"
ln -s "$NODE_OUT/bin/cardano-node" "$WORKDIR/context/cardano-node"
LOCAL_TAG="cardano-node-leios:${REV:0:8}"
REMOTE_TAG="${REPO}:${REV:0:8}"
docker build --platform linux/amd64 --build-arg "NODE_REV=$REV" --tag "$LOCAL_TAG" \
  --file "$ROOT/components/leios-node/Dockerfile.upstream" "$WORKDIR/context"
docker run --rm --network none "$LOCAL_TAG" --version
echo "Local matched node: $LOCAL_TAG"
if [[ ${1:-} == "--push" ]]; then
  docker tag "$LOCAL_TAG" "$REMOTE_TAG"
  docker push "$REMOTE_TAG"
  docker pull "$REMOTE_TAG"
  docker image inspect "$REMOTE_TAG" --format '{{json .RepoDigests}}' > "$WORKDIR/digests.json"
  python3 - "$WORKFLOW" "$WORKDIR/digests.json" "$REPO" "$PREVIOUS" <<'PY'
import json, pathlib, re, sys
path, digests, repository, previous = sys.argv[1:]
matches = [d for d in json.loads(pathlib.Path(digests).read_text())
           if re.fullmatch(re.escape(repository) + r'@sha256:[0-9a-f]{64}', d)]
text = pathlib.Path(path).read_text()
if len(matches) != 1 or text.count(previous) != 1:
    raise SystemExit("registry digest or workflow pin changed; refusing to overwrite")
pathlib.Path(path).write_text(text.replace(previous, matches[0]))
print("Pinned matched Leios node:", matches[0])
PY
fi
