# Nginx — HTTPS y proxy inverso

La misma imagen sirve para desarrollo, la demo y el modo producción. Lo que cambia se
elige con dos variables que pone cada Compose.

| Variable | Valores | Efecto |
|----------|---------|--------|
| `WALLO_TLS_MODE` | `ephemeral` (por defecto), `required` | Con `required`, nginx no arranca sin el certificado montado |
| `WALLO_CSP_MODE` | `strict` (por defecto), `dev` | `dev` permite `eval` y WebSockets, que necesita `next dev` |

## Por qué existe este servicio

Enable Banking en modo **producción** exige que la redirect URL use **HTTPS**.
El frontend Next.js corre en HTTP puro dentro de Docker, por lo que se añadió
Nginx como reverse proxy que termina TLS antes de reenviar el tráfico internamente.

```
Browser → https://localhost:3000 → Nginx (TLS, HTTP/2) ─┬→ /api/  → http://backend:8000
                                                        └→ resto  → http://frontend:3001
```

## Qué hace

- **HTTP/2**: el navegador pide todo por una sola conexión.
- **Compresión** de las respuestas JSON de `/api/`. Las páginas y el JavaScript ya
  los comprime Next.js.
- **`Cache-Control: private, no-store`** en `/api/`: los datos financieros no se
  guardan en ninguna caché HTTP. Nginx tampoco guarda nada (no hay `proxy_cache`).
- **Archivos versionados** (`/_next/static`): Next.js ya los marca como inmutables y
  el navegador no los vuelve a pedir.
- **Conexiones reutilizadas** hacia los servicios, y resolución de nombres periódica:
  si se recrea un contenedor y cambia de IP, no hace falta reiniciar nginx.
- **`X-Forwarded-For`** contiene solo la dirección que ve nginx. Lo que envíe el
  navegador se descarta, porque el backend reenvía esa IP al banco. nginx tiene una
  dirección fija en la red `proxy`, y el backend solo acepta la cabecera si viene de ella.
- **Cabeceras de seguridad** en todas las respuestas, también en los errores de nginx. Una
  `location` con un `add_header` propio pierde los del servidor: toda `location` nueva
  tiene que incluir `security_headers.conf`.
- **Registros sin datos privados**: el de accesos guarda la ruta, sin parámetros ni página
  de origen. El de errores de peticiones está desactivado, porque nginx escribe en él la
  dirección completa, con el código que devuelve el banco. Si un servicio no responde, se
  ve en el de accesos: `502` y `upstream=`.
- **Límite de intentos** en `/api/v1/auth/`, solo para las peticiones que escriben.
- **WebSockets** para la recarga en caliente, y sin *buffering* en las páginas para
  no retener el *streaming*.

## Certificado

Ninguna imagen contiene una clave privada.

- **Desarrollo y demo**: el contenedor crea al arrancar un certificado **auto-firmado para
  localhost**. Es inseguro a propósito y dura 30 días; al recrear el contenedor se hace
  otro. La primera vez que se accede a `https://localhost:3000` el navegador muestra una
  advertencia. En Chrome: **Avanzado → Continuar a localhost (no seguro)**.
- **Producción**: `WALLO_TLS_CERTS_DIR` indica una carpeta de fuera del repositorio con
  `localhost.crt` y `localhost.key`, que se monta en modo lectura. Si falta alguno, nginx no
  arranca y explica el motivo en su registro.

## Puertos

| Servicio  | Puerto interno | Puerto externo | Protocolo |
|-----------|---------------|----------------|-----------|
| frontend  | 3001          | —              | HTTP      |
| nginx     | 3000          | 3000           | HTTPS     |
| backend   | 8000          | 8000 (solo en desarrollo) | HTTP |

## Enable Banking

La redirect URL registrada en el control panel de Enable Banking debe ser:

```
https://localhost:3000/banking/callback
```

Y en el `.env` del proyecto:

```
ENABLE_BANKING_REDIRECT_URL=https://localhost:3000/banking/callback
```

## Arrancar

```bash
docker compose down
docker compose build --no-cache nginx frontend
docker compose up -d
```

## Archivos

```
nginx/
├── Dockerfile             # Imagen nginx:alpine
├── entrypoint.sh          # Elige el certificado y la política de contenido, y arranca
├── nginx.conf             # Configuración: SSL en :3000, proxy a los dos servicios
├── security_headers.conf  # Cabeceras que incluye cada location
├── csp_strict.conf        # Política de contenido de producción y de la demo
├── csp_dev.conf           # La de desarrollo
├── probar_infra.py        # Pruebas de Compose, make, nginx e imágenes (make infra-test)
└── README.md              # Este archivo
```
