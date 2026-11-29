FROM python:3.12-slim
RUN pip install --no-cache-dir radicale==3.* && useradd -m rad && mkdir -p /data && chown rad /data
COPY config /etc/radicale/config
COPY users /etc/radicale/users
USER rad
EXPOSE 5232
CMD ["python","-m","radicale","--config","/etc/radicale/config"]
