FROM nginx:1.31-alpine

# T3.8: Never bake a TLS private key into image layers. Production mounts real
# certs read-only at /etc/nginx/certs and does not start without them; dev/demo
# generates an ephemeral key at container startup in /run/nginx-certs.
RUN apk add --no-cache openssl && \
    mkdir -p /etc/nginx/certs /run/nginx-certs

COPY nginx.conf /etc/nginx/nginx.conf
COPY security_headers.conf csp_strict.conf csp_dev.conf /etc/nginx/
COPY entrypoint.sh /usr/local/bin/wallo-nginx-entrypoint.sh
RUN chmod +x /usr/local/bin/wallo-nginx-entrypoint.sh

EXPOSE 3000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --start-interval=1s --retries=3 \
    CMD ["wget", "-q", "--no-check-certificate", "-O", "/dev/null", "https://127.0.0.1:3000/login"]

ENTRYPOINT ["/usr/local/bin/wallo-nginx-entrypoint.sh"]
