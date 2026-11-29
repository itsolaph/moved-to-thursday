FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir .
COPY scenarios ./scenarios
COPY fixtures ./fixtures
ENV PYTHONUNBUFFERED=1
CMD ["mtt", "watch", "--interval", "5"]
