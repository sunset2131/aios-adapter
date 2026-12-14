FROM python:3.12-slim-bookworm AS build
WORKDIR /build
COPY requirements.txt .
COPY wheels/ wheels/
RUN if [ -n "$(ls wheels/*.whl 2>/dev/null)" ]; then export PIP_NO_INDEX=1; fi && \
    pip install --disable-pip-version-check --no-cache-dir --no-compile --only-binary=:all: \
    --target=/packages --find-links=wheels -r requirements.txt

FROM python:3.12-slim-bookworm
WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=build /packages/ /usr/local/lib/python3.12/site-packages/
COPY app/ app/
RUN chmod -R a-w /srv/app
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=20s --timeout=4s --start-period=5s CMD ["python","-c","import httpx; httpx.get('http://127.0.0.1:8000/health/ready',trust_env=False,timeout=3).raise_for_status()"]
CMD ["python","-m","uvicorn","app.main:app","--host","0.0.0.0","--port","8000","--workers","1","--no-access-log","--no-proxy-headers"]
