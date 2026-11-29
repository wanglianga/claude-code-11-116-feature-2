# 前端镜像：多阶段构建，Node 编译后由 nginx 托管静态资源并反代 /api
FROM node:22-alpine AS build
WORKDIR /app
# 使用国内镜像源
RUN npm config set registry https://registry.npmmirror.com
COPY package.json package-lock.json* ./
RUN npm install
COPY . .
RUN npm run build

FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
CMD ["nginx", "-g", "daemon off;"]
