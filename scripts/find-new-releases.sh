#!/usr/bin/env bash
# find-new-releases.sh — List upstream releases that have no mold yet, and
# binaries that upstream published after their mold was registered
#
# Usage: find-new-releases.sh
#   Run from the repository root directory.
#
# For each family under molds/, lists the stable upstream releases newer
# than the newest registered version. Older releases are not listed. Their
# molds are derived from the template, so that a mold registered while
# upstream had not published every binary is not copied. The template is
# picked among the molds that download every file the newest mold
# downloads, with their versions replaced: the newest of those whose
# binaries cover the most environments (platform and architecture). Molds
# from before upstream renamed its files are never picked.
#
# Upstream uploads release files some hours after tagging, and occasionally
# never uploads one of them. A release with files missing is left for a
# later run until it is GRACE_DAYS old, and listed with what it has after
# that. A release with none of its files, or without the source archive of
# source.upstream, is never listed.
#
# The molds of the major version of the template, and of the newest major
# version, that cover fewer environments are checked again: the binaries of
# the template for the environments they lack are listed as soon as
# upstream has published them, one environment at a time. Older major
# versions are not checked, since some of their environments were left out
# on purpose. A mold that lists its platforms is left to be changed by hand.
#
# Output: JSON array on stdout, one object per release or per environment
# to add to a mold:
#   {"kind": "new", "id": "llvm-23.1.0", "family": "llvm",
#    "version": "23.1.0", "base": "molds/llvm/22.1.0",
#    "newest": "molds/llvm/22.1.1",
#    "missing": ["LLVM-23.1.0-macOS-ARM64.tar.xz"]}
#   {"kind": "add", "id": "llvm-23.1.0-darwin-aarch64", "family": "llvm",
#    "version": "23.1.0", "base": "molds/llvm/23.1.1",
#    "mold": "molds/llvm/23.1.0", "environment": "darwin-aarch64",
#    "files": ["LLVM-23.1.0-macOS-ARM64.tar.xz"]}
# where base is the template, newest is the newest registered mold,
# missing lists the files of the template that a new release does not
# have, and files lists the files to add to mold for the environment.
#
# Environment variables:
#   GH_TOKEN — GitHub token for the release API (optional locally when gh is
#              logged in)
#
# Exit codes:
#   0 = Listed (possibly empty)
#   2 = Internal error (missing tools, unknown family, upstream unreachable)

set -euo pipefail
# A failure inside $(...) stops the script too.
shopt -s inherit_errexit

MOLDS_DIR="molds"
GNU_GCC_URL="https://ftp.gnu.org/gnu/gcc/"
GRACE_DAYS=7

log() { echo "$1" >&2; }
die() { echo "ERROR: $1" >&2; exit 2; }

for cmd in gh jq curl python3; do
    command -v "$cmd" > /dev/null || die "$cmd is required"
done

# Stable versions are plain X.Y.Z; release candidates never match.
STABLE_RE='^[0-9]+\.[0-9]+\.[0-9]+$'

# Prints the file names the base mold downloads, with its version replaced.
# Args: $1 = base mold dir, $2 = base version, $3 = new version
expected_files() {
    python3 - "$1/mold.toml" "$2" "$3" <<'EOF'
import sys, tomllib
path, old, new = sys.argv[1:]
with open(path, 'rb') as f:
    source = tomllib.load(f)['source']
urls = [b['url'] for b in source.get('binaries', [])]
if 'build' in source:
    urls.append(source['build']['source_url'])
for url in urls:
    print(url.rsplit('/', 1)[1].replace(old, new))
EOF
}

# Prints "<platform>-<arch>\t<file name>" per binary of a mold, with its
# version replaced.
# Args: $1 = mold dir, $2 = mold version, $3 = new version
binary_files() {
    python3 - "$1/mold.toml" "$2" "$3" <<'EOF'
import sys, tomllib
path, old, new = sys.argv[1:]
with open(path, 'rb') as f:
    source = tomllib.load(f)['source']
for b in source.get('binaries', []):
    print(f"{b['platform']}-{b['arch']}\t{b['url'].rsplit('/', 1)[1].replace(old, new)}")
EOF
}

# Args: $1 = mold dir
# Output: "yes" when the mold lists its platforms, otherwise "no"
lists_platforms() {
    python3 - "$1/mold.toml" <<'EOF'
import sys, tomllib
with open(sys.argv[1], 'rb') as f:
    print('yes' if 'platforms' in tomllib.load(f)['source'] else 'no')
EOF
}

# Args: $1 = mold dir, $2 = mold version
# Output: the number of environments its binaries cover
environment_count() {
    local files
    files=$(binary_files "$1" "$2" "$2")
    if [[ -z "$files" ]]; then
        echo 0
    else
        cut -f1 <<< "$files" | sort -u | wc -l
    fi
}

# Args: $1 = mold dir, $2 = mold version, $3 = other mold dir,
#       $4 = other version
# Output: "yes" when the mold downloads every file the other mold
# downloads, with its version replaced by the other version, otherwise "no"
downloads_all() {
    python3 - "$1/mold.toml" "$2" "$3/mold.toml" "$4" <<'EOF'
import sys, tomllib
def files(path, old, new):
    with open(path, 'rb') as f:
        source = tomllib.load(f)['source']
    urls = [b['url'] for b in source.get('binaries', [])]
    if 'upstream' in source:
        urls.append(source['upstream']['url'])
    if 'build' in source:
        urls.append(source['build']['source_url'])
    return {url.rsplit('/', 1)[1].replace(old, new) for url in urls}
mold, version, other, other_version = sys.argv[1:]
print('yes' if files(other, other_version, other_version)
      <= files(mold, version, other_version) else 'no')
EOF
}

# Args: $1 = family dir, $2 = registered versions, one per line, oldest first
# Output: the newest version among those that download every file of the
# newest version and whose binaries cover the most environments
template_version() {
    local newest version eligible count best=-1 template=""
    newest=$(tail -1 <<< "$2")
    while read -r version; do
        eligible=$(downloads_all "$1$version" "$version" "$1$newest" "$newest")
        [[ "$eligible" == yes ]] || continue
        count=$(environment_count "$1$version" "$version")
        if [[ $count -ge $best ]]; then
            best=$count
            template=$version
        fi
    done <<< "$2"
    echo "$template"
}

# Prints the file name of the source archive of source.upstream, with its
# version replaced, or nothing when the base mold has none.
# Args: $1 = base mold dir, $2 = base version, $3 = new version
upstream_file() {
    python3 - "$1/mold.toml" "$2" "$3" <<'EOF'
import sys, tomllib
path, old, new = sys.argv[1:]
with open(path, 'rb') as f:
    source = tomllib.load(f)['source']
if 'upstream' in source:
    print(source['upstream']['url'].rsplit('/', 1)[1].replace(old, new))
EOF
}

# Args: $1 = family, $2 = version, $3 = file name, $4 = release assets
# Succeeds when the release has the file.
is_published() {
    case "$1" in
        llvm) [[ " $4 " == *" $3 "* ]] ;;
        gcc)  gcc_file_published "$2" "$3" ;;
    esac
}

# Args: none
# Output: "<version>\t<published at>\t<space-separated asset names>" per release
llvm_releases() {
    gh api --paginate 'repos/llvm/llvm-project/releases?per_page=100' \
        --jq '.[] | select(.draft == false and .prerelease == false)
              | select(.tag_name | startswith("llvmorg-"))
              | "\(.tag_name | ltrimstr("llvmorg-"))\t\(.published_at)\t\([.assets[].name] | join(" "))"' \
        || die "cannot list LLVM releases"
}

# Args: none
# Output: one version per line. The GNU mirror has no release date, and a
# release has a single file, so the date is never needed.
gcc_versions() {
    local listing
    listing=$(curl -fsSL --retry 3 "$GNU_GCC_URL") || die "cannot list $GNU_GCC_URL"
    grep -oE 'href="gcc-[0-9]+\.[0-9]+\.[0-9]+/"' <<< "$listing" \
        | sed -E 's/^href="gcc-//; s|/"$||' | sort -uV
}

# Args: $1 = version, $2 = file name. Succeeds when the GNU mirror has it.
gcc_file_published() {
    curl -fsSI --retry 3 -o /dev/null "${GNU_GCC_URL}gcc-$1/$2"
}

# Args: $1 = version a, $2 = version b. Succeeds when a > b.
version_gt() {
    [[ "$1" != "$2" && "$(printf '%s\n%s\n' "$1" "$2" | sort -V | tail -1)" == "$1" ]]
}

RESULT='[]'

# Args: $1 = release date (ISO 8601). Succeeds when older than GRACE_DAYS.
past_grace() {
    [[ -n "$1" ]] || return 1
    python3 - "$1" "$GRACE_DAYS" <<'EOF'
import sys
from datetime import datetime, timedelta, timezone
published = datetime.fromisoformat(sys.argv[1].replace('Z', '+00:00'))
grace = timedelta(days=int(sys.argv[2]))
sys.exit(0 if datetime.now(timezone.utc) - published > grace else 1)
EOF
}

# Args: $1 = family, $2 = version, $3 = base mold dir, $4 = newest mold dir,
#       $5.. = missing files
add_release() {
    local family="$1" version="$2" base="$3" newest="$4"
    shift 4
    RESULT=$(jq --arg f "$family" --arg v "$version" --arg b "$base" --arg n "$newest" \
        --args '. + [{kind: "new", id: "\($f)-\($v)", family: $f, version: $v, base: $b,
                      newest: $n, missing: $ARGS.positional}]' "$@" <<< "$RESULT")
}

# Args: $1 = family, $2 = version, $3 = base mold dir, $4 = mold dir,
#       $5 = environment, $6.. = files
add_binaries() {
    local family="$1" version="$2" base="$3" mold="$4" environment="$5"
    shift 5
    RESULT=$(jq --arg f "$family" --arg v "$version" --arg b "$base" --arg m "$mold" \
        --arg e "$environment" \
        --args '. + [{kind: "add", id: "\($f)-\($v)-\($e)", family: $f, version: $v,
                      base: $b, mold: $m, environment: $e, files: $ARGS.positional}]' \
        "$@" <<< "$RESULT")
}

# Lists, one environment at a time, the binaries of the template for the
# environments that the molds of its major version and of the newest major
# version lack, when upstream has published all of them.
# Args: $1 = family, $2 = template version, $3 = newest version,
#       $4 = registered versions, one per line, $5 = upstream releases
recheck_molds() {
    local family="$1" template="$2" newest="$3" versions="$4" releases="$5"
    local base="${MOLDS_DIR}/${family}/${template}"
    local version mold have offered offered_environments assets environment
    local files_of_env file env_files unpublished listed
    while read -r version; do
        [[ "$version" != "$template" ]] || continue
        [[ "${version%%.*}" == "${template%%.*}" || "${version%%.*}" == "${newest%%.*}" ]] \
            || continue
        mold="${MOLDS_DIR}/${family}/${version}"
        have=$(binary_files "$mold" "$version" "$version" | cut -f1)
        offered=$(binary_files "$base" "$template" "$version")
        assets=$(awk -F'\t' -v v="$version" '$1 == v { print $3 }' <<< "$releases")
        offered_environments=$(cut -f1 <<< "$offered" | sort -u)
        while read -r environment; do
            [[ -n "$environment" ]] || continue
            grep -qxF "$environment" <<< "$have" && continue
            env_files=()
            unpublished=()
            files_of_env=$(awk -F'\t' -v e="$environment" '$1 == e { print $2 }' <<< "$offered")
            while read -r file; do
                env_files+=("$file")
                is_published "$family" "$version" "$file" "$assets" || unpublished+=("$file")
            done <<< "$files_of_env"
            listed=$(lists_platforms "$mold")
            if [[ ${#unpublished[@]} -gt 0 ]]; then
                log "${family}: ${version} lacks ${environment}; upstream has no ${unpublished[*]}"
            elif [[ "$listed" == yes ]]; then
                log "${family}: ${version} lacks ${environment} and lists its platforms; left"
            else
                log "${family}: ${version} lacks ${environment}; listed to add ${env_files[*]}"
                add_binaries "$family" "$version" "$base" "$mold" "$environment" "${env_files[@]}"
            fi
        done <<< "$offered_environments"
    done <<< "$versions"
}

# Upstream listings are read into variables rather than through process
# substitution, so that a failed request stops the script instead of
# looking like an empty listing.
for family_dir in "$MOLDS_DIR"/*/; do
    family=$(basename "$family_dir")
    versions=$(find "$family_dir" -mindepth 2 -maxdepth 2 -name mold.toml \
        | sed -E 's|.*/([^/]+)/mold\.toml$|\1|' | sort -V)
    [[ -n "$versions" ]] || continue
    newest=$(tail -1 <<< "$versions")
    template=$(template_version "$family_dir" "$versions")
    base="${MOLDS_DIR}/${family}/${template}"
    log "${family}: newest registered is ${newest}; the template is ${template}"

    case "$family" in
        llvm) releases=$(llvm_releases) ;;
        gcc)  releases=$(gcc_versions) ;;
        *)    die "no upstream is known for family '${family}'" ;;
    esac

    while IFS=$'\t' read -r version published assets; do
        [[ "$version" =~ $STABLE_RE ]] || continue
        version_gt "$version" "$newest" || continue
        source_file=$(upstream_file "$base" "$template" "$version")
        if [[ -n "$source_file" ]] && ! is_published "$family" "$version" "$source_file" "$assets"; then
            log "${family}: ${version} is missing the source ${source_file}; skipped"
            continue
        fi
        files=$(expected_files "$base" "$template" "$version")
        missing=()
        while read -r file; do
            is_published "$family" "$version" "$file" "$assets" || missing+=("$file")
        done <<< "$files"
        if [[ ${#missing[@]} -gt 0 ]]; then
            if [[ ${#missing[@]} -eq $(wc -l <<< "$files") ]] || ! past_grace "$published"; then
                log "${family}: ${version} is missing ${missing[*]}; skipped"
                continue
            fi
            log "${family}: ${version} is missing ${missing[*]}; listed without them"
        fi
        add_release "$family" "$version" "$base" "${MOLDS_DIR}/${family}/${newest}" \
            "${missing[@]}"
    done <<< "$releases"

    recheck_molds "$family" "$template" "$newest" "$versions" "$releases"
done

jq 'sort_by(.family, (.version | split(".") | map(tonumber)), .kind, .id)' <<< "$RESULT"
