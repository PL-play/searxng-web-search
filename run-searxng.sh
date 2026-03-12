#!/bin/bash

set -e

cd "$(dirname "$0")"

echo "🔨 构建镜像..."
docker compose build

echo "🚀 启动 SearXNG 与 Gateway..."
docker compose up -d

echo ""
echo "✅ 已启动："
echo "- SearXNG UI:      http://localhost:8080"
echo "- 网关搜索接口:    http://localhost:18123/search"
echo ""
echo "示例调用："
echo "curl \"http://localhost:18123/search?q=searxng&format=json\" \\"
echo "  -H \"Authorization: Bearer CHANGE_ME_SUPER_SECRET_TOKEN\""

