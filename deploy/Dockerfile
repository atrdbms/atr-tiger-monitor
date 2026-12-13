FROM python:3.12-slim
RUN useradd --create-home --uid 1000 atr
WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt
COPY backend backend
COPY frontend frontend
COPY scripts scripts
# Give freed memory back to the system. Without this, Python + OpenCV keep the memory of
# every large array they ever used, so the app slowly grows over days.
ENV MALLOC_ARENA_MAX=2 \
    MALLOC_MMAP_THRESHOLD_=131072 \
    MALLOC_TRIM_THRESHOLD_=131072
USER atr
WORKDIR /app/backend
EXPOSE 8000
CMD ["sh", "-c", "python -m app.cli init-db && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 2 --proxy-headers"]
