#!/bin/sh
# Run only the frozen B.1 inputs. No host files, credentials or network at runtime.
set -eu
cd "$(dirname "$0")/../.."
case ${1:-render} in
    render)
        mkdir -p eval/local
        proofs=$(mktemp -d "eval/local/render-proof.XXXXXXXX")
        printf 'Synthetic review sheets: %s\n' "$proofs"
        tag=b2
        engines="pypdfium2 pymupdf poppler"
        ;;
    text)
        tag=b2-text
        engines="pypdf pypdfium2 pymupdf poppler pdfplumber"
        ;;
    *) exit 2 ;;
esac
image=$(docker image inspect --format '{{.Id}}' "investment-research-pdf-comparison:$tag")
status=0
compare_engine() {
    docker run --rm --pull=never --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges --memory 640m --memory-swap 640m \
        --pids-limit 64 --cpus 1 --tmpfs /tmp:rw,noexec,nosuid,nodev,size=32m \
        "$image" "$@"
}
for engine in $engines; do
    if [ "$tag" = b2-text ]; then
        compare_engine "$engine" || status=1
    else
        compare_engine "$engine" --proof > "$proofs/$engine.png" || status=1
    fi
done
exit "$status"
