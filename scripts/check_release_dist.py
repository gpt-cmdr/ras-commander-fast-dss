"""Release completeness gate: ``dist/`` holds exactly one wheel per supported platform and the sdist.

    python scripts/check_release_dist.py <dist dir>

Run by the publish job before anything is attached or uploaded, so a release that lacks a
platform (for example a macOS wheel) fails instead of being published without it. Every file
must carry the version in ``Cargo.toml``; a missing, duplicate or unexpected file fails.
"""
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Platform name -> the wheel filename's platform tag. maturin writes the manylinux2014 wheels
# with the compressed tag `manylinux_2_17_<arch>.manylinux2014_<arch>`.
PLATFORMS = {
    "Windows x86_64": r"win_amd64",
    "Linux x86_64 (glibc)": r"manylinux_2_17_x86_64\.manylinux2014_x86_64",
    "Linux aarch64 (glibc)": r"manylinux_2_17_aarch64\.manylinux2014_aarch64",
    "Linux x86_64 (musl)": r"musllinux_1_2_x86_64",
    "Linux aarch64 (musl)": r"musllinux_1_2_aarch64",
    "macOS arm64": r"macosx_11_0_arm64",
    "macOS x86_64": r"macosx_10_12_x86_64",
}


def problems(names, version):
    """Every reason the file names are not a complete release of ``version``."""
    stem = f"ras_commander_fast_dss-{re.escape(version)}"
    expected = {name: rf"{stem}-cp310-abi3-{tag}\.whl" for name, tag in PLATFORMS.items()}
    expected["source distribution"] = rf"{stem}\.tar\.gz"
    found, known = [], set()
    for label, pattern in expected.items():
        matches = [n for n in names if re.fullmatch(pattern, n)]
        known.update(matches)
        if len(matches) != 1:
            found.append(f"{label}: expected one file, found {len(matches)}")
    found += [f"unexpected file: {n}" for n in sorted(set(names) - known)]
    return found


def main(argv):
    if len(argv) != 1:
        sys.exit(__doc__)
    version = tomllib.loads((ROOT / "Cargo.toml").read_text(encoding="utf-8"))["workspace"]["package"]["version"]
    names = sorted(p.name for p in Path(argv[0]).iterdir())
    found = problems(names, version)
    if found:
        sys.exit("release is incomplete: " + "; ".join(found))
    print(f"release {version} is complete: {len(names)} files")


if __name__ == "__main__":
    main(sys.argv[1:])
