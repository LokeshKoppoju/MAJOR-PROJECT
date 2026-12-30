ARG PYTHON_IMAGE=python:3.12-slim-bookworm
FROM ${PYTHON_IMAGE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY deployment/requirements-staging.txt deployment/requirements-staging.txt
RUN python -m pip install --no-cache-dir --only-binary=:all: -r deployment/requirements-staging.txt \
 && python -m pip check \
 && mkdir -p /app/runtime_data && chown 10001:10001 /app/runtime_data
COPY application application
COPY modules modules
COPY scripts scripts
COPY deployment/edge.py deployment/health.py deployment/smoke.py deployment/staging.py deployment/
USER 10001:10001
ENTRYPOINT ["python", "-m", "deployment.staging"]
