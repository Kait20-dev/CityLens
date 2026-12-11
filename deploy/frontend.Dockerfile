FROM node:22-bookworm-slim AS build
WORKDIR /workspace/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
ARG VITE_DATA_MODE=api
ENV VITE_DATA_MODE=$VITE_DATA_MODE
ARG VITE_OFFLINE_MAP=false
ENV VITE_OFFLINE_MAP=$VITE_OFFLINE_MAP
RUN npm run build

FROM nginx:stable-alpine
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /workspace/frontend/dist /usr/share/nginx/html
EXPOSE 8080
