FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock && useradd --uid 10001 --create-home bot
COPY app ./app
RUN mkdir /app/data && chown bot:bot /app/data
USER bot
HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 CMD python -m app.health
CMD ["python","-m","app.bot"]

