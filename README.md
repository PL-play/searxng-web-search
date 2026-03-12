# SearXNG Private Gateway

基于 Docker 部署的私有 `SearXNG + Gateway` 搜索服务，适合给大模型 Agent 项目作为 Web Search 后端。

这套方案的目标是：

- 只暴露 `gateway` 端口，`SearXNG` 仅在 Docker 内网可访问
- 通过 `API_TOKEN` 做访问鉴权
- 通过 gateway 做全局限流
- 提供两类 JSON 输出：
  - 通用可配置模式：`/search`
  - Agent 固定 schema 模式：`/search/agent`

## 架构说明

服务组成：

- `searxng`
  - 官方 `searxng/searxng` 容器
  - 仅在 Docker 网络中可访问
  - 不对宿主机暴露端口
- `searxng-gateway`
  - 基于 `FastAPI` 的轻量网关
  - 对外暴露 `18123`
  - 负责 token 鉴权、限流、参数补全、结果裁剪和结构化输出

访问路径：

1. 客户端请求 `gateway`
2. `gateway` 校验 `Authorization: Bearer <API_TOKEN>`
3. `gateway` 转发请求到 Docker 网络中的 `searxng`
4. `gateway` 返回原始或面向 LLM 的 JSON 结果

## 目录结构

```text
.
├── docker-compose.yml
├── run-searxng.sh
├── searxng/
│   ├── settings.yml
│   └── limiter.toml
├── searxng-gateway/
│   ├── Dockerfile
│   └── app.py
└── searxng-gateway.env
```

## 配置文件职责

### `searxng/settings.yml`

只放 `SearXNG` 本身配置，例如：

- `secret_key`
- `base_url`
- `bind_address`
- `port`
- `search.formats`

当前已开启：

- `html`
- `json`

这样 `gateway` 才能请求 `SearXNG` 的 JSON Search API。

### `searxng/limiter.toml`

用于 `SearXNG` 的 bot detection / limiter 相关配置。

当前配置已经把本地和常见 Docker 私网网段加入可信代理或放行范围，避免私有部署时程序化请求被误拦截。

### `searxng-gateway.env`

只放 `gateway` 配置，包括：

- `API_TOKEN`
- 默认搜索参数
- `/search` 的返回裁剪配置
- `/search/agent` 的固定 schema 配置

这是你最常修改的配置文件。

## 启动与重启

### 首次启动

```bash
cd /Users/zhangran/work/test
bash run-searxng.sh
```

或直接：

```bash
cd /Users/zhangran/work/test
docker compose up -d --build
```

### 修改配置后重启

只修改 `gateway` 配置或代码：

```bash
docker compose up -d --build searxng-gateway
```

修改了 `searxng/settings.yml` 或 `searxng/limiter.toml`：

```bash
docker compose restart searxng
```

如果不确定改动范围，直接全量重建：

```bash
docker compose up -d --build
```

### 查看容器状态

```bash
docker ps
```

### 查看日志

```bash
docker logs searxng --tail=100
docker logs searxng-gateway --tail=100
```

## 对外暴露端口

当前只暴露：

- `http://localhost:18123`

`SearXNG` 容器本身不对宿主机暴露端口，因此你不能直接在宿主机访问 `http://localhost:8080`。

## 鉴权方式

所有接口都需要 token。

推荐使用：

```http
Authorization: Bearer <API_TOKEN>
```

也兼容：

- `X-API-TOKEN: <API_TOKEN>`
- query 参数 `?token=<API_TOKEN>`

推荐始终使用 `Authorization` header。

### `curl` 中文查询注意事项

如果查询词包含中文、空格或特殊字符，不要直接把原始文本拼到 URL 里。

推荐使用：

```bash
curl --get "http://localhost:18123/search" \
  --data-urlencode "q=母婴赛道" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

原因：

- `curl "http://.../?q=母婴赛道"` 这种写法在某些情况下会被服务器视为非法 HTTP 请求
- `--data-urlencode` 会自动做 URL 编码，更稳妥
- 对 `/search` 和 `/search/agent` 都适用

## 限流

当前 `gateway` 使用内存级全局限流：

- `100 QPS`

说明：

- 限流是全局的，不区分 token
- 对单实例部署足够
- 如果未来要做多实例或分布式限流，建议换成 Redis / Valkey

## 搜索参数补全规则

当请求没有显式传入以下参数时，`gateway` 会从 `searxng-gateway.env` 读取默认值并补上：

- `language`
- `locale`
- `type`
- `categories`
- `engines`
- `region`

如果某个默认值为空字符串，则不会向 `SearXNG` 传这个参数。

例如：

```env
DEFAULT_ENGINES=
```

则请求不会自动附加 `engines` 参数。

### 搜索类型参数 `type`

为了让上层调用更直观，gateway 额外支持：

- `type`
- `search_type`

它们会自动映射为 SearXNG 的 `categories` 参数。

支持的类型有：

- `general`
- `images`
- `videos`
- `news`
- `map`
- `music`
- `it`
- `science`
- `files`
- `social_media`

说明：

- `type=news` 等价于 `categories=news`
- `type=social_media` 会自动映射为 `categories=social media`
- 如果你同时传了 `categories` 和 `type`，优先使用 `categories`
- 如果你没有显式传 `type` 或 `categories`，则会尝试使用 `DEFAULT_SEARCH_TYPE`，再退回 `DEFAULT_CATEGORIES`

## 接口一：`/search`

### 作用

通用搜索接口，支持两种返回模式：

- `raw`
  - 返回 SearXNG 原始 JSON
- `llm`
  - 返回裁剪后的、更适合模型消费的结构

默认是 `llm`。

### 基本调用

```bash
curl --get "http://localhost:18123/search" \
  --data-urlencode "q=searxng" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

### 返回模式

#### `response_mode=llm`

默认返回格式示例：

```json
{
  "query": "searxng",
  "number_of_results": 0,
  "results": [
    {
      "rank": 1,
      "title": "Search API — SearXNG Documentation",
      "url": "https://docs.searxng.org/dev/search_api.html",
      "content": "SearXNG supports querying via a simple HTTP API.",
      "engine": "brave",
      "category": "general",
      "score": 0.14
    }
  ],
  "answers": [],
  "infoboxes": [],
  "suggestions": [],
  "meta": {
    "response_mode": "llm",
    "result_count": 1,
    "answer_count": 0,
    "infobox_count": 0,
    "suggestion_count": 0,
    "unresponsive_engines": []
  }
}
```

#### `response_mode=raw`

```bash
curl --get "http://localhost:18123/search" \
  --data-urlencode "q=searxng" \
  --data-urlencode "response_mode=raw" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

返回 SearXNG 原始 JSON，字段更多，也更冗长。

### `/search` 查询参数

#### 必填参数

- `q`
  - 搜索关键词

#### 通用搜索参数

这些参数会透传给 `SearXNG`：

- `language`
- `locale`
- `type` / `search_type`
- `categories`
- `engines`
- `region`

示例：

```bash
curl --get "http://localhost:18123/search" \
  --data-urlencode "q=agentic search" \
  --data-urlencode "language=zh" \
  --data-urlencode "engines=google,brave" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

按搜索类型筛选，例如只搜新闻：

```bash
curl --get "http://localhost:18123/search" \
  --data-urlencode "q=OpenAI" \
  --data-urlencode "type=news" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

#### 输出控制参数

- `response_mode`
  - 可选值：`llm`、`raw`
  - 默认：`llm`
- `max_results`
  - `llm` 模式下最多返回多少条 `results`
- `include_sections`
  - 控制是否返回 `results,answers,infoboxes,suggestions`
  - 逗号分隔
- `result_fields`
  - `results` 中保留哪些字段
  - 逗号分隔
- `answer_fields`
  - `answers` 中保留哪些字段
- `infobox_fields`
  - `infoboxes` 中保留哪些字段
- `suggestion_limit`
  - 最多保留多少条建议词
- `content_max_length`
  - 截断 `content` / `answer` 的最大长度
- `drop_empty_fields`
  - 是否自动去掉空字段
  - 可选值：`true`、`false`

### `/search` 默认环境变量

来自 `searxng-gateway.env`：

```env
DEFAULT_SEARCH_TYPE=
DEFAULT_RESPONSE_MODE=llm
DEFAULT_MAX_RESULTS=8
DEFAULT_INCLUDE_SECTIONS=results,answers,infoboxes,suggestions
DEFAULT_RESULT_FIELDS=title,url,content,engine,category,publishedDate,score
DEFAULT_ANSWER_FIELDS=answer,url,title,engine
DEFAULT_INFOBOX_FIELDS=title,content,urls,attributes,img_src,engine
DEFAULT_SUGGESTION_LIMIT=5
DEFAULT_CONTENT_MAX_LENGTH=300
DEFAULT_DROP_EMPTY_FIELDS=true
```

### `/search` 示例

#### 示例 1：默认 LLM 模式

```bash
curl --get "http://localhost:18123/search" \
  --data-urlencode "q=searxng" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

#### 示例 2：只返回前 3 条结果

```bash
curl --get "http://localhost:18123/search" \
  --data-urlencode "q=searxng" \
  --data-urlencode "max_results=3" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

#### 示例 3：只返回结果和建议词

```bash
curl --get "http://localhost:18123/search" \
  --data-urlencode "q=searxng" \
  --data-urlencode "include_sections=results,suggestions" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

#### 示例 4：只保留标题、URL、引擎

```bash
curl --get "http://localhost:18123/search" \
  --data-urlencode "q=searxng" \
  --data-urlencode "result_fields=title,url,engine" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

#### 示例 5：关闭空字段裁剪

```bash
curl --get "http://localhost:18123/search" \
  --data-urlencode "q=searxng" \
  --data-urlencode "drop_empty_fields=false" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

## 接口二：`/search/agent`

### 作用

这是给 Agent / Tool Calling 场景准备的固定 schema 接口。

它和 `/search?response_mode=llm` 的区别是：

- 字段更少
- 字段名更稳定
- 更接近“搜索工具”的输出语义
- 不暴露太多底层实现细节

### 返回结构

默认返回：

- `query`
- `results`
  - `rank`
  - `title`
  - `url`
  - `snippet`
  - `source`
  - `category`
  - `published_at`
  - `score`
- `answer_box`
- `infobox`
- `suggestions`
- `meta`

### 基本调用

```bash
curl --get "http://localhost:18123/search/agent" \
  --data-urlencode "q=searxng" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

### 返回示例

```json
{
  "query": "searxng",
  "results": [
    {
      "rank": 1,
      "title": "GitHub - searxng/searxng",
      "url": "https://github.com/searxng/searxng",
      "snippet": "SearXNG is a free internet metasearch engine...",
      "source": "brave",
      "category": "general",
      "score": 1.0
    }
  ],
  "answer_box": [],
  "infobox": [],
  "meta": {
    "response_mode": "agent",
    "result_count": 1,
    "requested_max_results": 5,
    "unresponsive_engines": []
  }
}
```

### `/search/agent` 查询参数

#### 必填参数

- `q`

#### 透传给 SearXNG 的搜索参数

- `language`
- `locale`
- `type` / `search_type`
- `categories`
- `engines`
- `region`

#### Agent 输出控制参数

- `max_results`
  - 最多返回多少条结果
- `snippet_max_length`
  - `snippet` 最大长度
- `include_answer_box`
  - 是否返回 `answer_box`
- `include_infobox`
  - 是否返回 `infobox`
- `include_suggestions`
  - 是否返回 `suggestions`
- `suggestion_limit`
  - 最多保留多少条建议词
- `include_unresponsive_engines`
  - 是否在 `meta` 中返回不可用引擎信息

### `/search/agent` 默认环境变量

```env
AGENT_MAX_RESULTS=5
AGENT_SNIPPET_MAX_LENGTH=240
AGENT_INCLUDE_ANSWER_BOX=true
AGENT_INCLUDE_INFOBOX=true
AGENT_INCLUDE_SUGGESTIONS=false
AGENT_SUGGESTION_LIMIT=3
AGENT_INCLUDE_UNRESPONSIVE_ENGINES=true
```

### `/search/agent` 示例

#### 示例 1：默认 Agent 输出

```bash
curl --get "http://localhost:18123/search/agent" \
  --data-urlencode "q=searxng" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

按类型搜索新闻：

```bash
curl --get "http://localhost:18123/search/agent" \
  --data-urlencode "q=OpenAI" \
  --data-urlencode "type=news" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

#### 示例 2：只取前 2 条结果

```bash
curl --get "http://localhost:18123/search/agent" \
  --data-urlencode "q=searxng" \
  --data-urlencode "max_results=2" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

#### 示例 3：关闭 infobox，只保留建议词

```bash
curl --get "http://localhost:18123/search/agent" \
  --data-urlencode "q=searxng" \
  --data-urlencode "include_infobox=false" \
  --data-urlencode "include_suggestions=true" \
  --data-urlencode "suggestion_limit=2" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

#### 示例 4：缩短 snippet

```bash
curl --get "http://localhost:18123/search/agent" \
  --data-urlencode "q=searxng" \
  --data-urlencode "snippet_max_length=120" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

## 推荐给大模型的调用方式

如果你的上层系统是 Agent、LangChain、OpenAI Tools、AutoGen、LlamaIndex 或自定义工具调用框架，推荐优先用：

- `/search/agent`

原因：

- schema 更稳定
- 字段更少
- 更适合直接给模型消费
- 通常不需要再自己做裁剪

如果你的上层需要更细粒度控制字段，或者你希望保留更多原始信息，使用：

- `/search`

并通过 `result_fields`、`include_sections`、`content_max_length` 等参数自定义。

## Python 调用示例

### 使用 `/search/agent`

```python
import os
import requests

BASE_URL = "http://localhost:18123"
TOKEN = os.environ["SEARXNG_GATEWAY_API_TOKEN"]

def agent_search(query: str, max_results: int = 5):
    resp = requests.get(
        f"{BASE_URL}/search/agent",
        headers={"Authorization": f"Bearer {TOKEN}"},
        params={
            "q": query,
            "max_results": max_results,
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()

print(agent_search("SearXNG Search API"))
```

### 使用 `/search`

```python
import os
import requests

BASE_URL = "http://localhost:18123"
TOKEN = os.environ["SEARXNG_GATEWAY_API_TOKEN"]

def llm_search(query: str):
    resp = requests.get(
        f"{BASE_URL}/search",
        headers={"Authorization": f"Bearer {TOKEN}"},
        params={
            "q": query,
            "response_mode": "llm",
            "max_results": 5,
            "include_sections": "results,suggestions",
            "result_fields": "title,url,content,engine",
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()
```

## 常见错误

### `401 Invalid or missing API token`

说明：

- token 不正确
- 没带 `Authorization` header
- `searxng-gateway.env` 中的 `API_TOKEN` 改了但容器未重启

解决：

```bash
docker compose up -d --build searxng-gateway
```

### `429 Rate limit exceeded`

说明：

- 超过 gateway 当前全局限流阈值

解决：

- 降低请求频率
- 或调整 gateway 代码里的 QPS 限流策略

### `502 SearXNG backend returned non-JSON response`

说明：

- SearXNG 返回了 HTML 错误页，而不是 JSON
- 常见原因是配置未生效或参数不兼容

建议排查：

```bash
docker logs searxng --tail=100
docker logs searxng-gateway --tail=100
```

## 安全建议

- 不要把真实 `API_TOKEN` 提交到公开仓库
- 如果使用 git，建议把 `searxng-gateway.env` 加入 `.gitignore`
- 如果要对公网开放，建议额外加一层反向代理和 HTTPS
- 当前 `gateway` 仅做了 token 鉴权和应用内限流，不是完整的 WAF

## 当前默认访问地址

- `gateway`: [http://localhost:18123](http://localhost:18123)

推荐接口：

- [http://localhost:18123/search](http://localhost:18123/search)
- [http://localhost:18123/search/agent](http://localhost:18123/search/agent)
