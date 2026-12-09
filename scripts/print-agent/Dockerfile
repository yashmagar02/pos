# Print agent for local LAN deployment.
# libraqm0 + fonts-noto-core give Pillow complex-script shaping for Hindi/Marathi
# raster tickets. The build fails loudly if shaping is missing, so a broken image
# is never shipped that would silently print unshaped tofu.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-core libraqm0 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir "Pillow==11.0.0"

# Verify the final image itself, not just the build host.
RUN test -f /usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf \
    && python -c "import sys; from PIL import features; sys.exit(0 if features.check('raqm') else 1)"

WORKDIR /agent
COPY print_agent.py .

# PRINT_AGENT_API_BASE and PRINT_AGENT_TOKEN are supplied by compose.
CMD ["python", "print_agent.py"]
