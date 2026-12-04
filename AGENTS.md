# Instructions for coding agents

These rules apply to automated coding agents working in this repository. Contributors
should read `docs/releasing.md` and `CHANGELOG.md` as well.

## GitHub Actions runners

- **CLB self-hosted runners only.** `ci.yml`, `build.yml` and `release.yml` run on CLB's
  self-hosted Linux and Windows runners (`clb-ci-linux`, `clb-ci-windows`). There are no
  GitHub-hosted jobs and no macOS jobs (CLB has no macOS runner; 0.1.3 was the last release
  with prebuilt macOS wheels). Pull requests from forks do not run automatically on CLB
  runners.
- **Release builds are gated by GitHub Releases and protected environments.**
  - `release.yml` runs only when the maintainer publishes a GitHub Release. Nothing in it
    runs on a push, a tag push, a schedule, a dispatch or another workflow's completion.
  - Every wheel, sdist and PyPI publish job names `environment: pypi`. The crates publish job
    names `environment: crates-io` and is opt-in via `vars.PUBLISH_CRATES == 'true'`.
  - `build.yml` has no trigger of its own; only `release.yml` calls it.
- **Agents never start release jobs on their own.** Do not push, open or update a pull
  request, publish a release, dispatch, re-run or approve a run unless the maintainer has
  approved that specific run. A request to implement, test or commit something is not
  such an approval. Approval of one run does not cover retries or later runs.
- Do not add automatic hosted execution (push, tag, schedule or workflow chaining) to the
  release path, and do not loosen the environment gate.

## Releases

- Release notes are written by hand in the GitHub Release. Do not generate them
  automatically, and do not put `@`-mentions in them.
- Publish only the artifacts the release workflow builds; never upload locally built wheels.
- A release wheel must not contain fault-injection entry points. `tests/smoke_wheel.py` and
  `tests/python/test_release_surface.py` check this; keep both.
