FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml README.md requirements-runtime.lock ./
COPY src ./src
RUN pip install --no-cache-dir -r requirements-runtime.lock && pip install --no-cache-dir --no-deps . && useradd --uid 10001 --create-home finbot
COPY examples ./examples
USER 10001
ENTRYPOINT ["python", "-m", "finbot_notifications"]
CMD ["preview", "examples/earnings.extracted.json"]
