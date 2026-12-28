# WAL contention

Mac x86_64, CPython 3.12, native backend. Run `python -m benchmarks.concurrent_vectors`
in a new process. Four reader connections each issue 100 exact top-ten requests
while one writer appends 100 batches of eight 2D vectors. Each run checks integrity
and row count. One before run showed 310.46 ms read P95. Three after runs showed
19.43–19.50 ms (median 19.46 ms), with median batch write P95 37.48 ms.
These are short synthetic trials. Imports on unrelated databases can share a
lock stripe. Warm reads stay connection-local. WAL remains opt-in.
