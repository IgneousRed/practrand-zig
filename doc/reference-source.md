# Official PractRand reference source

The public acquisition declaration is [nix/practrand.json](../nix/practrand.json).
It pins PractRand **0.96** by Chris Doty-Humphrey (orz):

1. Archive: `PractRand_0.96.zip`.
2. URL: <https://downloads.sourceforge.net/project/pracrand/PractRand_0.96.zip>.
3. Archive SHA-256: `e4caf7fda98b2c597bbda3b576753cf5a0f6047aab837c82be370ab798a672e1`.
4. Normalized source NAR: `sha256-QzW59QGHIM2G08Ne+WuESxJtglEPdRTGb4YBcAW2vgY=`.
5. Licence: [unchanged PractRand licence](../LICENSES/PractRand.txt).

Run `./tool/dev python3 -B tool/acquire_reference.py` to print the verified
source root. References below `.local/vendor/PractRand/` in historical
records and source citations are relative to that root on Apple Silicon.
Both providers preserve all 136 official files without patching the originals.

On Apple Silicon the [native launcher](testing.md#native-cpu) verifies the
source tree in the user pool against its pinned manifest. No checkout link
or Nix store is used. Setup retains the original ZIP for offline recovery.

On Linux the [Nix recipe](../nix/practrand.nix) verifies the archive and
complete output. It omits empty Visual C build directories. The acquisition
helper lazily registers `.local/vendor/PractRand` and `.local/vendor/PractRand.zip`
as persistent roots. An unexpected target is rejected, not replaced.

Mutable diagnostic copies, objects and executables belong in `.work`. The
reference builder copies compiler inputs before building; capture instrumentation
changes only its isolated copy. The native generator adapter includes unchanged
official RNG implementations and defines approved local remedies separately.

Existing expected fixtures and their provenance remain tracked under `test/`.
Historical provenance keys beginning `vendor/PractRand/` describe the capture's
original path; resolve that prefix to the printed source root when inspecting the
same pinned bytes now. Acquisition does not regenerate or rewrite expectations.
A different upstream release requires a separate explicit compatibility decision.
