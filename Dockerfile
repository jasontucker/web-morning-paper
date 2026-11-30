FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/config PORT=7657
COPY requirements.txt ./
RUN grep -v '^pytest' requirements.txt > /tmp/r.txt && pip install --no-cache-dir -r /tmp/r.txt
COPY app/ app/
COPY templates/ templates/
COPY static/ static/
EXPOSE 7657
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:7657/healthz', timeout=4)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "7657", "--no-access-log"]
