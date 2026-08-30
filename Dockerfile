# Multi-stage build for smaller image
FROM python:3.11-slim as builder

# Install build dependencies
WORKDIR /build
COPY requirements.txt .
RUN pip install --user --no-cache-dir -r requirements.txt


# Production image
FROM python:3.11-slim

# Create non-root user
RUN useradd -m -u 1000 appuser

# Set working directory
WORKDIR /app

# Copy Python dependencies from builder
COPY --from=builder /root/.local /home/appuser/.local

# Copy application files
COPY main.py config.py models.py yahoo_api.py cache_manager.py logging_config.py auth.py response_models.py daily_snapshot.py sheets_manager.py ./
COPY requirements.txt .
COPY templates/ ./templates/

# Copy data files
COPY data/portfolio.json ./data/

# NOTE: Dividend data is loaded from Google Sheets in production (GOOGLE_SHEETS_DIVIDEND_ID)

# Ensure appuser can write cache files
RUN chown -R appuser:appuser /app && \
    chmod 755 /app

# Switch to non-root user
USER appuser

# Set environment variables
ENV FLASK_APP=main.py \
    PORT=8080 \
    ENVIRONMENT=production \
    PATH=/home/appuser/.local/bin:$PATH \
    PYTHONUNBUFFERED=1

# Expose port
EXPOSE 8080

# Cloud Run requires app to listen on 0.0.0.0:$PORT
CMD exec gunicorn --bind 0.0.0.0:${PORT} --workers 1 --threads 4 --timeout 0 --access-logfile - --error-logfile - --log-level info main:app
