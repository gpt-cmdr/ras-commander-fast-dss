# Vendored readers

`hdf5-reader` and `netcdf-reader` 0.13.1, from crates.io, with CLB's patches, published as the renamed forks `ras-commander-fast-dss-hdf5-reader` and `ras-commander-fast-dss-netcdf-reader` and used as path dependencies of `crates/dss-vortex` (see `docs/crates-io-and-self-hosted.md`). They are part of the NetCDF source in `crates/dss-vortex`.

| Crate | Version | crates.io SHA-256 of the `.crate` | Upstream |
|---|---|---|---|
| `hdf5-reader` | 0.13.1 | `f147d89399f49b290927d496a53a256abf472f31b4b8415cec8268aa6f23f0bd` | https://github.com/roteiro-gis/netcdf-rust |
| `netcdf-reader` | 0.13.1 | `d22ac7e58650cb7c6e9e499728b5d63b6e384d0173464e5e6ada58561907267a` | https://github.com/roteiro-gis/netcdf-rust |

**Licence.** Upstream's: `MIT OR Apache-2.0`, copyright 2026 Ian Norden. The published crates carry no licence file, so `LICENSE-MIT` and `LICENSE-APACHE` here are copied from the upstream repository at v0.9.3, the last tag in CLB's clone, and they are unchanged. CLB's changes are offered under the same terms. These files are modified: Apache-2.0 section 4(b) is met by [PATCHES.md](PATCHES.md), which lists each change and the files it touches, and each modified crate's commits in this repository's history.

**Not vendored.** `hdf5-core` and `netcdf-core` stay registry crates at 0.13.1, locked with checksums. Nothing here changes them.

**What differs from the tarball, beyond the patches.** `Cargo.toml.orig`, `Cargo.lock` and `.cargo_vcs_info.json` are not copied. The 0.13.1 tarball ships `hdf5-reader`'s `src/dataset.rs` and `src/fractal_heap.rs` with CRLF line endings; they are LF here, like every other file.

**0.12.1 to 0.13.1, verified against the tarballs** (all three are built from upstream commit `2ba2501be5115868cfefddb82907903104f4ba61`). `netcdf-reader`'s source is unchanged; only its manifest and README move to 0.13.1. `hdf5-reader` 0.13.0 changes only dependencies (`lru` 0.19, `lz4_flex` 0.14, minimum Rust 1.85). 0.13.1 adds refusals of malformed files (overlapping or revisited B-tree nodes through a byte-range set, `node_ranges.rs`, in place of the visited-address set; B-tree record and entry counts above what a node holds; storage smaller than its dataspace; invalid dataspaces) and fixes reads of fractal-heap direct blocks below a child indirect block. CLB's patches were re-applied by three-way merge; two hunks conflicted, both where upstream replaced the visited set (rows 3 of [PATCHES.md](PATCHES.md)). None of CLB's changes is in 0.13.1.

**Contact.** Nothing here has been sent upstream. Only the maintainer decides that.
