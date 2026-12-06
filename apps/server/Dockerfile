# zenstory API - Production Dockerfile for Railway
# =================================================
# Build timestamp to invalidate cache: 2026-02-12-v1

# Stage 1: Base image
FROM python:3.13-slim

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    MALLOC_ARENA_MAX=2

# Set working directory
WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    g++ \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# Create a non-root user. The data directories exist in the image so that
# Docker named volumes mounted there start out owned by that user.
RUN useradd -m -u 1000 zenstory && \
    mkdir -p /app/db /app/uploads && \
    chown -R zenstory:zenstory /app
USER zenstory

# Expose port
EXPOSE $PORT

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/health/ready')"

# Start application
CMD ["python", "scripts/start_api.py"]
