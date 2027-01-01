# Release procedure

The Python distribution `ras-commander-fast-dss` is the release artifact. Its version is in
`pyproject.toml` (`project.version`) and in the workspace `Cargo.toml`
(`workspace.package.version`); the two must be equal. The crates
`ras-commander-fast-dss-core` and `-vortex`, and the patched reader forks
`ras-commander-fast-dss-hdf5-reader` and `-netcdf-reader`, can also go to crates.io
(opt-in, below); the `-py` and `-wasm` crates are not published. See
[crates.io names and self-hosted releases](crates-io-and-self-hosted.md).

1. Update both versions and `CHANGELOG.md`.
2. If `Cargo.lock` changed, run `python scripts/dependency_notices.py` and
   `python scripts/third_party_licenses.py`.
3. Run `python scripts/verify_sources.py --write` for intentional distribution changes, then
   `python scripts/verify_sources.py` and `python scripts/dependency_notices.py --check`.
4. Run `cargo fmt --check`, `cargo clippy --locked --all-targets -- -D warnings` and
   `cargo test --locked`, then merge the reviewed pull request with CI green.
5. Write the release notes by hand (no `@`-mentions, no generated notes), then create the
   GitHub Release for the tag `vX.Y.Z` on the merged main commit, first as a draft and then
   published. Publishing it is the only trigger of `release.yml`: a push, a tag push or a
   dispatch starts nothing in it.
6. Every job of `release.yml` and of the `build.yml` it calls runs on a GitHub-hosted runner.
   Every job is attached to an environment: `pypi`, `signing` for the Windows wheel, or
   `crates-io` for the crates. `pypi` and `signing` allow only `v*` tags. None of them has a
   required reviewer, so publishing the GitHub Release is the approval: the jobs below then run
   without asking again, uploads to PyPI and crates.io included. Check the draft before you publish it.
   - **Builds:** the wheels (Windows x86_64; manylinux and musllinux, x86_64 and aarch64,
     cross-linked with zig; macOS arm64 and x86_64) and the sdist. Each job first checks the tag against
     `Cargo.toml` and `pyproject.toml` (`scripts/check_release_tag.py`). The Windows and
     Linux x86_64 glibc wheels and the sdist are installed and smoke-tested, the Windows wheel after
     its extension module is signed as CLB Engineering Corporation (Azure trusts the `signing`
     environment to do it); the other Linux wheels are checked with an ELF check (`scripts/check_linux_wheel_tags.py`). Each macOS
     wheel is built on its own architecture (`macos-15`, `macos-15-intel`), checked against its
     platform tag (`scripts/check_macos_wheel.py`), and run through the Python suite. The README states the dependency (numpy) and tested-OS caveats;
     keep them current.
   - **Publish:** once every build passed, one job checks that `dist/` holds exactly one wheel
     per supported platform and the sdist (`scripts/check_release_dist.py`; a missing platform
     fails the release before anything is published), attaches the artifacts and `SHA256SUMS` to
     the published release through the GitHub REST API and, when the repository variable
     `PUBLISH_PYPI` is `true`, uploads them to PyPI with `twine` and the environment secret
     `PYPI_API_TOKEN`. No token belongs in files, logs or history.
   - **Crates:** when `PUBLISH_CRATES` is `true`, the `crates` job publishes the reader forks,
     then the core and vortex crates, skipping versions already on crates.io.
7. Routine CI (`ci.yml`) runs on GitHub-hosted Linux, Windows and macOS (arm64 and x86_64)
   runners. If a release job fails, fix the cause
   and re-run only that job, which starts without asking; never rebuild or upload an
   artifact outside the workflow. The publish job is safe to re-run
   (`scripts/release_assets.py`):
   - Release assets already attached with the same bytes are kept; missing ones are
     uploaded. An asset is never replaced: one with other bytes, an incomplete upload, or a
     file this run did not build fails the job before anything is uploaded. To recover,
     delete that asset from the release by hand and re-run the job.
   - Re-run **only the publish job** of the same workflow run, so it uses the same build
     artifacts. Re-running the build jobs can produce wheels whose bytes differ from the
     attached ones, and the publish job then refuses them.
   - To publish to PyPI after a run with `PUBLISH_PYPI` unset, set it to `true` and re-run
     the publish job. Files already on PyPI for the version must be byte-identical to the
     build; the upload skips them and adds the rest, and a final check requires every
     distribution on PyPI with the same SHA-256.
   - Both PyPI checks cover exactly the wheels and sdist listed in `SHA256SUMS`, each still
     matching its listed digest. Any other file in `dist/` fails the check before anything
     is uploaded.
8. Verify the published wheels install on Windows, Linux and macOS.

Do not retag a published version or skip a failed artifact.
