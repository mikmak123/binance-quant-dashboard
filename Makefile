.PHONY: up down logs test offline clean

up:        ## build and start everything -> http://localhost:8080
	docker compose up --build -d
	@echo "Open http://localhost:8080  (API docs: http://localhost:8080/api/docs)"

offline:   ## run with the built-in simulator (no internet needed)
	DATA_MODE=sim docker compose up --build -d

logs:
	docker compose logs -f backend

test:      ## backend unit + API tests
	docker compose run --rm --no-deps --user root backend python -m pytest -q

down:
	docker compose down

clean:     ## also wipe the Postgres volume
	docker compose down -v
