# Imagen base ligera (como en el laboratorio de Dockerfile)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Primero las dependencias: si solo cambia el código, Docker reutiliza esta capa
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .

# El pipeline pasa el commit como versión para ver qué versión está desplegada
ARG APP_VERSION=local
ENV APP_VERSION=${APP_VERSION}

# No correr como root dentro del contenedor
RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 5000

# gunicorn es un servidor de producción; el servidor de Flask es solo para desarrollo
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "2", "--timeout", "30", "--access-logfile", "-", "app:app"]
