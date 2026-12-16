# Publication

Maintained implementation, fixtures, portable guidance and `AGENTS.md` are public.
No companion checkout is required for building or verifying this repository.
Local environments, captures and scratch must stay outside publication.

Before a public commit and publication, review the diff and run:

```sh
./tool/pre-commit
./tool/check-publication --staged
# After committing:
./tool/check-publication --revision HEAD
```

The standalone checker inspects the selected Git tree for
reserved paths, required metadata, unsafe links and recognizable secret markers.
It is an accidental-disclosure guard, not proof that all secrets are absent or
that historical content was erased. Review outgoing ancestry and use explicit
ref allowlists, never mirror-push or publish recovery/application refs.

This project releases source only. Increment `VERSION`, the CLI version and the
README together. Before the release commit, run both `./tool/check-deps` and
`./tool/pre-commit` on the release tree, including all six fresh 4 GiB comparisons.
Create an annotated `vVERSION` tag at verified `main`, push
`refs/heads/main` and that exact tag to `IgneousRed/practrand-zig`, then create its
GitHub Release. Verify the separately configured approved companion remote
remains private before pushing its reviewed `main`. Do not upload local evidence or scratch.

A lower-visibility reclassification also requires reviewing and sanitizing old
published refs after preserving needed material at its approved visibility.
Resolve impacts on releases, archives and pinned consumers before replacing
remote history. Local application-owned history is not a publication input.
Report host caches, forks and clones as limits, not verified erasure.
