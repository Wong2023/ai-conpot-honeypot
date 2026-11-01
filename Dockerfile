# Stage 1: Build stage
FROM python:3.14 AS conpot-builder

# Install required dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    git \
    libffi-dev \
    libssl-dev \
    && rm -rf /var/lib/apt/lists/*

# Set working directory
WORKDIR /opt/conpot

# Dependency layers remain reusable while protocol adapters change.
COPY pyproject.toml uv.lock README.md ./
COPY conpot/__init__.py ./conpot/__init__.py

# Export the frozen lock, including immutable upstream VCS dependency pins.
RUN pip3 install --no-cache-dir uv==0.12.21 \
    && uv export --locked --no-dev --no-emit-project --format requirements-txt --output-file /tmp/requirements.txt >/dev/null \
    && uv pip install --system --no-cache -r /tmp/requirements.txt

COPY . .
RUN uv pip install --system --no-cache --no-deps .

# Stage 2: Runtime stage
FROM python:3.14-slim AS runtime

# Install runtime dependencies
RUN apt-get update && apt-get install -y \
    libffi-dev \
    libssl-dev \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user
RUN adduser --disabled-password --gecos "" conpot

# Create required directories and set permissions
RUN mkdir -p /data /var/log/conpot \
    && mkdir -p /usr/local/lib/python3.14/site-packages/conpot/tests/data/data_temp_fs/ftp \
    && mkdir -p /usr/local/lib/python3.14/site-packages/conpot/tests/data/data_temp_fs/tftp \
    && chown -R conpot:conpot /data /var/log/conpot \
    && chown -R conpot:conpot /usr/local/lib/python3.14/site-packages/conpot/tests/data

# Set working directory and copy dependencies from build stage
WORKDIR /home/conpot
COPY --from=conpot-builder /usr/local/lib/python3.14/ /usr/local/lib/python3.14/
COPY --from=conpot-builder /usr/local/bin/ /usr/local/bin/

# --- Hack to strip Windows proxy env duplicates at startup (runs as root) ---
RUN echo "import os; [os.environ.pop(k, None) for k in ['http_proxy', 'https_proxy', 'all_proxy', 'no_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY']]" > /usr/local/lib/python3.14/site-packages/sitecustomize.py

# Set permissions for non-root user
RUN chown -R conpot:conpot /home/conpot

# Switch to non-root user
USER conpot
ENV PATH=$PATH:/home/conpot/.local/bin
ENV USER=conpot

# Set the default command
LABEL org.opencontainers.image.version="1.0.0" \
      io.aiconpot.process-contract="2" \
      io.aiconpot.framework.ref="c9245e6cb0fe7166298068dc983f273ad282f0de" \
      org.conpot.upstream-revision="c9245e6cb0fe7166298068dc983f273ad282f0de" \
      org.conpot.framework-version="1.0.0"
ENTRYPOINT ["conpot"]
CMD ["--template", "default", "--logfile", "/var/log/conpot/conpot.log", "-f", "--temp_dir", "/tmp"]

# Isolated regression runner; not the deployed runtime.
FROM conpot-builder AS validation
RUN apt-get update && apt-get install -y --no-install-recommends ipmitool ruby \
    && rm -rf /var/lib/apt/lists/* \
    && uv export --locked --group dev --no-emit-project --format requirements-txt --output-file /tmp/test-requirements.txt >/dev/null \
    && uv pip install --system --no-cache -r /tmp/test-requirements.txt
ENTRYPOINT ["python"]

FROM runtime AS production
