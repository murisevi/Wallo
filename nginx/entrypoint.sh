#!/bin/sh
# Picks the certificate and the content policy, then starts nginx.
#
#   WALLO_TLS_MODE=required    Production: only the mounted certificate. Without it, nginx
#                              does not start.
#   WALLO_TLS_MODE=ephemeral   Development, demo and CI (default): without a mounted
#                              certificate, a self-signed one is made for this container.
#   WALLO_CSP_MODE=strict|dev  "dev" allows what the hot reload of Next.js needs.
set -eu

MOUNTED_DIR=/etc/nginx/certs
CONF_DIR=/etc/nginx
RUN_DIR=/run/nginx-certs

MOUNTED_CRT="$MOUNTED_DIR/localhost.crt"
MOUNTED_KEY="$MOUNTED_DIR/localhost.key"

fail() {
    echo "wallo-nginx: $1" >&2
    exit 1
}

usable() {
    [ -f "$1" ] && [ -r "$1" ] && [ -s "$1" ]
}

mkdir -p "$RUN_DIR"

tls_mode="${WALLO_TLS_MODE:-ephemeral}"
case "$tls_mode" in
    required | ephemeral) ;;
    *) fail "WALLO_TLS_MODE must be 'required' or 'ephemeral'" ;;
esac

if usable "$MOUNTED_CRT" && usable "$MOUNTED_KEY"; then
    ln -sf "$MOUNTED_CRT" "$RUN_DIR/server.crt"
    ln -sf "$MOUNTED_KEY" "$RUN_DIR/server.key"
elif [ "$tls_mode" = required ]; then
    fail "TLS is required: mount localhost.crt and localhost.key in $MOUNTED_DIR"
elif [ -e "$MOUNTED_CRT" ] || [ -e "$MOUNTED_KEY" ]; then
    # Somebody meant to use a real one: a self-signed one would hide the mistake.
    fail "The mounted certificate is incomplete or cannot be read"
elif ! usable "$RUN_DIR/server.crt" || ! usable "$RUN_DIR/server.key"; then
    # Made when the container starts, so no image layer contains a private key.
    (
        umask 077
        openssl req -x509 -newkey rsa:2048 \
            -keyout "$RUN_DIR/server.key" \
            -out "$RUN_DIR/server.crt" \
            -days 30 -nodes \
            -subj "/CN=localhost" >/dev/null 2>&1
    ) || fail "The temporary certificate could not be created"
fi

case "${WALLO_CSP_MODE:-strict}" in
    strict) ln -sf "$CONF_DIR/csp_strict.conf" "$RUN_DIR/csp.conf" ;;
    dev) ln -sf "$CONF_DIR/csp_dev.conf" "$RUN_DIR/csp.conf" ;;
    *) fail "WALLO_CSP_MODE must be 'strict' or 'dev'" ;;
esac

exec nginx -g 'daemon off;'
