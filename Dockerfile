# Multi-stage Dockerfile to build the Chadwick (Retrosheet) parsers
# Builder stage: compile chadwick (cwtools) from source
# Final stage: Python runtime with parsers installed in /usr/local

ARG UBUNTU_VERSION=22.04
FROM ubuntu:${UBUNTU_VERSION} AS builder
ENV DEBIAN_FRONTEND=noninteractive

# Install build dependencies
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
    build-essential \
    git \
    wget \
    ca-certificates \
    autoconf \
    automake \
    libtool \
    pkg-config \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt

# Clone Chadwick source. We use a shallow clone to keep image small; at build
# time you may set CHADWICK_REPO or modify to fetch a specific tag/release.
ARG CHADWICK_REPO=https://github.com/chadwickbureau/chadwick.git
RUN git clone --depth 1 ${CHADWICK_REPO} chadwick

WORKDIR /opt/chadwick

# Some repos require autoreconf; run it if present, otherwise proceed to
# configure. The project supports the usual ./configure && make && make install
RUN autoreconf -fi || true
RUN ./configure --prefix=/usr/local
RUN make -j$(nproc)
RUN make install

# Final stage: Python runtime containing the compiled parsers
FROM python:3.11-slim

# Minimal runtime deps (libstdc++ in case a compiled binary needs it)
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

# Copy binaries and libraries from builder
COPY --from=builder /usr/local/bin /usr/local/bin
COPY --from=builder /usr/local/lib /usr/local/lib

# Ensure dynamic linker cache is updated so shared libs in /usr/local/lib are found
RUN ldconfig || true

# Add /usr/local/bin to PATH (it's usually already present) and set LD_LIBRARY_PATH
ENV PATH="/usr/local/bin:${PATH}"
ENV LD_LIBRARY_PATH="/usr/local/lib:${LD_LIBRARY_PATH}"

# Workdir for Python stage
WORKDIR /workspace

# Copy repository code into the image so scripts can be executed without mounting
# into the container. This also makes the image usable standalone.
COPY . /workspace

# Install Python dependencies if a requirements.txt is present
RUN if [ -f /workspace/requirements.txt ]; then \
    pip install --no-cache-dir -r /workspace/requirements.txt; \
    fi

# Default working directory for running the download/wrangle scripts
WORKDIR /workspace/download_scripts

# By default, drop into a shell. docker-compose will override the command to run downloads.
CMD ["bash"]
