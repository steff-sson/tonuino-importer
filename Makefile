.PHONY: install dev theme css-build css-watch docker-build docker-up docker-down

THEME_URL := https://github.com/steff-sson/weitzelnet-ui/archive/refs/heads/dist.tar.gz

install: theme
	python3 -m venv .venv
	.venv/bin/pip install -e .
	npm install

# Zentrale Templates (weitzelnet-ui, Kontrakt v1) holen. theme/ ist gitignored.
theme:
	rm -rf theme/weitzelnet
	mkdir -p theme/weitzelnet
	curl -fsSL $(THEME_URL) | tar -xz --strip-components=3 -C theme/weitzelnet weitzelnet-ui-dist/v1/templates

dev: theme
	.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8501 --reload

css-build:
	npx @tailwindcss/cli -i static/css/style.css -o static/css/output.css --minify

css-watch:
	npx @tailwindcss/cli -i static/css/style.css -o static/css/output.css --watch

docker-build:
	docker compose build

docker-up:
	docker compose up -d

docker-down:
	docker compose down
