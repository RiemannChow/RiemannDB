# Real input vectors

Install the matching native extension, NumPy and scikit-learn. Run
`OPENBLAS_NUM_THREADS=1 python -m benchmarks.real_vectors`. The sample capture
uses raw grayscale digits, the first 1,500 training rows and 200 held-out images
on macOS x86_64. Warm sequential ID reads include list conversion. Recall uses
cosine top-10 after normalization. Exact ties at the boundary can change hit counts.

For SIFT, GIST, GloVe, DEEP or exported image features, install h5py and supply
a trusted licensed local file with numeric train and test matrices via
`--hdf5 vectors.hdf5 --queries 200 --ef 128`. Plan RAM for both matrices, the
graph and eight score rows. L2 labels supplied by the dataset are ignored.
No dataset is downloaded or redistributed. Report input provenance and hardware
separately from clustered throughput. Only the digits capture is included.
