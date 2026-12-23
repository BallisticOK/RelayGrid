FROM python:3.12-alpine
WORKDIR /app
COPY app.py dashboard.html /app/
ENV PYTHONUNBUFFERED=1 RELAYGRID_DATA=/data RELAYGRID_PORT=8790
EXPOSE 8790
HEALTHCHECK --interval=10m --timeout=5s CMD wget -qO- http://127.0.0.1:8790/api/v1/health || exit 1
CMD ["python", "/app/app.py"]
