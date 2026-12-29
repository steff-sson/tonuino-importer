# Build stage: Theme-Templates (weitzelnet-ui, dist-Branch) + Tailwind CSS
FROM node:20-alpine AS build
WORKDIR /build
COPY package*.json ./
RUN npm ci
COPY tailwind.config.js .
COPY static/css/ ./static/css/
COPY templates/ ./templates/
# Entspricht `make theme`: nur v1/templates/* nach theme/weitzelnet/
RUN mkdir -p theme/weitzelnet && \
    wget -qO /build/weitzelnet-ui.tar.gz https://github.com/steff-sson/weitzelnet-ui/archive/refs/heads/dist.tar.gz && \
    tar -xzf /build/weitzelnet-ui.tar.gz --strip-components=3 -C theme/weitzelnet weitzelnet-ui-dist/v1/templates && \
    rm /build/weitzelnet-ui.tar.gz && \
    test -f theme/weitzelnet/base.html && test -f theme/weitzelnet/_components.html
RUN npx @tailwindcss/cli -i ./static/css/style.css -o ./static/css/output.css --minify

# Runtime stage
FROM python:3.14-alpine
RUN apk upgrade --no-cache && apk add --no-cache tzdata ffmpeg \
    && pip install --no-cache-dir --upgrade pip
WORKDIR /app
COPY --from=build /build/static/css/output.css ./static/css/output.css
COPY . .
COPY --from=build /build/templates/ ./templates/
COPY --from=build /build/theme/ ./theme/
RUN python3 -m venv .venv && .venv/bin/pip install --no-cache-dir --upgrade pip && .venv/bin/pip install --no-cache-dir .
RUN adduser -D -u 1000 appuser && mkdir -p /app/sd-card-complete /app/data && chown -R appuser:appuser /app
USER appuser
EXPOSE 8501
CMD [".venv/bin/uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8501"]
