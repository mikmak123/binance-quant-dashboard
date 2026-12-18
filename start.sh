#!/usr/bin/env sh
# One-click start for macOS / Linux
set -e
cd "$(dirname "$0")"
command -v docker >/dev/null 2>&1 || { echo "Docker is not installed: https://www.docker.com/products/docker-desktop/"; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker is installed but not running. Start Docker Desktop and re-run."; exit 1; }
docker compose up --build -d
docker compose ps
echo
echo "Quant Desk is running:  http://localhost:8080   (API docs: /api/docs)"
echo "Stop it with:           docker compose down"
(command -v open >/dev/null && open http://localhost:8080) || (command -v xdg-open >/dev/null && xdg-open http://localhost:8080) || true
