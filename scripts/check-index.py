#!/usr/bin/env python3
"""Check index.toml against the molds it is generated from.

Usage: check-index.py [--kept FILE]
  Run from the repository root directory.

Checks:
  - every toolchain has a status, a license and a c_compiler
  - every mold is in the index once, and every toolchain has one mold
  - an active toolchain has an ingot for every environment it supports,
    and so has a disabled toolchain unless it has no ingots at all

The environments a toolchain supports are given by
scripts/mold-environments.py.

--kept FILE names the molds whose entry generate-index.sh kept or left out
because their ingots were not built, one "family version" per line. For
those molds, a missing ingot or a missing entry is printed as a warning, so
that one failed build does not hold back the rest of the index.

Exit codes:
  0 = The index matches the molds, apart from the warnings
  1 = The index breaks at least one check; each problem is printed
  2 = The arguments are wrong, or the --kept file cannot be read
"""

import argparse
import importlib.util
import sys
import tomllib
from pathlib import Path

STATUSES = {"active", "deprecated", "disabled"}


def load_script(name):
    path = Path(__file__).with_name(name)
    spec = importlib.util.spec_from_file_location(path.stem.replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


environments = load_script("mold-environments.py")


def load_molds(errors):
    molds = {}
    for path in sorted(Path("molds").rglob("mold.toml")):
        try:
            with path.open("rb") as f:
                mold = tomllib.load(f)
            key = (mold["metadata"]["family"], mold["metadata"]["version"])
        except (tomllib.TOMLDecodeError, KeyError) as e:
            errors.append(f"{path}: cannot be read: {e}")
            continue
        if key in molds:
            errors.append(f"{path}: is a second mold for {' '.join(key)}")
            continue
        molds[key] = mold
    return molds


def load_kept(parser, path):
    if path is None:
        return set()
    try:
        with open(path) as f:
            return {tuple(line.split()) for line in f if line.strip()}
    except OSError as e:
        parser.error(f"cannot read --kept {path}: {e.strerror}")


def check_toolchain(name, toolchain, mold, tier1, errors, missing_ingots):
    status = toolchain.get("status")
    if status not in STATUSES:
        errors.append(f"{name}: status is {status!r}")
    if not toolchain.get("license"):
        errors.append(f"{name}: has no license")
    if not toolchain.get("c_compiler"):
        errors.append(f"{name}: has no c_compiler")
    if mold is None:
        errors.append(f"{name}: has no mold")
        return

    ingots = {environments.environment(i) for i in toolchain.get("ingots", [])}
    if status == "active" or (status == "disabled" and ingots):
        for missing in sorted(environments.supported_environments(mold, tier1) - ingots):
            missing_ingots.append(f"{name}: has no ingot for {missing}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kept", help="molds whose entry was kept or left out")
    kept = load_kept(parser, parser.parse_args().kept)

    errors = []
    warnings = []
    with open("index.toml", "rb") as f:
        index = tomllib.load(f)
    tier1 = environments.tier1_environments()
    molds = load_molds(errors)

    listed = set()
    for toolchain in index.get("toolchains", []):
        key = (toolchain.get("family"), toolchain.get("version"))
        name = " ".join(map(str, key))
        if key in listed:
            errors.append(f"{name}: is listed more than once")
        listed.add(key)
        missing_ingots = warnings if key in kept else errors
        check_toolchain(name, toolchain, molds.get(key), tier1, errors, missing_ingots)
    for key in sorted(molds.keys() - listed):
        unlisted = warnings if key in kept else errors
        unlisted.append(f"{' '.join(key)}: has a mold but is not in the index")

    for warning in warnings:
        print(f"::warning::{warning} (its ingots were not built)")
    for error in errors:
        print(f"::error::{error}")
    print(f"{len(listed)} toolchains, {len(molds)} molds, {len(errors)} problems, "
          f"{len(warnings)} warnings")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
