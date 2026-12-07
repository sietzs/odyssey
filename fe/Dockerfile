FROM node:22-alpine AS dependencies
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM node:22-alpine AS build
ENV NEXT_TELEMETRY_DISABLED=1
WORKDIR /app
COPY --from=dependencies /app/node_modules ./node_modules
COPY . .
RUN npm run build

FROM node:22-alpine AS runtime
ARG AGENT_BACKEND_URL=http://backend:7575
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    AGENT_BACKEND_URL=$AGENT_BACKEND_URL \
    HOSTNAME=0.0.0.0 \
    PORT=6868
WORKDIR /app
COPY --from=build --chown=node:node /app/.next/standalone ./
COPY --from=build --chown=node:node /app/.next/static ./.next/static
COPY --from=build --chown=node:node /app/public ./public

USER node
EXPOSE 6868
CMD ["node", "server.js"]
