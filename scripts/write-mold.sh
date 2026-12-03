#!/usr/bin/env bash
# write-mold.sh — Write the mold of a new release from the mold of an earlier one
#
# Usage: write-mold.sh <base-mold-directory> <version> [missing-file ...]
#   Run from the repository root directory.
#
# Copies the base mold and changes only the version, the download URLs and
# their checksums, the source archive of source.upstream included;
# everything else is carried over for review. Binaries whose
# file names are given as missing-file are left out. The source archive of
# source.upstream cannot be missing.
#
# Checksums of GitHub release assets come from the digest GitHub records for
# them. Anything else is downloaded and hashed.
#
# Output: the new mold directory on stdout
#
# Environment variables:
#   GH_TOKEN — GitHub token for the release API (optional locally when gh is
#              logged in)
#
# Exit codes:
#   0 = Mold written
#   2 = Internal error (missing tools, mold already present, checksum
#       unavailable, unexpected base mold layout)

set -euo pipefail

BASE_DIR="${1:?Usage: write-mold.sh <base-mold-directory> <version> [missing-file ...]}"
BASE_DIR="${BASE_DIR%/}"
VERSION="${2:?Usage: write-mold.sh <base-mold-directory> <version> [missing-file ...]}"
shift 2
MISSING=("$@")

log() { echo "$1" >&2; }
die() { echo "ERROR: $1" >&2; exit 2; }

for cmd in gh jq curl python3; do
    command -v "$cmd" > /dev/null || die "$cmd is required"
done

BASE_VERSION=$(basename "$BASE_DIR")
FAMILY=$(basename "$(dirname "$BASE_DIR")")
NEW_DIR="$(dirname "$BASE_DIR")/${VERSION}"
[[ -f "${BASE_DIR}/mold.toml" ]] || die "${BASE_DIR}/mold.toml not found"
[[ ! -e "$NEW_DIR" ]] || die "${NEW_DIR} already exists"

MOLD_TEXT="$(dirname "${BASH_SOURCE[0]}")/lib/mold-text.py"

NEW_URLS=$(python3 "$MOLD_TEXT" urls "${BASE_DIR}/mold.toml" "$BASE_VERSION" "$VERSION" \
    ${MISSING[@]+"${MISSING[@]}"}) || die "cannot derive the new URLs from ${BASE_DIR}/mold.toml"

CHECKSUMS='{}'
while read -r url; do
    log "${FAMILY} ${VERSION}: ${url##*/}"
    digest=$(python3 "$MOLD_TEXT" checksum "$url") || die "no sha256 for ${url}"
    CHECKSUMS=$(jq --arg u "$url" --arg d "$digest" '. + {($u): $d}' <<< "$CHECKSUMS")
done <<< "$NEW_URLS"

mkdir -p "$NEW_DIR"
python3 "$MOLD_TEXT" write "${BASE_DIR}/mold.toml" "$BASE_VERSION" "$VERSION" "$CHECKSUMS" \
    "${NEW_DIR}/mold.toml" ${MISSING[@]+"${MISSING[@]}"} \
    || { rm -rf "$NEW_DIR"; die "cannot write ${NEW_DIR}/mold.toml"; }

echo "$NEW_DIR"
