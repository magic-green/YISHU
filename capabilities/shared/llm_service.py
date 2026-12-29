"""
LLM 统一调用服务 — 多平台多模型路由故障转移

路由策略（owner 口径：除录音转写/ASR 外，全部 LLM 默认走 DeepSeek）：
1. 平台层：DeepSeek 软优先（默认）；火山 / 阿里 / 智谱 / QClaw 仅作故障兜底
2. 模型层：每个平台内部按权重轮换；DeepSeek 内 deepseek-flash 权重最高
3. 429 限流 → 标记当前平台冷却 1min → 尝试下一个平台
4. 平台级错误 → 标记平台冷却 15min → 切换到下一个平台
5. 显式传 platform_id 可覆盖默认；传空串 "" 可恢复全局优先级（调试用）

忆述各个生成环节统一使用此服务。
录音转写本地 whisper/Vosk，不经过本服务；转写后的文本纠错 / 抽取 / 成文 / 对话都经过这里。

代码位置：services/llm_service.py
"""
import json
import logging
import os
import time
import random
from typing import List, Dict, AsyncGenerator, Optional, Any
from datetime import timedelta
from core.config import settings
from core.logger import logger

# ── 冷却时间配置 ──────────────────────────────────────
COOLOFF_429 = 60           # 模型级 429 冷却 1 min（快速切换到备用平台）
COOLOFF_ERROR = 120         # 模型级错误冷却 2 min
COOLOFF_PLATFORM = 900      # 平台级全失效冷却 15 min

# 限流关键词 — 命中任一则冷却整个平台
_RATE_LIMIT_KEYWORDS = ("429", "SetLimitExceeded", "limit exceeded", "rate limit",
                        "quota", "paused", "TooManyRequests")

# 🔴 默认平台（owner 口径）：除录音转写/ASR 外，全后端 LLM 默认 DeepSeek。
# 这是"软优先"：DeepSeek 限流或故障时仍按原故障转移顺序兜底，
# 避免单一平台抖动导致整个后端不可用。显式 platform_id 可覆盖；空串 "" 恢复全局顺序。
DEFAULT_PLATFORM_ID = "deepseek"


# ── 多平台多模型配置 ──────────────────────────────────
# 主平台为任意 OpenAI 兼容端点（默认 DeepSeek），配置来自环境变量。
# 其它平台仅当设置了对应 API Key 时才会作为故障兜底被启用。


def _default_models() -> List[Dict[str, Any]]:
    seen = set()
    models: List[Dict[str, Any]] = []
    for name, weight in ((settings.LLM_MODEL, 20), ("deepseek-chat", 10),
                         ("deepseek-reasoner", 1)):
        if name and name not in seen:
            seen.add(name)
            models.append({"model": name, "weight": weight})
    return models


PLATFORMS: List[Dict[str, Any]] = [{
    "id": "deepseek",
    "name": "主模型（OpenAI 兼容）",
    "base_url": settings.LLM_API_BASE,
    "api_key": settings.LLM_API_KEY,
    "priority": 1,
    "models": _default_models(),
}]

if settings.DASHSCOPE_API_KEY:
    PLATFORMS.append({
        "id": "dashscope",
        "name": "阿里百炼",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "api_key": settings.DASHSCOPE_API_KEY,
        "priority": 2,
        "models": [
            {"model": "qwen-plus", "weight": 20},
            {"model": "qwen-turbo", "weight": 15},
            {"model": "qwen-long", "weight": 10},
        ],
    })

_zhipu_key = os.getenv("ZHIPU_API_KEY", "")
if _zhipu_key:
    PLATFORMS.append({
        "id": "zhipu",
        "name": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "api_key": _zhipu_key,
        "priority": 3,
        "models": [
            {"model": "glm-4-flash", "weight": 20},
            {"model": "glm-4", "weight": 15},
            {"model": "glm-4-plus", "weight": 10},
        ],
    })


# ── QClaw 本地网关（走 QClaw 积分池；可选平台，priority 靠后 = 故障转移兜底）──
def _maybe_add_qclaw_platform() -> None:
    """本机有 QClaw（OpenClaw 系）网关就追加为可选平台。

    - 端点：`http://127.0.0.1:<gateway.port>/v1`（OpenAI 兼容，仅 loopback，不出网）
    - model = `openclaw/<agentId>`（实际模型走 `agents.defaults.model.primary`＝ QClaw 积分池）
    - ⚠️ 实测 ~30s/次（agent turn 开销）且 `usage` 返回 0（扣多少积分只能看 QClaw 后台）
      → 适合**低频调用**（T3 归组/归宽这类），别用于逐窗抽取。
    - 🔴 密钥**现读** `~/.qclaw/openclaw.json`（不落盘、不打印）。
    """
    p = os.path.expanduser("~/.qclaw/openclaw.json")
    try:
        with open(p, encoding="utf-8") as f:
            cfg = json.load(f)
        tok = cfg["gateway"]["auth"]["token"]
        port = int(cfg["gateway"]["port"])
        ags = (cfg.get("agents") or {}).get("list") or []
        agent = str(ags[0].get("id") or "main") if ags else "main"
        PLATFORMS.append({
            "id": "qclaw",
            "name": "QClaw 本地（积分）",
            "base_url": f"http://127.0.0.1:{port}/v1",
            "api_key": tok,
            "priority": 9,
            "models": [{"model": f"openclaw/{agent}", "weight": 20}],
        })
    except Exception as exc:  # noqa: BLE001 —— 没装 QClaw 就跳过
        logging.getLogger(__name__).info(f"[llm] QClaw 平台未启用: {type(exc).__name__}")


_maybe_add_qclaw_platform()


# ── 运行时状态（每个模型的冷却时间）────────────────────
# key = "platform_id:model_name", value = cooldown_until timestamp
_model_cooldowns: Dict[str, float] = {}
_platform_cooldowns: Dict[str, float] = {}

# ── 实际使用的模型（降级可见性）────────────────────────
# 故障转移会**静默降级**（如 DeepSeek 402 → 智谱 glm-4-flash）：调用方只拿到文本，
# 不知道是哪个模型答的 → 用户只会觉得"代理变笨了"。这里记下最后一次成功的平台/模型，
# 供上层回传展示 + 弱模型白名单判定。
_last_used: Dict[str, Any] = {}


def get_last_used() -> Dict[str, Any]:
    """最后一次成功调用实际使用的 {"platform", "model", "prompt_tokens",
    "completion_tokens", "total_tokens"}；无则空 dict。token 拿不到时为 0。"""
    return dict(_last_used)


def last_used_label() -> str:
    """人类可读标签，如「智谱 GLM/glm-4-flash」；无则空串。"""
    if not _last_used:
        return ""
    return f"{_last_used.get('platform', '')}/{_last_used.get('model', '')}".strip("/")

# ── 动态优先级：记住上次成功的平台 ──────────────────────
_PREFERRED_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "llm_preferred.json")


def _load_preferred() -> Optional[str]:
    try:
        with open(_PREFERRED_FILE, "r") as f:
            data = json.load(f)
            return data.get("preferred")
    except Exception:
        return None


def _save_preferred(platform_id: str):
    try:
        os.makedirs(os.path.dirname(_PREFERRED_FILE), exist_ok=True)
        with open(_PREFERRED_FILE, "w") as f:
            json.dump({"preferred": platform_id, "updated_at": time.time()}, f)
    except Exception as e:
        logger.warning(f"[LLM] Failed to save preferred platform: {e}")


def _reorder_platforms():
    """启动时根据上次成功的平台重排优先级"""
    preferred = _load_preferred()
    if preferred:
        platforms_map = {p["id"]: p for p in PLATFORMS}
        if preferred in platforms_map:
            others = [p for p in PLATFORMS if p["id"] != preferred]
            PLATFORMS[:] = [platforms_map[preferred]] + others
            logger.info(f"[LLM] Preferred platform loaded: {preferred} (moved to #1)")


# 启动时执行一次重排
_reorder_platforms()

# 🔴 loopback 端点（如 QClaw 本地网关 127.0.0.1:44931）**绝不能走代理**：
#    Windows 上 httpx trust_env 会读**注册表里的系统代理**（shell 里 unset 环境变量没用），
#    127.0.0.1 的请求被代理拦下 → 502 空响应。这里强制把 loopback 写进 NO_PROXY。
for _k in ("NO_PROXY", "no_proxy"):
    _cur = os.environ.get(_k, "")
    if "127.0.0.1" not in _cur:
        os.environ[_k] = (_cur + "," if _cur else "") + "127.0.0.1,localhost"


def _now() -> float:
    return time.time()


def _is_model_available(platform_id: str, model_name: str) -> bool:
    key = f"{platform_id}:{model_name}"
    return _model_cooldowns.get(key, 0) < _now()


def _is_platform_available(platform_id: str) -> bool:
    return _platform_cooldowns.get(platform_id, 0) < _now()


def _cool_model(platform_id: str, model_name: str, seconds: int):
    key = f"{platform_id}:{model_name}"
    _model_cooldowns[key] = _now() + seconds


def _cool_platform(platform_id: str, seconds: int):
    _platform_cooldowns[platform_id] = _now() + seconds


#: 弱模型集合：会明显拉低分析质量（篇幅短、爱复述、不守指令）。
#: 分析路径传 avoid_weak=True 时优先避开；若该平台只剩弱模型则回退不硬失败。
_WEAK_MODELS = {m.strip() for m in
                os.environ.get("YISHU_WEAK_MODELS", "glm-4-flash,qwen-turbo").split(",")
                if m.strip()}


def _select_model(platform: dict, avoid_weak: bool = False) -> Optional[str]:
    """按权重从平台中选一个可用模型。

    avoid_weak（2026-11-21，Claude 第 5 项）：分析路径应避开 glm-4-flash / qwen-turbo
    这类弱模型——它们撑不住"结论—依据—推断—建议"的结构，容易把 prompt 当正文输出。
    """
    available = [m for m in platform["models"] if _is_model_available(platform["id"], m["model"])]
    if not available:
        return None
    if avoid_weak:
        strong = [m for m in available if m["model"] not in _WEAK_MODELS]
        if strong:
            available = strong
    weights = [m["weight"] for m in available]
    return random.choices([m["model"] for m in available], weights=weights, k=1)[0]


# ── HTTP 调用 ──────────────────────────────────────────

# 共享 HTTP 客户端：Windows 上每次新建 httpx.AsyncClient 会同步初始化 SSL（实测阻塞
# 事件循环 1.3~2.2s），对话/抽取每条 LLM 调用都被拖慢。全局复用同一客户端并保持长连接。
_HTTP_CLIENT = None


def _http_client():
    global _HTTP_CLIENT
    if _HTTP_CLIENT is None:
        import httpx
        _HTTP_CLIENT = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=120.0, write=5.0, pool=5.0),
            trust_env=False,
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )
    return _HTTP_CLIENT


async def _call_api_stream(base_url: str, api_key: str, model: str,
                           messages: list, temperature: float, max_tokens: int):
    """流式 API 调用，yield chunks。"""
    import httpx
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {"model": model, "messages": messages, "temperature": temperature,
               "max_tokens": max_tokens, "stream": True}

    client = _http_client()
    async with client.stream("POST", f"{base_url}/chat/completions",
                             headers=headers, json=payload,
                             timeout=httpx.Timeout(connect=10.0, read=60.0, write=10.0, pool=5.0)) as resp:
        if resp.status_code != 200:
            body = await resp.aread()
            raise RuntimeError(f"LLM API {resp.status_code}: {body[:300]}")
        async for line in resp.aiter_lines():
            if not line.strip() or not line.startswith("data: "):
                continue
            data_str = line[6:]
            if data_str == "[DONE]":
                break
            try:
                data = json.loads(data_str)
                content = data["choices"][0].get("delta", {}).get("content", "")
                if content:
                    yield content
            except Exception:
                continue


async def _call_api(base_url: str, api_key: str, model: str,
                    messages: list, temperature: float, max_tokens: int,
                    read_timeout: float = 10.0) -> str:
    """非流式 API 调用，返回完整文本。

    read_timeout 是非流式请求的整体等待上限（服务端要生成完才回包）。
    默认 10s 是给交互路径留的快速失败余量；**推理模型 + 长输出必须显式调大**，
    否则会在生成途中被 ReadTimeout 杀掉（该异常 str() 为空，报错看不到原因）。
    """
    import httpx
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}

    client = _http_client()
    resp = await client.post(
        f"{base_url}/chat/completions", headers=headers, json=payload,
        timeout=httpx.Timeout(connect=5.0, read=read_timeout, write=5.0, pool=3.0),
    )
    if resp.status_code != 200:
        body = await resp.aread()
        raise RuntimeError(f"LLM API {resp.status_code}: {body[:300]}")
    data = resp.json()
    # 记录本次真实 token 用量（OpenAI 兼容接口都有 usage；拿不到就留 0，不猜）。
    # 忆述成文后要给用户展示"这次用了多少 token"，这里是最靠近响应的抓取点。
    usage = data.get("usage") or {}
    if isinstance(usage, dict):
        _last_used["prompt_tokens"] = int(usage.get("prompt_tokens") or 0)
        _last_used["completion_tokens"] = int(usage.get("completion_tokens") or 0)
        _last_used["total_tokens"] = int(usage.get("total_tokens") or 0)
    msg = (data.get("choices") or [{}])[0].get("message") or {}
    content = msg.get("content")
    # finish_reason 必须留下：content 非空但被 max_tokens 硬切时（finish_reason=length），
    # 调用方拿到的是**半截 JSON**，之前完全看不出来 —— 忆述 30 分钟录音抽取
    # 就是这么「成功」返回 0 条事件的（2026-12-01）。
    finish = (data.get("choices") or [{}])[0].get("finish_reason")
    _last_used["finish_reason"] = finish
    # 空 content 也算失败：让上层故障转移换下一个模型重试。
    # 背景（2026-11-21）：deepseek-flash 对「长 system + 结构化 JSON 归纳」偶发返回空串，
    # 原先当成功返回，调用方只看到「空回复」，且不会再换模型 —— 蒸馏画像连续卡死。
    if not content or not str(content).strip():
        # 🔴 2026-11-21（Claude 第 5 项）：推理模型 content 可能为空，内容在 reasoning_content。
        #   ⚠️ 实测：finish_reason=length 时 reasoning_content 只是**未收尾的思考过程**
        #   （如 'The user says "..." which means ...'），直接返回给用户比空回复更糟。
        #   故只在「非截断」情况下回退；截断时判失败，交给上层故障转移换模型重试。
        if finish != "length":
            rc = msg.get("reasoning_content") or msg.get("reasoning")
            if rc and str(rc).strip():
                logger.warning(
                    f"[LLM] {model} content 为空，回退 reasoning_content（{len(str(rc))} 字）")
                return str(rc)
        raise RuntimeError(
            f"LLM 空回复（finish_reason={finish}, model={model}"
            f"{'，推理吃光 max_tokens' if finish == 'length' else ''}）")
    return content


# ── 公开接口 ──────────────────────────────────────────

class LLMService:
    """LLM 统一调用服务（多平台多模型路由故障转移，默认 DeepSeek 软优先）。

    所有模块统一使用此服务，通过 chat() / chat_stream() 调用。
    录音转写不走这里；其余 LLM 任务默认 DeepSeek。
    忆述通过 with_config() 指定独立模型。

    代码位置：services/llm_service.py
    """

    def __init__(self):
        self.api_base = settings.LLM_API_BASE
        self.api_key = settings.LLM_API_KEY
        self.model = settings.LLM_MODEL

    @classmethod
    def with_config(cls, api_base: str = None, api_key: str = None, model: str = None) -> "LLMService":
        """创建独立配置的实例（用于指定独立模型/端点的场景）。"""
        inst = cls()
        if api_base:
            inst.api_base = api_base
        if api_key:
            inst.api_key = api_key
        if model:
            inst.model = model
        return inst

    async def chat(self, messages, system_prompt=None, temperature=0.7, max_tokens=2000,
                   model: str = None, read_timeout: float = None,
                   avoid_weak: bool = False, platform_id: str = None,
                   allow_fallback: bool = True) -> str:
        """非流式调用，多平台故障转移。

        model 指定时（如 "deepseek-flash"）只走拥有该模型的平台、只用这一个模型，
        且不因该模型冷却而跳过——失败即抛异常，不降级到别的模型。
        用于要求批次内模型一致的批处理（记忆回填）。不指定则保持原有的
        权重轮换 + 多平台兜底。

        platform_id 指定时（如 "deepseek"）把该平台排到最前，**其余平台保留为兜底**。
        不传时默认就是 "deepseek"（见 DEFAULT_PLATFORM_ID）：除录音转写/ASR 外，
        判断 / 抽取 / 成文 / 对话默认全部走 DeepSeek；DeepSeek 限流或故障时仍能兜底，
        不会因为单一平台抖动让全后端不可用。
        显式传 platform_id 可覆盖默认；传空串 "" 可恢复全局优先级（仅调试用）。
        与 model 的区别：model 是硬钉死，platform_id 是软优先。两个参数可叠加。
        """
        if system_prompt:
            messages = [{"role": "system", "content": system_prompt}] + messages

        if platform_id is None:
            platform_id = DEFAULT_PLATFORM_ID

        # 每次调用前清掉上一次的 finish_reason，避免失败/流式路径把旧值留给调用方
        _last_used["finish_reason"] = None

        platforms = [{**p, "models": [dict(m) for m in p["models"]]} for p in PLATFORMS]
        for _p in platforms:
            if _p["id"] == "deepseek":
                if self.api_base:
                    _p["base_url"] = self.api_base
                if self.api_key:
                    _p["api_key"] = self.api_key
                _known = {m["model"] for m in _p["models"]}
                for _m in (self.model, model):
                    if _m and _m not in _known:
                        _known.add(_m)
                        _p["models"].append({"model": _m, "weight": 100})
        if platform_id:
            if not allow_fallback:
                # B15：只走指定平台，禁止静默切换到别的平台/模型（回忆录 lane 用）
                platforms = [p for p in platforms if p["id"] == platform_id]
                if not platforms:
                    raise RuntimeError(f"平台 {platform_id!r} 不存在，且不允许降级")
            platforms.sort(key=lambda p: 0 if p["id"] == platform_id else 1)

        last_err = None
        fails: list[str] = []      # 每个平台的失败原因，最后一次性抛出来（别互相盖住）
        for platform in platforms:
            if model and model not in {m["model"] for m in platform["models"]}:
                continue
            if not _is_platform_available(platform["id"]):
                continue
            if not platform.get("api_key"):
                continue

            chosen = model or _select_model(platform, avoid_weak=avoid_weak)
            if not chosen:
                # 该平台所有模型都在冷却
                _cool_platform(platform["id"], COOLOFF_PLATFORM)
                logger.warning(f"[LLM] All models on {platform['name']} cooling; platform marked {COOLOFF_PLATFORM}s")
                continue

            try:
                kwargs = {"read_timeout": read_timeout} if read_timeout else {}
                result = await _call_api(
                    platform["base_url"], platform["api_key"], chosen,
                    messages, temperature, max_tokens, **kwargs,
                )
                # 成功：记住这个平台，下次优先用
                if platform["id"] != _load_preferred():
                    _save_preferred(platform["id"])
                # 记录实际使用的模型（降级可见性：让上层知道是谁答的）
                _last_used.update({"platform": platform["name"], "model": chosen,
                                   "platform_id": platform["id"]})
                # 🔴 2026-11-20：每次调用都打一条统一日志。原先只在「平台变化」时打，
                #    连续同平台时日志里看不到本次是谁答的，容易被误判为「静默降级」。
                logger.info(
                    "[LLM] used=%s/%s temp=%s max_tokens=%s",
                    platform["name"], chosen, temperature, max_tokens,
                )
                return result
            except RuntimeError as e:
                last_err = e
                fails.append(f"{platform['name']}/{chosen}: {e}")
                err_str = str(e).lower()
                if any(kw.lower() in err_str for kw in _RATE_LIMIT_KEYWORDS):
                    _cool_platform(platform["id"], COOLOFF_429)
                    logger.warning(f"[LLM] Rate limit {platform['name']}/{chosen}; platform cooled {COOLOFF_429}s")
                else:
                    _cool_model(platform["id"], chosen, COOLOFF_ERROR)
                    logger.warning(f"[LLM] error {platform['name']}/{chosen}: {e}; cool {COOLOFF_ERROR}s")
                continue
            except Exception as e:
                last_err = e
                fails.append(f"{platform['name']}/{chosen}: {type(e).__name__}: {e}")
                _cool_model(platform["id"], chosen, COOLOFF_ERROR)
                # 带上类型名：httpx 的超时异常 str() 为空，只打 {e} 会是一片空白
                logger.warning(f"[LLM] {platform['name']}/{chosen} {type(e).__name__}: {e!r}; cool {COOLOFF_ERROR}s")
                continue

        if last_err is None:
            raise RuntimeError(f"LLM 无可用后端（钉死模型={model!r}，平台均被跳过或冷却）")
        # 🔴 2026-12-01：**每个平台的失败原因都要带出来**。
        # 原来只抛最后一个平台的错误，结果 DeepSeek「思考吃光 max_tokens」被
        # 智谱 glm-4 的「余额不足 1113」盖住，排查时一路误判成 DeepSeek 没余额。
        raise RuntimeError(
            "LLM 所有后端均失败：" + " | ".join(fails[-4:])
            if fails else f"LLM 所有后端均失败: {type(last_err).__name__}: {last_err}"
        )

    async def chat_stream(self, messages, system_prompt=None, temperature=0.7, max_tokens=2000,
                          platform_id: str = None):
        """流式调用，多平台故障转移；默认同样 DeepSeek 软优先。"""
        if system_prompt:
            messages = [{"role": "system", "content": system_prompt}] + messages

        if platform_id is None:
            platform_id = DEFAULT_PLATFORM_ID

        # 每次调用前清掉上一次的 finish_reason，避免失败/流式路径把旧值留给调用方
        _last_used["finish_reason"] = None

        platforms = [{**p, "models": [dict(m) for m in p["models"]]} for p in PLATFORMS]
        for _p in platforms:
            if _p["id"] == "deepseek":
                if self.api_base:
                    _p["base_url"] = self.api_base
                if self.api_key:
                    _p["api_key"] = self.api_key
        if platform_id:
            platforms.sort(key=lambda p: 0 if p["id"] == platform_id else 1)

        last_err = None
        for platform in platforms:
            if not _is_platform_available(platform["id"]):
                continue
            if not platform.get("api_key"):
                continue

            model = _select_model(platform)
            if not model:
                _cool_platform(platform["id"], COOLOFF_PLATFORM)
                continue

            try:
                async for chunk in _call_api_stream(
                    platform["base_url"], platform["api_key"], model,
                    messages, temperature, max_tokens,
                ):
                    yield chunk
                # 成功：记住这个平台
                if platform["id"] != _load_preferred():
                    _save_preferred(platform["id"])
                _last_used.update({"platform": platform["name"], "model": model,
                                   "platform_id": platform["id"]})
                logger.info(
                    "[LLM] used(stream)=%s/%s temp=%s max_tokens=%s",
                    platform["name"], model, temperature, max_tokens,
                )
                return
            except RuntimeError as e:
                last_err = e
                err_str = str(e).lower()
                if any(kw.lower() in err_str for kw in _RATE_LIMIT_KEYWORDS):
                    _cool_platform(platform["id"], COOLOFF_429)
                    logger.warning(f"[LLM] Rate limit {platform['name']}/{model}; platform cooled {COOLOFF_429}s")
                else:
                    _cool_model(platform["id"], model, COOLOFF_ERROR)
                    logger.warning(f"[LLM] error {platform['name']}/{model}: {e}; cool {COOLOFF_ERROR}s")
                continue
            except Exception as e:
                last_err = e
                _cool_model(platform["id"], model, COOLOFF_ERROR)
                continue

        raise RuntimeError(f"LLM 所有后端均失败: {last_err}")


# ── 单例 ──
llm_service = LLMService()
