"""Release platforms: the completeness gate, the macOS wheel check and the runner policy."""
import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
pytestmark = pytest.mark.skipif(sys.version_info < (3, 11), reason="the release scripts use tomllib (CI Python 3.13)")


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


STEM = "ras_commander_fast_dss-1.2.3"
COMPLETE = {
    "dist-source": [f"{STEM}.tar.gz"],
    "dist-windows-x86_64": [f"{STEM}-cp310-abi3-win_amd64.whl"],
    "dist-manylinux-x86_64": [f"{STEM}-cp310-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"],
    "dist-manylinux-aarch64": [f"{STEM}-cp310-abi3-manylinux_2_17_aarch64.manylinux2014_aarch64.whl"],
    "dist-musllinux-x86_64": [f"{STEM}-cp310-abi3-musllinux_1_2_x86_64.whl"],
    "dist-musllinux-aarch64": [f"{STEM}-cp310-abi3-musllinux_1_2_aarch64.whl"],
    "dist-macos-arm64": [f"{STEM}-cp310-abi3-macosx_11_0_arm64.whl"],
    "dist-macos-x86_64": [f"{STEM}-cp310-abi3-macosx_10_12_x86_64.whl"],
}
MACOS = [name for name, files in COMPLETE.items() if "macosx" in files[0]]


def test_complete_release_passes():
    assert load("check_release_dist").problems(COMPLETE, "1.2.3") == []


@pytest.mark.parametrize("missing", COMPLETE)
def test_release_without_any_one_platform_is_refused(missing):
    found = load("check_release_dist").problems(
        {name: files for name, files in COMPLETE.items() if name != missing}, "1.2.3")
    assert len(found) == 1 and "found 0" in found[0]


@pytest.mark.parametrize("hosted", MACOS)
def test_a_hosted_macos_job_cannot_supply_another_platforms_file(hosted):
    """Neither beside its own wheel nor in place of the file the CLB job built."""
    mod = load("check_release_dist")
    for other in set(COMPLETE) - {hosted}:
        extra = {**COMPLETE, hosted: COMPLETE[hosted] + COMPLETE[other]}
        assert any(f"unexpected file in {hosted}" in p for p in mod.problems(extra, "1.2.3"))
        moved = {**extra, other: []}
        assert any("found 0" in p for p in mod.problems(moved, "1.2.3"))
    assert mod.problems({**COMPLETE, "dist-extra": []}, "1.2.3") == ["unexpected artifact: dist-extra"]


def test_the_gate_names_the_artifacts_build_yml_uploads():
    mod = load("check_release_dist")
    text = (WORKFLOWS / "build.yml").read_text(encoding="utf-8")
    assert "name: dist-${{ matrix.platform }}" in text
    assert {f"dist-{p}" for p in re.findall(r"platform:\s*(\S+)", text)} == set(mod.ARTIFACTS.values())


def test_files_reach_dist_only_after_the_check(tmp_path, monkeypatch):
    mod = load("check_release_dist")
    (tmp_path / "Cargo.toml").write_text('[workspace.package]\nversion = "1.2.3"\n', encoding="utf-8")
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    artifacts, dist = tmp_path / "artifacts", tmp_path / "dist"
    for name, files in COMPLETE.items():
        (artifacts / name).mkdir(parents=True)
        for file in files:
            (artifacts / name / file).write_text(name, encoding="utf-8")
    stray = artifacts / MACOS[0] / COMPLETE["dist-source"][0]
    stray.write_text("other", encoding="utf-8")
    with pytest.raises(SystemExit, match="unexpected file"):
        mod.main([str(artifacts), str(dist)])
    assert not dist.exists()
    stray.unlink()
    mod.main([str(artifacts), str(dist)])
    assert {p.name: p.read_text(encoding="utf-8") for p in dist.iterdir()} == {
        files[0]: name for name, files in COMPLETE.items()}


def test_a_duplicate_does_not_hide_a_missing_platform():
    """The file count alone (the earlier gate) would accept this."""
    arm = next(name for name, files in COMPLETE.items() if "macosx_11_0" in files[0])
    found = load("check_release_dist").problems(
        {**COMPLETE, arm: [f"{STEM}-cp310-abi3-win32.whl"]}, "1.2.3")
    assert any("macOS arm64" in p for p in found) and any("win32" in p for p in found)


def test_other_version_is_refused():
    assert load("check_release_dist").problems(COMPLETE, "1.2.4")


OTOOL = """Load command 3
          cmd LC_ID_DYLIB
         name @rpath/lib_native.dylib (offset 24)
Load command 8
      cmd LC_BUILD_VERSION
    minos 11.0
      sdk 15.5
  version 1167.5
Load command 11
          cmd LC_LOAD_DYLIB
         name {lib} (offset 24)
"""


def test_macos_wheel_check():
    mod = load("check_macos_wheel")
    wheel = "x-1-cp310-abi3-macosx_11_0_arm64.whl"
    libs, minimum = mod.load_commands(OTOOL.format(lib="/usr/lib/libSystem.B.dylib"))
    assert (libs, minimum) == (["/usr/lib/libSystem.B.dylib"], (11, 0))
    assert mod.problems("arm64", wheel, ["arm64"], libs, minimum) == []
    assert mod.problems("arm64", wheel, ["x86_64", "arm64"], libs, minimum)
    assert mod.problems("arm64", wheel, ["arm64"], libs, (15, 0))
    assert mod.problems("x86_64", wheel, ["x86_64"], libs, (10, 12))
    libs, _ = mod.load_commands(OTOOL.format(lib="/opt/homebrew/lib/libzstd.1.dylib"))
    assert mod.problems("arm64", wheel, ["arm64"], libs, minimum) == ["links /opt/homebrew/lib/libzstd.1.dylib"]


def runners():
    """Each declared runner. A label list on the following lines gives "", which no test accepts."""
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for line in path.read_text(encoding="utf-8").splitlines():
            match = re.match(r"\s*(?:- )?(?:runs-on|runner):\s*(.*?)\s*(?:#.*)?$", line)
            if match and match.group(1) != "${{ matrix.runner }}":
                yield path.name, match.group(1)


def test_every_job_uses_a_standard_github_hosted_runner():
    """Standard GitHub-hosted labels only: no self-hosted runner and no larger (billed) runner."""
    used = set(runners())
    assert {label for _, label in used} == {
        "ubuntu-latest", "windows-latest", "macos-15", "macos-15-intel"}
    assert not [pair for pair in used if pair[0] == "release.yml" and "macos" in pair[1]]


@pytest.mark.parametrize("workflow", ["ci.yml", "build.yml"])
def test_both_macos_architectures_are_built(workflow):
    used = {label for name, label in runners() if name == workflow}
    assert {"macos-15", "macos-15-intel"} <= used


def test_publish_checks_completeness_before_it_attaches_or_uploads():
    text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    gate = text.index("scripts/check_release_dist.py artifacts dist")
    assert gate < text.index("scripts/release_assets.py attach")
    assert gate < text.index("-m twine upload")
