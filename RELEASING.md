# Release checklist

1. Configure PyPI Trusted Publishing for both riemanndb and riemanndb-native
   with owner RiemannChow, project RiemannDB, workflow release.yml and
   environment pypi. Reserve both names, require environment approval and
   restrict v* tag creation to release maintainers.
2. Update the SDK, extras pins, Cargo manifest and lock, native metadata and
   changelog together. Review compatibility and release evidence. Run Release
   packages manually from main. Download distribution and check SHA256SUMS.
   Manual runs and PRs do not publish.
3. After all main checks pass and release approval, push a signed tag matching
   the version (for example v2.0.0). The workflow verifies ancestry and version,
   builds six wheels, attests them and publishes to PyPI and GitHub.
4. Verify installation from an empty environment with the exact version and
   native extra. If publication is interrupted, check file hashes before retrying
   the same workflow. Never replace published files. Yank broken releases,
   notify users and ship a new patch.

For pull request assembly only, a successful wheel workflow from the same
repository can supply artifacts when its commit is already in the base history
and the native tree, wheel workflow and smoke test match. All six distributions
are checked for names, versions and platform coverage. Tags and manual builds
always run the full platform matrix.
