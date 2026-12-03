#!/usr/bin/env bash
# add-binaries.sh — Add binaries that upstream published late to a mold
#
# Usage: add-binaries.sh <base-mold-directory> <mold-directory> <file ...>
#   Run from the repository root directory.
#
# Adds to the mold the binaries of the base mold that download the given
# files, with the version and the checksums changed; everything else in
# the added entries is carried over for review. The mold is left as it was
# when any step fails.
#
# Checksums of GitHub release assets come from the digest GitHub records for
# them. Anything else is downloaded and hashed.
#
# Output: the mold directory on stdout
#
# Environment variables:
#   GH_TOKEN — GitHub token for the release API (optional locally when gh is
#              logged in)
#
# Exit codes:
#   0 = Binaries added
#   2 = Internal error (missing tools, mold not found, checksum unavailable,
#       file not in the base mold or already in the mold, mold that lists
#       its platforms)

set -euo pipefail

USAGE="Usage: add-binaries.sh <base-mold-directory> <mold-directory> <file ...>"
BASE_DIR="${1:?$USAGE}"
BASE_DIR="${BASE_DIR%/}"
MOLD_DIR="${2:?$USAGE}"
MOLD_DIR="${MOLD_DIR%/}"
shift 2
[[ $# -gt 0 ]] || { echo "$USAGE" >&2; exit 2; }
FILES=("$@")

log() { echo "$1" >&2; }
die() { echo "ERROR: $1" >&2; exit 2; }

for cmd in gh jq curl python3; do
    command -v "$cmd" > /dev/null || die "$cmd is required"
done

BASE_VERSION=$(basename "$BASE_DIR")
VERSION=$(basename "$MOLD_DIR")
FAMILY=$(basename "$(dirname "$MOLD_DIR")")
[[ -f "${BASE_DIR}/mold.toml" ]] || die "${BASE_DIR}/mold.toml not found"
[[ -f "${MOLD_DIR}/mold.toml" ]] || die "${MOLD_DIR}/mold.toml not found"

MOLD_TEXT="$(dirname "${BASH_SOURCE[0]}")/lib/mold-text.py"

ADDED_URLS=$(python3 "$MOLD_TEXT" added-urls "${BASE_DIR}/mold.toml" "$BASE_VERSION" "$VERSION" \
    "${MOLD_DIR}/mold.toml" "${FILES[@]}") || die "cannot add ${FILES[*]} to ${MOLD_DIR}/mold.toml"

CHECKSUMS='{}'
while read -r url; do
    log "${FAMILY} ${VERSION}: ${url##*/}"
    digest=$(python3 "$MOLD_TEXT" checksum "$url") || die "no sha256 for ${url}"
    CHECKSUMS=$(jq --arg u "$url" --arg d "$digest" '. + {($u): $d}' <<< "$CHECKSUMS")
done <<< "$ADDED_URLS"

WORK=$(mktemp)
trap 'rm -f "$WORK"' EXIT
cp "${MOLD_DIR}/mold.toml" "$WORK"
python3 "$MOLD_TEXT" add "${BASE_DIR}/mold.toml" "$BASE_VERSION" "$VERSION" "$CHECKSUMS" \
    "$WORK" "${FILES[@]}" || die "cannot add ${FILES[*]} to ${MOLD_DIR}/mold.toml"
cp "$WORK" "${MOLD_DIR}/mold.toml"

echo "$MOLD_DIR"
