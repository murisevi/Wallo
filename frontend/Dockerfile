# Two images from one file: "dev" (the default, hot reload) and "prod".
FROM node:22-alpine AS deps

WORKDIR /app

ENV NEXT_TELEMETRY_DISABLED=1

# Install dependencies first (layer cache)
COPY package.json package-lock.json ./
RUN npm ci


FROM deps AS build

# Next.js writes the NEXT_PUBLIC_* values into the JavaScript while it builds:
# setting them when the container starts would have no effect.
ARG NEXT_PUBLIC_API_URL=/api/v1
ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL \
    NEXT_OUTPUT=standalone

COPY . .
RUN npm run build


# Only the server and the files it uses: no npm packages, sources or build tools.
FROM node:22-alpine AS prod

WORKDIR /app

ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3001 \
    HOSTNAME=0.0.0.0

COPY --from=build --chown=node:node /app/.next/standalone ./
COPY --from=build --chown=node:node /app/.next/static ./.next/static
COPY --from=build --chown=node:node /app/public ./public

USER node

EXPOSE 3001

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --start-interval=1s --retries=3 \
    CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:3001/login"]

CMD ["node", "server.js"]


FROM deps AS dev

COPY . .

EXPOSE 3001

CMD ["npm", "run", "dev"]
