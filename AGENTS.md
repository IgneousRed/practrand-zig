# practrand-zig maintenance

- Read [contributor guidance](doc/contributing.md), [testing](doc/testing.md) and [compatibility departures](doc/departures-from-upstream.md) before changes.
- Preserve the original PractRand 0.96 fixtures and numerical and input contracts, since upstream defects do not authorize calibration changes.

## Build and checks

- Use [native setup](doc/testing.md#native-cpu) on Apple Silicon, the locked Nix workflow on Linux, and `tool/dev` for reference captures and retained jobs, setting up optional Vulkan separately and never rebinding a retained environment.
- Use the [publication hooks](doc/publication.md), running only uncovered checks manually, and use `tool/check-deps` for online checks.
- Follow [checks by impact](doc/testing.md#choose-checks-by-impact), using `test-reports` for presentation-only changes and running `tool/pre-commit` for possible changes to generators, reference inputs, comparisons or computed results and for every release.
- Use `tool/zig_run.py` for run-specific local Zig caches and automatic cleanup while preserving the shared global cache, and use `tool/acquire_reference.py` to locate verified upstream sources.

## Design and integration

- Keep ownership and computation boundaries documented in `doc/architecture.md`.
- Keep internal relationship and state assertions in test builds only (not ordinary executables, including Debug), preserving runtime input validation and documented numerical-error handling.
- Agree on preservation and recovery before changing saved or active development-state semantics.
- For Vulkan work, optimize the complete CPU and GPU workload (allocation, transfer, dispatch, synchronization and merge costs), preferring fewer decisions and hardware-adaptive algorithms while distinguishing measured effects from expectations.

## Destinations and release

- Public destination: `IgneousRed/practrand-zig`, using only the separately configured approved companion remote for private records and publishing only classified `main` refs and public release tags (never application-owned refs).
- `push` includes a release following [publication](doc/publication.md), synchronizing the CLI and README versions with `VERSION` and tagging `vVERSION`.
