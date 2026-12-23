FROM python:3.11-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy backend application
COPY backend/app ./app

# Create artifacts directory
RUN mkdir -p /app/artifacts

# Expose port
EXPOSE 8000

# Run the application (Cloud Run injects $PORT; fall back to 8000 locally)
# Shell form so ${PORT:-8000} expands at runtime.
CMD uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}