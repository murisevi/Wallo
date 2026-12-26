# Nginx — HTTPS y proxy inverso

La misma imagen sirve para desarrollo y para el modo producción.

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
  navegador se descarta, porque el backend reenvía esa IP al banco.
- **WebSockets** para la recarga en caliente, y sin *buffering* en las páginas para
  no retener el *streaming*.

## Certificado

Se genera un certificado **auto-firmado para localhost** en tiempo de build
(`nginx/Dockerfile` usa `openssl`). Es intencional e inseguro — solo para desarrollo.

La primera vez que se accede a `https://localhost:3000` el navegador muestra
una advertencia. En Chrome: **Avanzado → Continuar a localhost (no seguro)**.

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
├── Dockerfile      # Imagen nginx:alpine + generación del certificado auto-firmado
├── nginx.conf      # Configuración: SSL en :3000, proxy a los dos servicios
└── README.md       # Este archivo
```
