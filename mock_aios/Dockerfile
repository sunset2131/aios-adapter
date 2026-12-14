FROM aios-adapter:1.0.0
COPY server.py /srv/server.py
HEALTHCHECK NONE
CMD ["python","-m","uvicorn","server:app","--host","0.0.0.0","--port","8443","--ssl-certfile","/server.crt","--ssl-keyfile","/server.key","--no-access-log","--no-proxy-headers"]
