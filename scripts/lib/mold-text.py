#!/usr/bin/env python3
"""Derive the mold of one release from the mold of another.

Usage:
  mold-text.py urls <base mold.toml> <old> <new> [missing-file ...]
  mold-text.py checksum <url>
  mold-text.py write <base mold.toml> <old> <new> <checksums> <new mold.toml>
                     [missing-file ...]

urls prints the download URLs of the base mold with version <old>
replaced by <new>, one per line, leaving out the binaries whose file names
are given as missing-file. The source archive of source.upstream cannot be
missing.

checksum prints the sha256 of the file at <url>. GitHub release assets
take the digest GitHub records for them; anything else is downloaded and
hashed.

write writes the mold of <new>: the base mold with the version, the URLs
and their checksums changed, and the binaries given as missing-file left
out. <checksums> is a JSON object from URL to sha256 that holds every URL
the new mold downloads. The new mold is checked afterwards.

The mold is edited as text rather than re-serialized, so that comments and
layout carry over.

Exit codes:
  0 = Done
  1 = The base mold cannot be used, or the result does not check out
  2 = Wrong arguments
"""

import hashlib
import json
import re
import subprocess
import sys
import tempfile
import tomllib

GITHUB_ASSET = re.compile(r'https://github\.com/([^/]+/[^/]+)/releases/download/([^/]+)/([^/]+)')


def file_name(url):
    return url.rsplit('/', 1)[1]


def derived_urls(source, old, new, missing):
    def is_kept(url):
        return file_name(url.replace(old, new)) not in missing

    urls = [b['url'] for b in source.get('binaries', []) if is_kept(b['url'])]
    if 'upstream' in source:
        if not is_kept(source['upstream']['url']):
            sys.exit('the source archive of source.upstream cannot be missing')
        urls.append(source['upstream']['url'])
    if 'build' in source and is_kept(source['build']['source_url']):
        urls.append(source['build']['source_url'])
    for url in urls:
        if old not in url:
            sys.exit(f'{url} does not contain {old}')
    return [url.replace(old, new) for url in urls]


def github_digest(url):
    m = GITHUB_ASSET.fullmatch(url)
    if m is None:
        return ''
    # A failed lookup falls through to downloading, which is slower but
    # gives the same answer.
    result = subprocess.run(['gh', 'api', f'repos/{m.group(1)}/releases/tags/{m.group(2)}'],
                            capture_output=True, text=True)
    if result.returncode != 0:
        return ''
    try:
        assets = json.loads(result.stdout)['assets']
    except (ValueError, KeyError):
        return ''
    digest = next((a.get('digest') or '' for a in assets if a['name'] == m.group(3)), '')
    return digest.removeprefix('sha256:')


def downloaded_digest(url):
    print(f'  downloading {file_name(url)} to hash it', file=sys.stderr)
    with tempfile.NamedTemporaryFile() as download:
        if subprocess.run(['curl', '-fsSL', '--retry', '3', '-o', download.name, url]).returncode != 0:
            sys.exit(f'cannot download {url}')
        sha256 = hashlib.sha256()
        while chunk := download.read(1 << 20):
            sha256.update(chunk)
    return sha256.hexdigest()


def checksum(url):
    digest = github_digest(url) or downloaded_digest(url)
    if not re.fullmatch(r'[0-9a-f]{64}', digest):
        sys.exit(f'no sha256 for {url}')
    return digest


def split_blocks(text):
    """Splits a mold into blocks: each runs from a header line (or the start
    of the file) to the next header line."""
    blocks, current = [], []
    for line in text.splitlines(keepends=True):
        if line.startswith('[') and current:
            blocks.append(current)
            current = []
        current.append(line)
    blocks.append(current)
    return blocks


def process_block(block, old, new, checksums, missing):
    """Rewrites one block on its own: version first, then its own url line
    (not one carried over from an earlier block). Returns no lines when the
    block downloads a missing file."""
    out, url = [], None
    for line in block:
        m = re.match(r'(\s*version\s*=\s*)"(.*)"', line)
        if m and m.group(2) == old:
            line = f'{m.group(1)}"{new}"\n'
        m = re.match(r'(\s*(?:url|source_url)\s*=\s*)"(.*)"', line)
        if m:
            url = m.group(2).replace(old, new)
        out.append(line)
    if url is None:
        return out
    if file_name(url) in missing:
        return []
    if url not in checksums:
        sys.exit(f'no checksum for {url}; this URL key is not supported')
    result = []
    for line in out:
        m = re.match(r'(\s*(?:url|source_url)\s*=\s*)"(.*)"', line)
        if m:
            line = f'{m.group(1)}"{url}"\n'
        m = re.match(r'(\s*(?:sha256|source_sha256)\s*=\s*)"(.*)"', line)
        if m:
            line = f'{m.group(1)}"{checksums[url]}"\n'
        result.append(line)
    return result


def derived_text(text, old, new, checksums, missing):
    # The rebuild table of a binary entry goes with the entry.
    out, dropped = [], False
    for block in split_blocks(text):
        if block[0].strip() == '[source.binaries.rebuild]' and dropped:
            continue
        processed = process_block(block, old, new, checksums, missing)
        if block[0].strip() == '[[source.binaries]]':
            dropped = not processed
        out += processed
    return ''.join(out)


def check_written(path, new, checksums):
    """The result must parse, name the new version, and every binary and
    build source must match the checksums exactly."""
    with open(path, 'rb') as f:
        mold = tomllib.load(f)
    source = mold['source']
    pairs = [(b['url'], b['sha256']) for b in source.get('binaries', [])]
    if 'upstream' in source:
        pairs.append((source['upstream']['url'], source['upstream']['sha256']))
    if 'build' in source:
        pairs.append((source['build']['source_url'], source['build']['source_sha256']))
    if mold['metadata']['version'] != new:
        sys.exit(f'version not replaced: expected {new}')
    for url, sha256 in pairs:
        if not re.fullmatch(r'[0-9a-f]{64}', sha256):
            sys.exit(f'{url} has no valid checksum')
        if checksums.get(url) != sha256:
            sys.exit(f'{url} does not have the expected checksum')
    if sorted(u for u, _ in pairs) != sorted(checksums):
        sys.exit('URLs do not match the checksums')


def load_source(path):
    with open(path, 'rb') as f:
        return tomllib.load(f)['source']


def main(argv):
    command, args = (argv[1], argv[2:]) if len(argv) > 1 else ('', [])
    if command == 'urls' and len(args) >= 3:
        base, old, new, *missing = args
        print('\n'.join(derived_urls(load_source(base), old, new, missing)))
    elif command == 'checksum' and len(args) == 1:
        print(checksum(args[0]))
    elif command == 'write' and len(args) >= 5:
        base, old, new, checksums, dst, *missing = args
        checksums = json.loads(checksums)
        with open(base) as f:
            text = derived_text(f.read(), old, new, checksums, missing)
        with open(dst, 'w') as f:
            f.write(text)
        check_written(dst, new, checksums)
    else:
        print(__doc__.split('\n\n')[1], file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
