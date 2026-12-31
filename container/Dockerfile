# The image in which steps run on a cluster. `scripts/build_image.py` builds it for one commit and
# turns it into an Apptainer file. The build context it prepares holds the wheel of that commit,
# `uv.lock`, and `requirements.txt` with the locked versions and their checksums.
FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

ARG COMMIT
ARG VERSION
LABEL org.opencontainers.image.revision="$COMMIT" \
      org.opencontainers.image.version="$VERSION"

# One thread for each library: whoever starts the steps decides how many run side by side.
# PROJ_NETWORK: no grid is fetched while a step runs, so a result does not depend on the network.
ENV OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    NUMEXPR_NUM_THREADS=1 \
    BLOSC_NTHREADS=1 \
    PROJ_NETWORK=OFF \
    PYTHONHASHSEED=0

RUN --mount=type=bind,target=/context \
    pip install --no-cache-dir --require-hashes --requirement /context/requirements.txt \
    && pip install --no-cache-dir --no-deps /context/*.whl \
    && pip check

# The versions above, for the record of a run.
COPY uv.lock /opt/hydro-fetch/uv.lock
