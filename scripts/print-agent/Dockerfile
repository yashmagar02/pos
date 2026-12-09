# Print agent for local LAN deployment. Standard library only; no OS packages.
FROM python:3.12-slim

WORKDIR /agent
COPY print_agent.py .

# PRINT_AGENT_API_BASE and PRINT_AGENT_TOKEN are supplied by compose.
CMD ["python", "print_agent.py"]
