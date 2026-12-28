# Plan: crates.io names, publishable readers, self-hosted releases

Status: implemented for the 0.2.0 release. From 0.3.0, macOS wheels are built and tested on
GitHub-hosted macOS runners again; the statements about macOS below describe 0.2.0 only. After 0.3.0, every
job moved to GitHub-hosted runners; the self-hosted section below is history. See
[Release procedure](releasing.md) for the current process.

## Crate names

| Directory | Package (was) | Package (now) | Library name | crates.io |
|---|---|---|---|---|
| `crates/dss-core` | `dss-core` | `ras-commander-fast-dss-core` | `dss_core` (unchanged) | published |
| `crates/dss-vortex` | `dss-vortex` | `ras-commander-fast-dss-vortex` | `dss_vortex` (unchanged) | published |
| `crates/dss-py` | `dss-py` | `ras-commander-fast-dss-py` | `_native` (unchanged) | not published: the wheel is its distribution |
| `crates/dss-wasm` | `dss-wasm` | `ras-commander-fast-dss-wasm` | `dss_wasm` (unchanged) | not published |
| `vendor/hdf5-reader` | `hdf5-reader` (via `[patch.crates-io]`) | `ras-commander-fast-dss-hdf5-reader` 0.13.1 | `hdf5_reader` (unchanged) | published |
| `vendor/netcdf-reader` | `netcdf-reader` (via `[patch.crates-io]`) | `ras-commander-fast-dss-netcdf-reader` 0.13.1 | `netcdf_reader` (unchanged) | published |

The library names do not change, so no Rust source changes: `use dss_core::...` and
`use hdf5_reader::...` keep working. Directory names do not change either.

The workspace no longer sets `publish = false`. The `-py` and `-wasm` crates set it in their
own manifests.

## Patched readers

Before 0.2.0 the patched readers were applied with `[patch.crates-io]` in the root
`Cargo.toml`. That section applies only inside this workspace: a crates.io user of
`ras-commander-fast-dss-vortex` would have silently built against unpatched upstream
`hdf5-reader` and `netcdf-reader` and lost the resource-limit hardening in
`vendor/PATCHES.md`. The workspace has no `[patch.crates-io]` now.

**Chosen now:** publish the two vendored readers as renamed forks:
- `ras-commander-fast-dss-hdf5-reader` and `ras-commander-fast-dss-netcdf-reader`, version 0.13.1, matching the upstream base.
- They keep upstream's `MIT OR Apache-2.0` licence, its licence files and a repository link back to it.
- They are path dependencies with an exact `=0.13.1` version, outside the workspace members (`exclude`), so their own dev-dependencies (which build C) stay out of this lock file.
- `build_time_code.rs` asserts that there is no `[patch.crates-io]` and that each fork keeps its licence, its version and its library name.

**Later (preferred):** upstream the ten changes to `roteiro-gis/netcdf-rust` (CLB has a fork,
`gpt-cmdr/netcdf-rust`). Once an upstream release carries them, return to the upstream crates
and yank nothing; the forks simply stop receiving versions.

Fork versions track the upstream base (0.13.1; 0.12.1 before it). A CLB-only fix to a fork takes the next patch
version of the fork crate and is recorded in `vendor/PATCHES.md`.

## Self-hosted runners only

- `ci.yml`, `build.yml` and `release.yml` run only on CLB runners (`clb-ci-linux`,
  `clb-ci-windows`). No job uses a GitHub-hosted runner. Fork pull requests do not run.
- The CLB Linux runner has no Docker and no `gh` CLI:
  - Linux wheels (x86_64 and aarch64, glibc 2.17 and musl 1.2) are cross-linked with zig.
  - `scripts/release_assets.py` talks to the GitHub REST API.
  - PyPI uploads use `twine` with the `pypi` environment's `PYPI_API_TOKEN`.
- **Release coverage changes:**
  - **No macOS wheels after 0.1.3**, because CLB has no macOS runner.
  - The Windows x86_64 and Linux x86_64 glibc wheels are installed and smoke-tested.
  - The three Linux wheels the runner cannot execute (aarch64 glibc, x86_64 musl and aarch64 musl) are checked with an ELF check (`scripts/check_linux_wheel_tags.py`) only. Before this change they were smoke-tested in Alpine containers or on arm runners.
- crates.io publishing is opt-in. It needs:
  - the repository variable `PUBLISH_CRATES` set to `true`;
  - a `crates-io` environment holding `CARGO_REGISTRY_TOKEN`.

  The publish order is: the hdf5 reader fork, the netcdf reader fork, then core, then vortex.

## Needed the maintainer before the first crates.io release (done for 0.2.0)

1. Register CLB runners for `gpt-cmdr/ras-commander-fast-dss` in the Slurm CI keeper pools. Today the repository has none, so CI queues.
2. Create the `crates-io` environment with a crates.io token scoped to the four crate names. Add a required reviewer.
3. Mirror these renames into the private development repository (`dss-commander-rust`), or record them as post-extraction changes in `MIGRATION.json` (this pull request does the latter).
4. Confirm the experimental version (`0.2.0`) and the CHANGELOG entry, then bump `Cargo.toml` and `pyproject.toml` together.
5. In ras-commander, the `ras-commander-fast-dss` optional extra installs on macOS today. After 0.2.0, macOS users build from the sdist (Rust required); note this in the release notes.
