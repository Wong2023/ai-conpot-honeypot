# Stage 1: Build stage
FROM python:3.12 AS conpot-builder

# Install required dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    libffi-dev \
    libssl-dev \
    && rm -rf /var/lib/apt/lists/*

# Set working directory
WORKDIR /opt/conpot

# Copy the source code to the container
COPY . .

# pyfilesystem2 still imports pkg_resources; keep its compatibility shim.
RUN pip3 install --no-cache-dir uv==0.12.21 \
    && uv export --locked --no-dev --no-emit-project --format requirements-txt --output-file /tmp/requirements.txt >/dev/null \
    && uv pip install --system --no-cache --require-hashes -r /tmp/requirements.txt \
    && uv pip install --system --no-cache --no-deps .

# Stage 2: Runtime stage
FROM python:3.12-slim

# Install runtime dependencies
RUN apt-get update && apt-get install -y \
    libffi-dev \
    libssl-dev \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user
RUN adduser --disabled-password --gecos "" conpot

# Create required directories and set permissions
RUN mkdir -p /data /var/log/conpot \
    && mkdir -p /usr/local/lib/python3.12/site-packages/conpot/tests/data/data_temp_fs/ftp \
    && mkdir -p /usr/local/lib/python3.12/site-packages/conpot/tests/data/data_temp_fs/tftp \
    && chown -R conpot:conpot /data /var/log/conpot \
    && chown -R conpot:conpot /usr/local/lib/python3.12/site-packages/conpot/tests/data

# Set working directory and copy dependencies from build stage
WORKDIR /home/conpot
COPY --from=conpot-builder /usr/local/lib/python3.12/ /usr/local/lib/python3.12/
COPY --from=conpot-builder /usr/local/bin/ /usr/local/bin/

# --- Hack to strip Windows proxy env duplicates at startup (runs as root) ---
RUN echo "import os; [os.environ.pop(k, None) for k in ['http_proxy', 'https_proxy', 'all_proxy', 'no_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY']]" > /usr/local/lib/python3.12/site-packages/sitecustomize.py

# Set permissions for non-root user
RUN chown -R conpot:conpot /home/conpot

# Switch to non-root user
USER conpot
ENV PATH=$PATH:/home/conpot/.local/bin
ENV USER=conpot

# Set the default command
ENTRYPOINT ["conpot"]
CMD ["--template", "default", "--logfile", "/var/log/conpot/conpot.log", "-f", "--temp_dir", "/tmp"]
