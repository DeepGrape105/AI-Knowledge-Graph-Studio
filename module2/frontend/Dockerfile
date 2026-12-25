FROM node:24-alpine AS build
WORKDIR /build
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
ENV VITE_STUDIO_PYTHON=1 VITE_STUDIO_PRIMARY=1
RUN npm run build

FROM nginx:alpine
COPY nginx.studio.conf /etc/nginx/conf.d/default.conf
COPY --from=build /build/dist /usr/share/nginx/html
EXPOSE 80
