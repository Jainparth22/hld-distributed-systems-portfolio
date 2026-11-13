FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py .
COPY app/ ./app/
COPY static/ ./static/
RUN useradd --create-home svc
USER svc
EXPOSE 8002
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8002/api/health')"
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8002"]
