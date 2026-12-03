#!/usr/bin/env python3
"""Derive the mold of one release, or binaries for it, from the mold of
another.

Usage:
  mold-text.py urls <base mold.toml> <old> <new> [missing-file ...]
  mold-text.py checksum <url>
  mold-text.py write <base mold.toml> <old> <new> <checksums> <new mold.toml>
                     [missing-file ...]
  mold-text.py added-urls <base mold.toml> <old> <new> <mold.toml> <file ...>
  mold-text.py add <base mold.toml> <old> <new> <checksums> <mold.toml>
                   <file ...>
  mold-text.py shared <mold.toml> <other mold.toml>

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

added-urls prints the URLs of the given files as the base mold would
download them with version <old> replaced by <new>, one per line. It
refuses a file that <mold.toml> already downloads or has a binary for the
environment of, or that the base mold has no binary for, and a
<mold.toml> that lists its platforms, since the list would need changing
too.

add adds to <mold.toml>, the mold of <new>, the binaries of the base mold
that download the given files. They go after its last binary, with their
subtables. <checksums> holds the URLs of the added files. The mold is
checked afterwards.

shared prints <mold.toml> without the binaries, with their subtables, for
the environments that <other mold.toml> has no binary for.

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


def environment(binary):
    return f"{binary['platform']}-{binary['arch']}"


def added_urls(base_source, mold_source, mold, old, new, files):
    if 'platforms' in mold_source:
        sys.exit(f'{mold} lists its platforms; add them by hand')
    have = {file_name(b['url']) for b in mold_source.get('binaries', [])}
    covered = {environment(b) for b in mold_source.get('binaries', [])}
    offered = {file_name(b['url'].replace(old, new)): b for b in base_source.get('binaries', [])}
    for file in files:
        if file in have:
            sys.exit(f'{mold} already downloads {file}')
        if file not in offered:
            sys.exit(f'the base mold has no binary that downloads {file}')
        if environment(offered[file]) in covered:
            sys.exit(f'{mold} already has a binary for {environment(offered[file])}')
    return [offered[file]['url'].replace(old, new) for file in files]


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


def is_binary_header(line):
    return line.startswith(('[[source.binaries]]', '[source.binaries.'))


def binary_groups(text):
    """Returns the [[source.binaries]] entries of a mold as lists of blocks,
    each entry with the subtables that follow it."""
    groups = []
    for block in split_blocks(text):
        if block[0].startswith('[[source.binaries]]'):
            groups.append([block])
        elif block[0].startswith('[source.binaries.') and groups:
            groups[-1].append(block)
    return groups


def ends_with_blank_line(lines):
    return bool(lines) and lines[-1].strip() == ''


def added_text(base_text, mold_text, old, new, checksums, files):
    """Returns mold_text with the binary entries of base_text that download
    files appended after its last binary entry."""
    added = []
    for group in binary_groups(base_text):
        m = re.search(r'^\s*url\s*=\s*"(.*)"', ''.join(group[0]), re.M)
        if m is None:
            sys.exit('a binary of the base mold has no url line to read')
        if file_name(m.group(1).replace(old, new)) not in files:
            continue
        lines = [line for block in group
                 for line in process_block(block, old, new, checksums, [])]
        if not ends_with_blank_line(lines):
            lines.append('\n')
        added.append(lines)
    if len(added) != len(files):
        sys.exit('the base mold does not download every file to add')

    blocks = split_blocks(mold_text)
    last = max((i for i, b in enumerate(blocks) if is_binary_header(b[0])), default=None)
    if last is None:
        sys.exit('the mold has no binaries to add to')
    if not ends_with_blank_line(blocks[last]):
        blocks[last].append('\n')
    blocks[last + 1:last + 1] = added
    return ''.join(line for block in blocks for line in block)


def shared_text(text, other_source):
    """Returns text without the binary entries, with their subtables, for
    the environments that other_source has no binary for."""
    kept = {environment(b) for b in other_source.get('binaries', [])}
    environments = [environment(b) for b in tomllib.loads(text)['source'].get('binaries', [])]
    out, index, dropped = [], -1, False
    for block in split_blocks(text):
        if block[0].startswith('[[source.binaries]]'):
            index += 1
            dropped = environments[index] not in kept
        elif not block[0].startswith('[source.binaries.'):
            dropped = False
        if not dropped:
            out += block
    return ''.join(out)


def check_written(path, new, checksums, exact=True):
    """The result must parse, name the new version, and every binary and
    build source must have a valid checksum. With exact, its URLs must be
    those of checksums with the same checksums; without, those of checksums
    must be among its URLs."""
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
    urls = [u for u, _ in pairs]
    if len(set(urls)) != len(urls):
        sys.exit('a URL is downloaded twice')
    for url, sha256 in pairs:
        if not re.fullmatch(r'[0-9a-f]{64}', sha256):
            sys.exit(f'{url} has no valid checksum')
        if url in checksums and checksums[url] != sha256:
            sys.exit(f'{url} does not have the expected checksum')
    if exact and sorted(urls) != sorted(checksums):
        sys.exit('URLs do not match the checksums')
    if not exact and not set(checksums) <= set(urls):
        sys.exit('not every added URL is in the mold')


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
    elif command == 'added-urls' and len(args) >= 5:
        base, old, new, mold, *files = args
        print('\n'.join(added_urls(load_source(base), load_source(mold), mold, old, new, files)))
    elif command == 'add' and len(args) >= 6:
        base, old, new, checksums, mold, *files = args
        checksums = json.loads(checksums)
        with open(base) as f:
            base_text = f.read()
        with open(mold) as f:
            text = added_text(base_text, f.read(), old, new, checksums, files)
        with open(mold, 'w') as f:
            f.write(text)
        check_written(mold, new, checksums, exact=False)
    elif command == 'shared' and len(args) == 2:
        mold, other = args
        with open(mold) as f:
            print(shared_text(f.read(), load_source(other)), end='')
    else:
        print(__doc__.split('\n\n')[1], file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
