FROM nginx:1.31-alpine

# Generate a self-signed certificate for localhost at build time.
# This is intentionally insecure (dev-only) — the browser will warn once.
RUN apk add --no-cache openssl && \
    mkdir -p /etc/nginx/certs && \
    openssl req -x509 -newkey rsa:2048 \
        -keyout /etc/nginx/certs/localhost.key \
        -out  /etc/nginx/certs/localhost.crt \
        -days 3650 -nodes \
        -subj "/CN=localhost"

# Bake the config into the image so the cert paths are always resolved correctly.
COPY nginx.conf /etc/nginx/nginx.conf

EXPOSE 3000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --start-interval=1s --retries=3 \
    CMD ["wget", "-q", "--no-check-certificate", "-O", "/dev/null", "https://127.0.0.1:3000/login"]
