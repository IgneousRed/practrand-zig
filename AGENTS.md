# practrand-zig maintenance

Read [contributor guidance](doc/contributing.md), [testing](doc/testing.md), and
[compatibility departures](doc/departures-from-upstream.md) before changes.
Preserve the original PractRand 0.96 fixtures and numerical/input contracts;
never regenerate expected fixtures from this implementation. Upstream defect
discovery is not authorization to change compatibility or calibration policy.

## Build and checks

Use the locked Nix environment through `tool/dev`; Vulkan is an explicit optional
profile. Coordinate shared recipe upgrades with the `nix-deps` owner. The Zig
version is selected by `nix/environment.nix` and `flake.lock`, never the host.

Run `tool/pre-commit` before every commit. It runs the shared dependency check
and the full ReleaseFast suite, including fresh SFC16/32/64 runs through 4 GiB
in both result modes. `test-unit` is partial validation. Report unavailable
prerequisites or failures; do not skip reference comparisons.

Use `tool/zig_run.py` for run-specific local Zig caches and automatic cleanup.
Preserve the shared global cache. Acquire pristine upstream sources lazily through
`tool/acquire_reference.py` into `.local/vendor/PractRand`; never modify them.

## Design and integration

Keep ownership and computation boundaries documented in `doc/architecture.md`.
Internal relationship/state assertions belong only in test builds, not ordinary
executables (including Debug). Preserve runtime input validation and documented
numerical-error handling. Agree on preservation and recovery before changing
saved or active development-state semantics.

Remove completed topic worktrees and branches after integration into `main`,
once unique required work/evidence is preserved and no active consumer remains.

For Vulkan work, optimize the complete CPU/GPU workload including allocation,
transfer, dispatch, synchronization and merge costs. Prefer fewer decisions and
hardware-adaptive algorithms; distinguish measured effects from expectations.

## Destinations and release

Public: `IgneousRed/practrand-zig`. Independent private records:
`IgneousRed/practrand-zig-private`. Publish only classified `main` refs and public
release tags; never local evidence, scratch or application-owned refs.

`push` includes a release: increment root `VERSION` once, synchronize the CLI and
README version, verify, commit, tag `vVERSION`, push both repositories and publish
a GitHub Release. Follow [publication](doc/publication.md). No version bump or
publication is implied by a local `commit` request.
