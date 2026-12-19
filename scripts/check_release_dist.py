"""Release completeness gate: exactly one wheel per supported platform, and the sdist.

    python scripts/check_release_dist.py <artifacts dir> <dist dir>

``<artifacts dir>`` holds one folder per build artifact, as ``download-artifact`` writes them
without ``merge-multiple``. Each artifact must hold exactly the file its build job owns, so a
GitHub-hosted macOS job cannot supply or replace a Linux, Windows or source distribution. Only
then are the files copied into ``<dist dir>``, which must not exist yet.

Run by the publish job before anything is attached or uploaded, so a release that lacks a
platform (for example a macOS wheel) fails instead of being published without it. Every file
must carry the version in ``Cargo.toml``; a missing, duplicate or unexpected file fails.
"""
import re
import shutil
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


# Platform name -> the artifact its build job uploads (`matrix.platform` in build.yml).
ARTIFACTS = {
    "Windows x86_64": "dist-windows-x86_64",
    "Linux x86_64 (glibc)": "dist-manylinux-x86_64",
    "Linux aarch64 (glibc)": "dist-manylinux-aarch64",
    "Linux x86_64 (musl)": "dist-musllinux-x86_64",
    "Linux aarch64 (musl)": "dist-musllinux-aarch64",
    "macOS arm64": "dist-macos-arm64",
    "macOS x86_64": "dist-macos-x86_64",
}


def problems(artifacts, version):
    """Every reason ``{artifact name: [file names]}`` is not a complete release of ``version``."""
    stem = f"ras_commander_fast_dss-{re.escape(version)}"
    expected = {ARTIFACTS[name]: (name, rf"{stem}-cp310-abi3-{tag}\.whl")
                for name, tag in PLATFORMS.items()}
    expected["dist-source"] = ("source distribution", rf"{stem}\.tar\.gz")
    found = []
    for artifact, (label, pattern) in expected.items():
        names = artifacts.get(artifact, [])
        matches = [n for n in names if re.fullmatch(pattern, n)]
        if len(matches) != 1:
            found.append(f"{label}: expected one file in {artifact}, found {len(matches)}")
        found += [f"unexpected file in {artifact}: {n}" for n in sorted(set(names) - set(matches))]
    found += [f"unexpected artifact: {a}" for a in sorted(set(artifacts) - set(expected))]
    return found


def main(argv):
    if len(argv) != 2:
        sys.exit(__doc__)
    version = tomllib.loads((ROOT / "Cargo.toml").read_text(encoding="utf-8"))["workspace"]["package"]["version"]
    source, dist = Path(argv[0]), Path(argv[1])
    artifacts = {d.name: sorted(p.name for p in d.iterdir()) if d.is_dir() else []
                 for d in source.iterdir()}
    found = problems(artifacts, version)
    if found:
        sys.exit("release is incomplete: " + "; ".join(found))
    dist.mkdir()
    for artifact, names in artifacts.items():
        for name in names:
            shutil.copyfile(source / artifact / name, dist / name)
    print(f"release {version} is complete: {len(list(dist.iterdir()))} files")


if __name__ == "__main__":
    main(sys.argv[1:])
