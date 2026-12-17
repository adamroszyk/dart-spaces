FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY dart_spaces ./dart_spaces
RUN pip install --no-cache-dir .
ENV DART_DATA=/data DART_PORT=8765
VOLUME /data
EXPOSE 8765
# Requests from the host arrive through Docker's network, so they need the owner token: `docker exec dart-spaces dart-spaces token`
CMD ["dart-spaces", "serve", "--host", "0.0.0.0"]
