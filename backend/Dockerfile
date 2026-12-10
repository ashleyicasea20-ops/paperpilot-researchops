FROM python:3.11.14-slim-bookworm@sha256:65a93d69fa75478d554f4ad27c85c1e69fa184956261b4301ebaf6dbb0a3543d AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app
WORKDIR /app
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt && groupadd -g 10001 paperpilot && useradd -u 10001 -g 10001 -M -s /usr/sbin/nologin paperpilot
COPY backend/app ./app
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./alembic.ini
COPY backend/deploy/entrypoint.py backend/deploy/migrate.py backend/deploy/volume_archive.py backend/deploy/archive_contract.py ./deploy/
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/ready',timeout=3); urllib.request.urlopen('http://127.0.0.1:8000/api/v1/storage-ready',timeout=3)"
CMD ["python", "deploy/entrypoint.py"]

FROM runtime AS acceptance
COPY backend/tests ./tests
COPY deploy/manage.py deploy/backup_validation.py deploy/operation_lock.py ./hostdeploy/
COPY frontend/tests/fixtures /frontend/tests/fixtures
COPY backend/deploy/offline.py ./deploy/offline.py
CMD ["python", "deploy/offline.py"]

FROM runtime AS production
