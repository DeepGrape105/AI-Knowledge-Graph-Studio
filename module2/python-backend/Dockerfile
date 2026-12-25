FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY pyproject.toml ./
COPY studio ./studio
ARG STUDIO_EXTRAS=""
RUN pip install --no-cache-dir ".${STUDIO_EXTRAS}"
USER 10001:10001
EXPOSE 18082
CMD ["uvicorn", "studio.api:app", "--host", "0.0.0.0", "--port", "18082", "--timeout-graceful-shutdown", "5"]
