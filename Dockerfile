# Small, non-root image. Runtime is stdlib + PyYAML only.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml README.md ./
RUN pip install --no-cache-dir --timeout 120 --retries 5 'PyYAML>=6.0'
COPY src ./src
RUN pip install --no-cache-dir --no-deps . \
 && useradd --system --uid 10001 --no-create-home pfw
USER 10001
EXPOSE 8443
ENTRYPOINT ["pfw"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8443", "--tls-cert", "/tls/tls.crt", "--tls-key", "/tls/tls.key"]
