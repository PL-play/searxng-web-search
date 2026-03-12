import os
import time
from collections import deque
from json import JSONDecodeError
from typing import Any, Deque, Iterable

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

API_TOKEN = os.getenv("API_TOKEN", "CHANGE_ME_SUPER_SECRET_TOKEN")
SEARXNG_SEARCH_URL = os.getenv("SEARXNG_SEARCH_URL", "http://searxng:8080/search")

DEFAULT_LANGUAGE = os.getenv("DEFAULT_LANGUAGE")  # 对应 search_api 的 language 参数
DEFAULT_LOCALE = os.getenv("DEFAULT_LOCALE")  # 对应 locale 参数
DEFAULT_SEARCH_TYPE = os.getenv("DEFAULT_SEARCH_TYPE")
DEFAULT_CATEGORIES = os.getenv("DEFAULT_CATEGORIES")
DEFAULT_ENGINES = os.getenv("DEFAULT_ENGINES")
DEFAULT_REGION = os.getenv("DEFAULT_REGION")  # 对应 region / country 等区域参数

DEFAULT_RESPONSE_MODE = os.getenv("DEFAULT_RESPONSE_MODE", "llm")
DEFAULT_MAX_RESULTS = int(os.getenv("DEFAULT_MAX_RESULTS", "8"))
DEFAULT_INCLUDE_SECTIONS = os.getenv(
  "DEFAULT_INCLUDE_SECTIONS", "results,answers,infoboxes,suggestions"
)
DEFAULT_RESULT_FIELDS = os.getenv(
  "DEFAULT_RESULT_FIELDS",
  "title,url,content,engine,category,publishedDate,score",
)
DEFAULT_ANSWER_FIELDS = os.getenv(
  "DEFAULT_ANSWER_FIELDS", "answer,url,title,engine"
)
DEFAULT_INFOBOX_FIELDS = os.getenv(
  "DEFAULT_INFOBOX_FIELDS", "title,content,urls,attributes,img_src,engine"
)
DEFAULT_SUGGESTION_LIMIT = int(os.getenv("DEFAULT_SUGGESTION_LIMIT", "5"))
DEFAULT_CONTENT_MAX_LENGTH = int(os.getenv("DEFAULT_CONTENT_MAX_LENGTH", "300"))
DEFAULT_DROP_EMPTY_FIELDS = os.getenv("DEFAULT_DROP_EMPTY_FIELDS", "true").lower() in (
  "1",
  "true",
  "yes",
  "on",
)

AGENT_MAX_RESULTS = int(os.getenv("AGENT_MAX_RESULTS", "5"))
AGENT_SNIPPET_MAX_LENGTH = int(os.getenv("AGENT_SNIPPET_MAX_LENGTH", "240"))
AGENT_INCLUDE_ANSWER_BOX = os.getenv("AGENT_INCLUDE_ANSWER_BOX", "true").lower() in (
  "1",
  "true",
  "yes",
  "on",
)
AGENT_INCLUDE_INFOBOX = os.getenv("AGENT_INCLUDE_INFOBOX", "true").lower() in (
  "1",
  "true",
  "yes",
  "on",
)
AGENT_INCLUDE_SUGGESTIONS = os.getenv(
  "AGENT_INCLUDE_SUGGESTIONS", "false"
).lower() in ("1", "true", "yes", "on")
AGENT_SUGGESTION_LIMIT = int(os.getenv("AGENT_SUGGESTION_LIMIT", "3"))
AGENT_INCLUDE_UNRESPONSIVE_ENGINES = os.getenv(
  "AGENT_INCLUDE_UNRESPONSIVE_ENGINES", "true"
).lower() in ("1", "true", "yes", "on")

RATE_LIMIT_QPS = 100
RATE_LIMIT_WINDOW_SECONDS = 1
_request_timestamps: Deque[float] = deque()

CONTROL_PARAMS = {
  "token",
  "type",
  "search_type",
  "response_mode",
  "max_results",
  "include_sections",
  "result_fields",
  "answer_fields",
  "infobox_fields",
  "suggestion_limit",
  "content_max_length",
  "drop_empty_fields",
}

SEARCH_TYPE_MAPPING = {
  "general": "general",
  "images": "images",
  "videos": "videos",
  "news": "news",
  "map": "map",
  "maps": "map",
  "music": "music",
  "it": "it",
  "science": "science",
  "files": "files",
  "social_media": "social media",
  "social-media": "social media",
  "social media": "social media",
}

app = FastAPI(title="SearXNG Gateway", version="1.0.0")


def verify_token(request: Request):
  auth = request.headers.get("Authorization", "")
  token = None

  if auth.startswith("Bearer "):
    token = auth[len("Bearer ") :].strip()

  if not token:
    token = request.headers.get("X-API-TOKEN") or request.query_params.get("token")

  if token != API_TOKEN:
    raise HTTPException(status_code=401, detail="Invalid or missing API token")


def check_rate_limit():
  now = time.time()
  cutoff = now - RATE_LIMIT_WINDOW_SECONDS

  while _request_timestamps and _request_timestamps[0] < cutoff:
    _request_timestamps.popleft()

  if len(_request_timestamps) >= RATE_LIMIT_QPS:
    raise HTTPException(status_code=429, detail="Rate limit exceeded")

  _request_timestamps.append(now)


def parse_csv(value: str | None) -> list[str]:
  if not value:
    return []
  return [item.strip() for item in value.split(",") if item.strip()]


def parse_bool(value: str | None, default: bool) -> bool:
  if value is None or value == "":
    return default
  return value.lower() in ("1", "true", "yes", "on")


def clip_text(value: Any, max_length: int) -> Any:
  if not isinstance(value, str) or max_length <= 0:
    return value
  if len(value) <= max_length:
    return value
  return value[: max_length - 3].rstrip() + "..."


def normalize_search_type(value: str | None) -> str | None:
  if not value:
    return None
  normalized = value.strip().lower()
  if normalized in SEARCH_TYPE_MAPPING:
    return SEARCH_TYPE_MAPPING[normalized]
  raise HTTPException(
    status_code=400,
    detail=(
      "Invalid type/search_type, expected one of: "
      "general, images, videos, news, map, music, it, science, files, social_media"
    ),
  )


def filter_item(
  item: dict[str, Any],
  fields: Iterable[str],
  *,
  content_max_length: int,
  drop_empty_fields: bool,
) -> dict[str, Any]:
  filtered: dict[str, Any] = {}
  for field in fields:
    if field not in item:
      continue

    value = item[field]
    if field in {"content", "answer"}:
      value = clip_text(value, content_max_length)

    if drop_empty_fields and value in ("", None, [], {}):
      continue

    filtered[field] = value

  return filtered


def first_non_empty(item: dict[str, Any], keys: Iterable[str]) -> Any:
  for key in keys:
    value = item.get(key)
    if value not in ("", None, [], {}):
      return value
  return None


def build_llm_response(
  data: dict[str, Any],
  *,
  query: str,
  max_results: int,
  include_sections: list[str],
  result_fields: list[str],
  answer_fields: list[str],
  infobox_fields: list[str],
  suggestion_limit: int,
  content_max_length: int,
  drop_empty_fields: bool,
) -> dict[str, Any]:
  payload: dict[str, Any] = {
    "query": query,
    "number_of_results": data.get("number_of_results", 0),
  }

  if "results" in include_sections:
    raw_results = data.get("results", [])[:max_results]
    payload["results"] = [
      {
        "rank": index + 1,
        **filter_item(
          item,
          result_fields,
          content_max_length=content_max_length,
          drop_empty_fields=drop_empty_fields,
        ),
      }
      for index, item in enumerate(raw_results)
    ]

  if "answers" in include_sections:
    raw_answers = data.get("answers", [])
    normalized_answers = []
    for answer in raw_answers[:max_results]:
      if isinstance(answer, dict):
        normalized_answers.append(
          filter_item(
            answer,
            answer_fields,
            content_max_length=content_max_length,
            drop_empty_fields=drop_empty_fields,
          )
        )
      else:
        normalized_answers.append({"answer": clip_text(answer, content_max_length)})
    payload["answers"] = normalized_answers

  if "infoboxes" in include_sections:
    raw_infoboxes = data.get("infoboxes", [])
    payload["infoboxes"] = [
      filter_item(
        item,
        infobox_fields,
        content_max_length=content_max_length,
        drop_empty_fields=drop_empty_fields,
      )
      for item in raw_infoboxes[:max_results]
      if isinstance(item, dict)
    ]

  if "suggestions" in include_sections:
    payload["suggestions"] = data.get("suggestions", [])[:suggestion_limit]

  payload["meta"] = {
    "response_mode": "llm",
    "result_count": len(payload.get("results", [])),
    "answer_count": len(payload.get("answers", [])),
    "infobox_count": len(payload.get("infoboxes", [])),
    "suggestion_count": len(payload.get("suggestions", [])),
    "unresponsive_engines": data.get("unresponsive_engines", []),
  }

  return payload


def build_agent_response(
  data: dict[str, Any],
  *,
  query: str,
  max_results: int,
  snippet_max_length: int,
  include_answer_box: bool,
  include_infobox: bool,
  include_suggestions: bool,
  suggestion_limit: int,
  include_unresponsive_engines: bool,
) -> dict[str, Any]:
  raw_results = data.get("results", [])[:max_results]
  results = []

  for index, item in enumerate(raw_results):
    if not isinstance(item, dict):
      continue

    result = {
      "rank": index + 1,
      "title": item.get("title"),
      "url": item.get("url"),
      "snippet": clip_text(item.get("content"), snippet_max_length),
      "source": first_non_empty(item, ("engine",)),
      "category": item.get("category"),
      "published_at": first_non_empty(item, ("publishedDate", "published_date")),
      "score": item.get("score"),
    }

    results.append({k: v for k, v in result.items() if v not in ("", None, [], {})})

  payload: dict[str, Any] = {
    "query": query,
    "results": results,
    "meta": {
      "response_mode": "agent",
      "result_count": len(results),
      "requested_max_results": max_results,
    },
  }

  if include_answer_box:
    answers = data.get("answers", [])
    normalized_answers = []
    for answer in answers[:max_results]:
      if isinstance(answer, dict):
        normalized = {
          "title": first_non_empty(answer, ("title",)),
          "answer": clip_text(
            first_non_empty(answer, ("answer", "content")),
            snippet_max_length,
          ),
          "url": answer.get("url"),
          "source": answer.get("engine"),
        }
        normalized_answers.append(
          {k: v for k, v in normalized.items() if v not in ("", None, [], {})}
        )
      else:
        normalized_answers.append(
          {"answer": clip_text(answer, snippet_max_length)}
        )
    payload["answer_box"] = normalized_answers

  if include_infobox:
    infoboxes = data.get("infoboxes", [])
    normalized_infoboxes = []
    for item in infoboxes[:max_results]:
      if not isinstance(item, dict):
        continue
      normalized = {
        "title": item.get("title"),
        "summary": clip_text(item.get("content"), snippet_max_length),
        "source": item.get("engine"),
        "url": first_non_empty(item, ("url",)),
        "links": item.get("urls"),
        "image": first_non_empty(item, ("img_src", "image")),
      }
      normalized_infoboxes.append(
        {k: v for k, v in normalized.items() if v not in ("", None, [], {})}
      )
    payload["infobox"] = normalized_infoboxes

  if include_suggestions:
    payload["suggestions"] = data.get("suggestions", [])[:suggestion_limit]

  if include_unresponsive_engines:
    payload["meta"]["unresponsive_engines"] = data.get("unresponsive_engines", [])

  return payload


async def fetch_searxng_response(request: Request, q: str) -> dict[str, Any]:
  params = dict(request.query_params)
  params["q"] = q
  params["format"] = "json"

  search_type = normalize_search_type(
    request.query_params.get("type")
    or request.query_params.get("search_type")
    or DEFAULT_SEARCH_TYPE
  )

  # 如果调用方没有显式传这些参数，则使用环境变量中的默认配置
  if "language" not in params and DEFAULT_LANGUAGE:
    params["language"] = DEFAULT_LANGUAGE

  if "locale" not in params and DEFAULT_LOCALE:
    params["locale"] = DEFAULT_LOCALE

  if "categories" not in params and search_type:
    params["categories"] = search_type

  if "categories" not in params and DEFAULT_CATEGORIES:
    params["categories"] = DEFAULT_CATEGORIES

  if "engines" not in params and DEFAULT_ENGINES:
    params["engines"] = DEFAULT_ENGINES

  if "region" not in params and DEFAULT_REGION:
    params["region"] = DEFAULT_REGION

  for control_param in CONTROL_PARAMS:
    params.pop(control_param, None)

  forwarded_headers = {}
  client_host = request.client.host if request.client else None
  if client_host:
    forwarded_headers["X-Forwarded-For"] = client_host
    forwarded_headers["X-Real-IP"] = client_host

  async with httpx.AsyncClient(timeout=20) as client:
    try:
      resp = await client.get(
        SEARXNG_SEARCH_URL, params=params, headers=forwarded_headers
      )
    except httpx.RequestError as e:
      raise HTTPException(status_code=502, detail=f"SearXNG backend error: {e}") from e

  try:
    data = resp.json()
  except JSONDecodeError:
    # 将 SearXNG 返回的非 JSON 错误透传一部分出来，方便排查
    snippet = resp.text[:200]
    raise HTTPException(
      status_code=502,
      detail=f"SearXNG backend returned non-JSON response (status {resp.status_code}): {snippet}",
    )

  return data


@app.get("/search")
async def search(
  request: Request, q: str, token_checked: None = Depends(verify_token)
):
  check_rate_limit()

  response_mode = request.query_params.get("response_mode") or DEFAULT_RESPONSE_MODE
  max_results = max(
    1,
    int(request.query_params.get("max_results") or DEFAULT_MAX_RESULTS),
  )
  include_sections = parse_csv(
    request.query_params.get("include_sections") or DEFAULT_INCLUDE_SECTIONS
  )
  result_fields = parse_csv(
    request.query_params.get("result_fields") or DEFAULT_RESULT_FIELDS
  )
  answer_fields = parse_csv(
    request.query_params.get("answer_fields") or DEFAULT_ANSWER_FIELDS
  )
  infobox_fields = parse_csv(
    request.query_params.get("infobox_fields") or DEFAULT_INFOBOX_FIELDS
  )
  suggestion_limit = max(
    0,
    int(request.query_params.get("suggestion_limit") or DEFAULT_SUGGESTION_LIMIT),
  )
  content_max_length = max(
    0,
    int(request.query_params.get("content_max_length") or DEFAULT_CONTENT_MAX_LENGTH),
  )
  drop_empty_fields = parse_bool(
    request.query_params.get("drop_empty_fields"),
    DEFAULT_DROP_EMPTY_FIELDS,
  )

  data = await fetch_searxng_response(request, q)

  if response_mode == "raw":
    return JSONResponse(status_code=200, content=data)

  if response_mode != "llm":
    raise HTTPException(
      status_code=400,
      detail="Invalid response_mode, expected one of: llm, raw",
    )

  payload = build_llm_response(
    data,
    query=q,
    max_results=max_results,
    include_sections=include_sections,
    result_fields=result_fields,
    answer_fields=answer_fields,
    infobox_fields=infobox_fields,
    suggestion_limit=suggestion_limit,
    content_max_length=content_max_length,
    drop_empty_fields=drop_empty_fields,
  )
  return JSONResponse(status_code=200, content=payload)


@app.get("/search/agent")
async def search_agent(
  request: Request, q: str, token_checked: None = Depends(verify_token)
):
  check_rate_limit()

  max_results = max(
    1,
    int(request.query_params.get("max_results") or AGENT_MAX_RESULTS),
  )
  snippet_max_length = max(
    0,
    int(
      request.query_params.get("snippet_max_length") or AGENT_SNIPPET_MAX_LENGTH
    ),
  )
  include_answer_box = parse_bool(
    request.query_params.get("include_answer_box"),
    AGENT_INCLUDE_ANSWER_BOX,
  )
  include_infobox = parse_bool(
    request.query_params.get("include_infobox"),
    AGENT_INCLUDE_INFOBOX,
  )
  include_suggestions = parse_bool(
    request.query_params.get("include_suggestions"),
    AGENT_INCLUDE_SUGGESTIONS,
  )
  suggestion_limit = max(
    0,
    int(request.query_params.get("suggestion_limit") or AGENT_SUGGESTION_LIMIT),
  )
  include_unresponsive_engines = parse_bool(
    request.query_params.get("include_unresponsive_engines"),
    AGENT_INCLUDE_UNRESPONSIVE_ENGINES,
  )

  data = await fetch_searxng_response(request, q)
  payload = build_agent_response(
    data,
    query=q,
    max_results=max_results,
    snippet_max_length=snippet_max_length,
    include_answer_box=include_answer_box,
    include_infobox=include_infobox,
    include_suggestions=include_suggestions,
    suggestion_limit=suggestion_limit,
    include_unresponsive_engines=include_unresponsive_engines,
  )
  return JSONResponse(status_code=200, content=payload)

