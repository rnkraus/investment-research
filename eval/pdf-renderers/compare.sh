#!/bin/sh
# Run only the frozen B.1 inputs. No host files, credentials or network at runtime.
set -eu
cd "$(dirname "$0")/../.."
mkdir -p eval/local
proofs=$(mktemp -d "eval/local/render-proof.XXXXXXXX")
printf 'Synthetic review sheets: %s\n' "$proofs"
image=$(docker image inspect --format '{{.Id}}' investment-research-pdf-comparison:b2)
status=0
for engine in pypdfium2 pymupdf poppler; do
    docker run --rm --pull=never --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges --memory 640m --memory-swap 640m \
        --pids-limit 64 --cpus 1 --tmpfs /tmp:rw,noexec,nosuid,nodev,size=32m \
        "$image" "$engine" --proof > "$proofs/$engine.png" || status=1
done
exit "$status"
