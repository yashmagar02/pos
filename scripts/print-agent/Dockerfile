# Print agent for local LAN deployment.
# Pillow and Noto Sans Devanagari enable raster ESC/POS for Hindi/Marathi text.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-core \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir "Pillow==11.0.0"

WORKDIR /agent
COPY print_agent.py .

# PRINT_AGENT_API_BASE and PRINT_AGENT_TOKEN are supplied by compose.
CMD ["python", "print_agent.py"]
