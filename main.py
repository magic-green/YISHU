"""忆述 YISHU · 独立后端入口。

只包含忆述（回忆录）内核：
  · /memoir                    网页工作台
  · /api/ai/memoir/*           忆述主接口（录音/抽取/时间线/成书/排版导出）
  · /api/memoir/admin/*        管理端接口（JWT）
  · /static/*                  静态资源

启动：
  cd yishu
  uvicorn main:app --host 127.0.0.1 --port 8001
"""
from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from core.config import settings
from core.database import close_db, init_db

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"


def _owner_pair() -> int:
    """网页工作台（无 APP 凭证）默认归属的 pair，可用 MEMOIR_OWNER_PAIR 覆盖。"""
    try:
        return int(os.getenv("MEMOIR_OWNER_PAIR", "1"))
    except ValueError:
        return 1


@asynccontextmanager
async def lifespan(app: FastAPI):
    print(f"[START] {settings.APP_NAME} v{settings.APP_VERSION}")
    await init_db()
    print("[OK] Database initialized")

    # 后台任务 worker（串行消费 memoir_jobs；失败不影响主服务启动）
    try:
        from modules.ai.memoir import worker as memoir_worker
        memoir_worker.start()
    except Exception as e:  # noqa: BLE001
        print(f"[WARN] MemoirWorker start failed: {e}")

    yield

    print("[EXIT] Shutting down...")
    try:
        from modules.ai.memoir import worker as memoir_worker
        await memoir_worker.stop()
    except Exception:
        pass
    await close_db()


app = FastAPI(title=settings.APP_NAME, version=settings.APP_VERSION, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── 账号归属收口（APP 凭证优先；无凭证只允许主用户 pair）──────────────
#   · 带 X-Memoir-Token：按凭证解析出的 pair_id 覆盖 query/body；凭证无效直接 401。
#   · 不带 token：只允许 owner pair（MEMOIR_OWNER_PAIR，默认 1），
#     其他 pair 一律 401；没传 pair_id 的请求默认收口到 owner pair。
@app.middleware("http")
async def memoir_token_scope(request: Request, call_next):
    path = request.url.path
    if not path.startswith("/api/ai/memoir/") or path.startswith("/api/ai/memoir/account/"):
        return await call_next(request)

    token = request.headers.get("x-memoir-token")
    owner_pair = _owner_pair()

    acc = None
    if token:
        try:
            from core.database import AsyncSessionLocal
            from modules.ai.memoir import apps as memoir_apps
            async with AsyncSessionLocal() as db:
                acc = await memoir_apps.resolve_by_token(db, token)
        except Exception:
            acc = None
        if not acc:
            return JSONResponse(status_code=401,
                                content={"detail": "凭证无效或已停用，请重新登录"})
        q = dict(request.query_params)
        if "pair_id" in q or request.method in ("POST", "PUT", "PATCH", "DELETE"):
            q["pair_id"] = str(acc.pair_id)
            request.scope["query_string"] = urlencode(q).encode("utf-8")
        if request.method in ("POST", "PUT", "PATCH"):
            ctype = request.headers.get("content-type", "")
            if "application/json" in ctype:
                raw = await request.body()
                if raw:
                    try:
                        data = json.loads(raw)
                    except Exception:
                        data = None
                    if isinstance(data, dict) and "pair_id" in data:
                        data["pair_id"] = acc.pair_id
                        new_raw = json.dumps(data).encode("utf-8")
                        request._body = new_raw
                        headers = {k: v for k, v in request.scope["headers"]
                                   if k != b"content-length"}
                        headers[b"content-length"] = str(len(new_raw)).encode()
                        request.scope["headers"] = list(headers.items())
        from modules.ai.memoir import bookbuild as _bookbuild
        _bt = _bookbuild.use_pair(acc.pair_id)
        try:
            return await call_next(request)
        finally:
            _bookbuild.reset_pair(_bt)

    raw_body = b""
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        ctype = request.headers.get("content-type", "")
        if "application/json" in ctype:
            raw_body = await request.body()
    pid = request.query_params.get("pair_id")
    if pid is None and raw_body:
        try:
            data = json.loads(raw_body)
            if isinstance(data, dict) and "pair_id" in data:
                pid = data.get("pair_id")
        except Exception:
            pass
    q = dict(request.query_params)
    if pid is None:
        q["pair_id"] = str(owner_pair)
    else:
        try:
            pid_int = int(pid)
        except (TypeError, ValueError):
            return JSONResponse(status_code=422,
                                content={"detail": "pair_id 必填且必须为正整数"})
        if pid_int != owner_pair:
            return JSONResponse(status_code=401,
                                content={"detail": "需要登录凭证：请用 APP 登录后的账号访问"})
    request.scope["query_string"] = urlencode(q).encode("utf-8")
    from modules.ai.memoir import bookbuild as _bookbuild
    _bt = _bookbuild.use_pair(owner_pair)
    try:
        return await call_next(request)
    finally:
        _bookbuild.reset_pair(_bt)


# ── 路由注册 ───────────────────────────────────────────────────────────
from modules.ai.router_memoir import router as memoir_router  # noqa: E402
from modules.ai.router_memoir_admin import router as memoir_admin_router  # noqa: E402

app.include_router(memoir_router)
app.include_router(memoir_admin_router)


# ── 静态资源与页面 ─────────────────────────────────────────────────────
static_dir = WEB_DIR / "static"
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


@app.get("/")
async def index():
    return RedirectResponse(url="/memoir", status_code=302)


@app.get("/memoir")
async def memoir_page():
    page = WEB_DIR / "templates" / "memoir.html"
    if page.exists():
        return FileResponse(str(page))
    return JSONResponse(status_code=404, content={"detail": "memoir.html 不存在"})


@app.get("/health")
async def health():
    return {"ok": True, "app": settings.APP_NAME, "version": settings.APP_VERSION}
