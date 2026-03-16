# Gate 1: Container Hardening
# ─────────────────────────────────────────────────────────────────────────────
# This Dockerfile enforces the container-level guardrails for the agent.
# The agent process runs as a non-root user in an isolated environment.
#
# Security constraints applied here:
#   - Non-root user (uid=1000)
#   - Minimal base image
#   - Only required language runtimes installed
#   - No package caches (reduced attack surface)
#
# Runtime constraints (applied in docker run / docker-compose, not here):
#   --network agent-net          (restricted egress — Artifactory + LLM API only)
#   --cpus=2                     (CPU limit)
#   --memory=4g                  (memory limit)
#   --pids-limit=200             (process limit)
#   --read-only                  (read-only root filesystem)
#   --tmpfs /tmp                 (writable temp space only)
#   --security-opt=no-new-privileges
#   -v workspace:/workspace:rw   (agent workspace — writable)
#   -v secrets:/run/secrets:ro   (secrets via tmpfs mount — read-only)

FROM python:3.12-slim

# Install Java (Maven) and Node.js for the build verifier
# TODO: remove runtimes you don't need
RUN apt-get update && apt-get install -y --no-install-recommends \
    openjdk-17-jdk-headless \
    maven \
    curl \
    git \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user (Gate 1: non-root process)
RUN useradd -m -u 1000 -s /bin/bash agent

# Set up application directory
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY --chown=agent:agent . .

# Create workspace directory (agent writes here only)
RUN mkdir -p /workspace /run/secrets && chown -R agent:agent /workspace

# Switch to non-root user
USER agent

# Default command: run the orchestrator
# Override with `docker run ... python -m scripts.run_session` for manual triggering
CMD ["python", "-m", "orchestrator.task_queue"]

# ─── Network policy (apply at runtime via iptables or network policy) ────────
# Allow: your Artifactory/npm registry, LLM API endpoint, git server
# Deny all other egress
#
# Example docker run:
#   docker run \
#     --network agent-net \
#     --cpus=2 --memory=4g --pids-limit=200 \
#     --read-only --tmpfs /tmp \
#     --security-opt=no-new-privileges \
#     -v $(pwd)/workspace:/workspace:rw \
#     -e LLM_API_KEY_FILE=/run/secrets/llm_key \
#     vanguard-agent
