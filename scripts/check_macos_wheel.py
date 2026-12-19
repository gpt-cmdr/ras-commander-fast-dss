"""Check that a macOS wheel fits its platform tag and links only system libraries.

    python scripts/check_macos_wheel.py <arm64|x86_64> <wheel>     (on macOS; uses lipo and otool)

The extension module must hold the stated architecture only, need no newer macOS than the
wheel's tag says, and load nothing outside ``/usr/lib`` and ``/System/Library``.
"""
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

TAGS = {"arm64": (11, 0), "x86_64": (10, 12)}
LOADS = {"LC_LOAD_DYLIB", "LC_LOAD_WEAK_DYLIB", "LC_REEXPORT_DYLIB", "LC_LAZY_LOAD_DYLIB",
         "LC_LOAD_UPWARD_DYLIB"}


def load_commands(text):
    """``(libraries loaded, minimum macOS)`` from ``otool -l`` output.

    The module's own install name (``LC_ID_DYLIB``) is not a dependency and is left out.
    """
    libs, minimum, cmd = [], None, None
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        if parts[0] == "cmd":
            cmd = parts[1]
        elif parts[0] == "name" and cmd in LOADS:
            libs.append(parts[1])
        elif (cmd, parts[0]) in {("LC_BUILD_VERSION", "minos"), ("LC_VERSION_MIN_MACOSX", "version")}:
            minimum = tuple(int(p) for p in parts[1].split(".")[:2])
    return libs, minimum


def problems(arch, wheel_name, archs, libs, minimum):
    want = TAGS[arch]
    found = []
    if not wheel_name.endswith(f"-macosx_{want[0]}_{want[1]}_{arch}.whl"):
        found.append(f"platform tag is not macosx_{want[0]}_{want[1]}_{arch}")
    if archs != [arch]:
        found.append(f"architectures {archs}, expected only {arch}")
    if minimum is None or minimum > want:
        found.append(f"minimum macOS {minimum}, tag allows {want}")
    if not libs:
        found.append("no load commands found")
    found += [f"links {lib}" for lib in libs if not re.match(r"/usr/lib/|/System/Library/", lib)]
    return found


def main(argv):
    if len(argv) != 2 or argv[0] not in TAGS:
        sys.exit(__doc__)
    arch, wheel = argv[0], Path(argv[1])
    failed, modules = [], 0
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(wheel) as z:
        for name in z.namelist():
            if not name.endswith((".so", ".dylib")):
                continue
            modules += 1
            path = z.extract(name, tmp)
            archs = subprocess.run(["lipo", "-archs", path], check=True, capture_output=True, text=True).stdout.split()
            otool = subprocess.run(["otool", "-l", path], check=True, capture_output=True, text=True).stdout
            libs, minimum = load_commands(otool)
            print(f"{name}: {archs}, minimum macOS {minimum}, loads {libs}")
            failed += [f"{name}: {p}" for p in problems(arch, wheel.name, archs, libs, minimum)]
    if not modules:
        failed.append("no extension module in the wheel")
    if failed:
        sys.exit(f"{wheel.name}: " + "; ".join(failed))


if __name__ == "__main__":
    main(sys.argv[1:])
