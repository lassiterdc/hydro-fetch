# Cluster image
<!-- passage: cluster-image
system: packaging-and-release
relies: [script:scripts/build_image.py]
-->

A cluster runs the package from an Apptainer image, which is one file. No release carries such a file.
You build it from a commit and copy it to the cluster.

## Build
<!-- passage: build-the-image
system: packaging-and-release
relies: [script:scripts/build_image.py]
-->

You need `git`, `uv` and Docker. Apptainer does not have to be installed. Run the command at the top
of a [checkout](installation.md#set-up-a-checkout-for-development):

```bash
python3 scripts/build_image.py --commit HEAD --output ~/images
```

`--commit` takes a commit, a tag or a branch of your checkout. The commit is cloned anew, so changes
that are not committed are left out. A commit that is unknown or has no `container/Dockerfile` is
refused.

The folder receives `hydro-fetch-{version}.sif` and a file of the same name ending in `.sha256`. The
command prints the same digest. The image file appears only when the whole build has passed.

## What the image holds
<!-- passage: what-the-image-holds
system: packaging-and-release
relies: [file:container/Dockerfile, script:scripts/build_image.py]
-->

- Python 3.13 on a slim base image named by its digest.
- The libraries in the versions of `uv.lock`, installed with their checksums.
- The wheel built from the named commit.
- `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS`, `NUMEXPR_NUM_THREADS` and
  `BLOSC_NTHREADS` set to 1, `PROJ_NETWORK=OFF` and `PYTHONHASHSEED=0`.
- `/opt/hydro-fetch/uv.lock`, and labels with the commit and the version.

## Run
<!-- passage: run-in-the-image
system: packaging-and-release
relies: [file:container/Dockerfile]
-->

Copy the file to the cluster, here under the name `hydro-fetch.sif`, and run a command in it:

<!-- by-hand: version-in-the-image, needs: cluster -->
```bash
apptainer exec hydro-fetch.sif python -c "import hydro_fetch; print(hydro_fetch.__version__)"
```

A variable that is already set on the host, for example `OMP_NUM_THREADS` set by a batch system, does
not replace the value in the image. To give one step another value, pass it with
`--env OMP_NUM_THREADS=4`.

## Name the image in a run
<!-- passage: name-the-image
system: packaging-and-release
needs: [estate]
relies: [machine-file:run.image, script:scripts/build_image.py]
-->

A run is one execution of a project on a machine, made of steps. The
[machine file](reference/machine-file.md) names the image that every step of a run on a cluster uses,
as `run.image`: the absolute path of the image file. The package
[cannot run your project on a cluster yet](limits.md#run-on-a-cluster).

The digest of an image is the SHA-256 of its file. Inside a running image, Apptainer gives the path of
the file in the variable `APPTAINER_CONTAINER`, so a step can compute the digest of the image it runs in:

<!-- by-hand: digest-of-the-image, needs: cluster -->
```bash
sha256sum "$APPTAINER_CONTAINER"
```

Two builds of one commit give two files with two digests. Build once and copy that file; do not build it
again on the cluster. To add to the package, see [Extending Hydro Fetch](extending.md).
