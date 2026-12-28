# Version and compatibility policy

RiemannDB uses MAJOR.MINOR.PATCH. In 2.x, patches fix defects, minor versions
may add optional APIs, and removing a documented Python call, changing its
default semantics or dropping a supported interpreter requires a major release.
Deprecations get a warning, a migration example and at least one minor release
before removal. Private names, examples and benchmark tools are outside this API.
Release candidates are trial builds. Pin matching core and native versions.

| Component | Contract |
| --- | --- |
| Python | CPython 3.10+, SQLite FTS5 and R*Tree |
| Native | Optional ABI3 extension, use the exact SDK version |
| Database | Format 7, independent of package versions |
| ROS 2 | Humble and Jazzy recorder CI, hardware validation separate |
| Encryption | Optional SQLCipher driver, check availability per target |

Stop writers and copy the closed database before migration. Use
`riemanndb-admin upgrade old.db new.db`, then `riemanndb-admin check new.db`.
Verify retrieval, pending transfers and peer identities before switching.
Downgrades are unsupported. Restore the untouched original before admitting
new writes or explicitly reconcile post-cutover events. Never open an upgraded
file with an older SDK. Test v1 and v2 public signatures with
`python -m unittest tests.test_contract tests.test_versions`.
