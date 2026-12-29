"""LLM 双通道（本地 Ollama / 云端 DeepSeek）· 选路 + 降级 + 留痕

为什么要有这一层，而不是各处直接 `LLMService.with_config`：
    1. 「两条路都要有」落在代码上 = **一条路挂了另一条能接上**，
       而不是两个写死的 if。降级顺序要按**任务**定，不能一刀切。
    2. 每用户的隐私/成本诉求不同（有人要求全程离线），所以要能按 app 强制通道。
    3. 出了质量问题必须能回答「这条事件是哪个模型抽的」——留痕表 `memoir_llm_calls`。

选路策略（`TASK_POLICY`）：
    2026-11-28 按 owner 口径改为：转写在电脑本地跑 ASR（不走 LLM），
    其余 LLM 任务（抽取 / 成文 / 文风）**统一走云端 DeepSeek**。
    原先 extract 本地优先的设计已废弃——LLMService.with_config() 并不真的
    改变 chat() 的平台选择（chat 遍历全局 PLATFORMS），"lane=local" 只是标签，
    实际可能由阿里/GLM/火山答话，导致同一批事件模型不一致、回归不可比。
    现在通过 platform_id 把 DeepSeek 排到最前；allow_fallback=False 禁止切到
    GLM 等其它平台（B15），DeepSeek 429 时等待重试，仍失败则显式报错。
    local lane 保留用于显式调试（policy="local"），不再进入默认链路。

通道选择优先级（高 → 低）：
    显式 policy 参数  >  环境变量 MEMOIR_LLM_POLICY  >  TASK_POLICY[task]
    每条道连续失败 3 次进入 300s 冷却，冷却中直接跳过（除非被强制指定）。
"""
import asyncio
import os
import time
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import MemoirLlmCall

# ── 总开关 ──────────────────────────────────────────────────────────────
# 默认关闭。改成 1 之前必须先把「口述原文外发云端」这条隐私边界定下来。
LLM_ENABLED = (
    os.getenv("MEMOIR_LLM_ENABLED", "0") == "1"
    or os.getenv("MEMOIR_EXTRACT_ENABLED", "0") == "1"
)
GLOBAL_POLICY = os.getenv("MEMOIR_LLM_POLICY", "").strip().lower()  # auto/local/cloud
# 云端平台（B15：硬绑定，不静默降级到 GLM）。owner 口径：DeepSeek 余额充足。
PREFERRED_PLATFORM = os.getenv("MEMOIR_LLM_PLATFORM", "deepseek").strip().lower()
# 429/限流时的等待重试秒数（逗号分隔，最多试列表长度次；超出仍失败则显式报错）
_RATE_WAITS = [int(x) for x in os.getenv("MEMOIR_LLM_429_WAIT", "20,60").split(",")
               if x.strip().isdigit()]
_RATE_HINTS = ("429", "rate limit", "ratelimit", "限流", "limit exceeded",
               "setlimitexceeded", "too many requests")

LANE_LOCAL = "local"
LANE_CLOUD = "cloud"

TASK_POLICY: Dict[str, List[str]] = {
    "extract": [LANE_CLOUD],
    "compose": [LANE_CLOUD],
}

# 冷却参数
_COOL_AFTER = 3
_COOL_SECONDS = 300
_PROBE_TTL = 60

_state: Dict[str, Dict[str, Any]] = {
    LANE_LOCAL: {"fail": 0, "cool_until": 0.0, "probe_at": 0.0, "probe_ok": None},
    LANE_CLOUD: {"fail": 0, "cool_until": 0.0, "probe_at": 0.0, "probe_ok": None},
}


def lane_config(lane: str) -> Dict[str, Any]:
    """取一条通道的配置（延迟读 settings，避免模块级 import 时依赖配置就绪）。"""
    if lane == LANE_LOCAL:
        return {
            "api_base": os.getenv("OLLAMA_BASE", "http://localhost:11434/v1").rstrip("/"),
            "api_key": os.getenv("OLLAMA_API_KEY", "ollama"),
            "model": os.getenv("MEMOIR_LOCAL_MODEL", "qwen2.5:7b-32k"),
            "timeout": float(os.getenv("MEMOIR_LOCAL_TIMEOUT", "240")),
        }
    from core.config import settings
    return {
        "api_base": settings.MEMOIR_LLM_API_BASE or settings.LLM_API_BASE,
        "api_key": settings.MEMOIR_LLM_API_KEY or settings.LLM_API_KEY,
        "model": settings.MEMOIR_LLM_MODEL or settings.LLM_MODEL,
        "timeout": float(os.getenv("MEMOIR_CLOUD_TIMEOUT", "120")),
    }


def resolve_order(task: str, policy: Optional[str] = None) -> List[str]:
    """算出这次调用该按什么顺序试哪几条道。"""
    p = (policy or GLOBAL_POLICY or "auto").strip().lower()
    if p in (LANE_LOCAL, LANE_CLOUD):
        return [p]
    return list(TASK_POLICY.get(task, [LANE_CLOUD, LANE_LOCAL]))


def _is_rate_limit(err: Exception) -> bool:
    s = str(err).lower()
    return any(k in s for k in _RATE_HINTS)


def _in_cooldown(lane: str) -> bool:
    return time.time() < _state[lane]["cool_until"]


def _mark_ok(lane: str) -> None:
    _state[lane]["fail"] = 0
    _state[lane]["probe_ok"] = True
    _state[lane]["probe_at"] = time.time()


def _mark_fail(lane: str) -> None:
    st = _state[lane]
    st["fail"] += 1
    if st["fail"] >= _COOL_AFTER:
        st["cool_until"] = time.time() + _COOL_SECONDS
        st["fail"] = 0


async def _probe_local(timeout: float = 2.0) -> bool:
    """本机 Ollama 探活：GET /v1/models。失败不抛，只返回 False。"""
    import httpx
    base = lane_config(LANE_LOCAL)["api_base"].rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as c:
            r = await c.get(f"{base}/models",
                            headers={"Authorization": f"Bearer {lane_config(LANE_LOCAL)['api_key']}"})
            return r.status_code == 200
    except Exception:
        return False


async def _probe(lane: str) -> bool:
    st = _state[lane]
    now = time.time()
    if st["probe_ok"] is not None and now - st["probe_at"] < _PROBE_TTL:
        return bool(st["probe_ok"])
    ok = await _probe_local() if lane == LANE_LOCAL else True  # 云端不做探活（费钱）
    st["probe_ok"], st["probe_at"] = ok, now
    return ok


async def chat(
    task: str,
    messages: List[Dict[str, str]],
    *,
    pair_id: Optional[int] = None,
    job_id: Optional[str] = None,
    policy: Optional[str] = None,
    temperature: float = 0.7,
    max_tokens: int = 2000,
    session: Optional[AsyncSession] = None,
    model: Optional[str] = None,
) -> Dict[str, Any]:
    """按策略选路调用，失败自动降级。返回 {text, lane, model, latency_ms, fallback_from}

    model 传了就**硬钉**这个模型（LLMService 只走拥有该模型的平台，失败不换模型）。
    写长文必须钉 "deepseek-chat"：flash 是推理模型，思考会吃光 max_tokens，
    正文还没开始就被截断，表现为「空回复 finish_reason=length」（2026-12-01 实测）。
    """
    if not LLM_ENABLED:
        raise RuntimeError(
            "回忆录 LLM 已关闭：设置 MEMOIR_LLM_ENABLED=1 后重启服务才允许把口述原文送模型。"
        )

    from capabilities.shared.llm_service import LLMService

    order = resolve_order(task, policy)
    forced = len(order) == 1
    prompt_chars = sum(len(m.get("content") or "") for m in messages)
    # B2：系统提示词（模板）sha1 留痕，回归时能按版本筛
    import hashlib
    sys_text = next((m.get("content") or "" for m in messages
                     if m.get("role") == "system"), "")
    if not sys_text:
        sys_text = "\n".join((m.get("content") or "") for m in messages)
    prompt_sha1 = hashlib.sha1(sys_text.encode("utf-8")).hexdigest()

    tried: List[Dict[str, Any]] = []
    for idx, lane in enumerate(order):
        if not forced and _in_cooldown(lane):
            tried.append({"lane": lane, "skipped": "cooldown"})
            continue

        if lane == LANE_LOCAL and not forced:
            if not await _probe(LANE_LOCAL):
                tried.append({"lane": lane, "skipped": "local_unreachable"})
                continue

        cfg = lane_config(lane)
        t0 = time.time()
        try:
            llm = LLMService.with_config(
                api_base=cfg["api_base"], api_key=cfg["api_key"], model=cfg["model"]
            )
            # B15：禁止跨平台降级（DeepSeek 429 不再静默换 GLM）；限流等待重试
            waits = list(_RATE_WAITS) if lane == LANE_CLOUD else []
            while True:
                try:
                    text = await asyncio.wait_for(
                        # read_timeout 必须显式传：LLMService 默认 10s（给交互路径的快速失败），
                        # 回忆录动辄几百字输出，10s 必被 ReadTimeout 杀掉（且该异常 str() 为空，
                        # 日志里只剩 "ReadTimeout: "，非常难查）。
                        llm.chat(messages=messages, temperature=temperature,
                                 max_tokens=max_tokens, model=model,
                                 read_timeout=cfg["timeout"],
                                 platform_id=PREFERRED_PLATFORM,
                                 allow_fallback=False),
                        timeout=cfg["timeout"] + 5,
                    )
                    break
                except Exception as e:
                    if _is_rate_limit(e) and waits:
                        wait = waits.pop(0)
                        tried.append({"lane": lane, "rate_limited": wait})
                        await asyncio.sleep(wait)
                        continue
                    raise
            if not text or not str(text).strip():
                raise RuntimeError("空回复")
            latency = int((time.time() - t0) * 1000)
            _mark_ok(lane)

            # 记录**真正答话的**模型：LLMService 内部会跨平台故障转移（配置的 endpoint
            # 挂了就换 deepseek/glm），只记 cfg["model"] 会让人以为闭掉的 endpoint 还在工作。
            actual_model = cfg["model"]
            used: Dict[str, Any] = {}      # 先兜底，import 失败时下面取 token 不会 NameError
            try:
                from capabilities.shared.llm_service import get_last_used
                used = get_last_used()
                if used.get("model"):
                    actual_model = f"{used.get('platform', '')}/{used['model']}".strip("/")
            except Exception:
                pass

            # 一次 get_last_used 同时拿「谁答的」和「用了多少 token」。
            # LLMService 内部故障转移会换平台/模型，只靠 cfg 判断会记错。
            usage = dict(used)
            tokens = {
                "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                "completion_tokens": int(usage.get("completion_tokens") or 0),
                "total_tokens": int(usage.get("total_tokens") or 0),
            }
            # 🔴 截断必须报出来（2026-12-01）：finish_reason=length 意味着输出被
            # max_tokens 硬切，JSON 大概率不完整。原先这个信号只存在底层的
            # _last_used 里没人读，上层把「半截结果」当成功，最后 0 事件也算 done。
            truncated = usage.get("finish_reason") == "length"
            await _log(session, pair_id, job_id, task, lane, actual_model, True,
                       latency, prompt_chars, len(str(text)), tokens=tokens,
                       fallback_from=order[0] if idx > 0 else None,
                       prompt_sha1=prompt_sha1)
            return {
                "text": text,
                "lane": lane,
                "model": actual_model,
                "requested_model": cfg["model"],
                "latency_ms": latency,
                "tokens": tokens,
                "truncated": truncated,
                "finish_reason": usage.get("finish_reason"),
                "fallback_from": order[0] if idx > 0 else None,
                "tried": tried,
            }
        except Exception as e:
            latency = int((time.time() - t0) * 1000)
            _mark_fail(lane)
            tried.append({"lane": lane, "error": f"{type(e).__name__}: {e}"})
            await _log(session, pair_id, job_id, task, lane, cfg["model"], False,
                       latency, prompt_chars, 0, error=str(e)[:500],
                       prompt_sha1=prompt_sha1)
            if forced:
                raise RuntimeError(f"{lane} 通道调用失败（已强制指定，不降级）：{e}") from e

    raise RuntimeError(f"所有 LLM 通道均不可用：{tried}")


async def _log(session: Optional[AsyncSession], pair_id, job_id, task, lane, model,
               ok: bool, latency_ms: int, prompt_chars: int, reply_chars: int,
               fallback_from: Optional[str] = None, error: Optional[str] = None,
               tokens: Optional[Dict[str, int]] = None,
               prompt_sha1: Optional[str] = None) -> None:
    if session is None:
        return
    try:
        tk = tokens or {}
        session.add(MemoirLlmCall(
            id=uuid.uuid4().hex, pair_id=pair_id, job_id=job_id, task=task, lane=lane,
            model=model, ok=1 if ok else 0, latency_ms=latency_ms,
            prompt_chars=prompt_chars, reply_chars=reply_chars,
            prompt_tokens=int(tk.get("prompt_tokens") or 0),
            completion_tokens=int(tk.get("completion_tokens") or 0),
            total_tokens=int(tk.get("total_tokens") or 0),
            fallback_from=fallback_from, error=error, prompt_sha1=prompt_sha1,
        ))
        await session.flush()
    except Exception:
        # 留痕失败绝不能影响主流程
        pass


def tokens_add(*items: Optional[Dict[str, int]]) -> Dict[str, int]:
    """把多次 LLM 调用的 token 累加成一份（成文可能主写 + 补写 + 分段）。"""
    out = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    for it in items:
        if not it:
            continue
        for k in out:
            out[k] += int(it.get(k) or 0)
    return out


def tokens_label(tokens: Optional[Dict[str, int]], model: Optional[str] = None) -> str:
    """给用户看的单行说明，如「DeepSeek 原生/deepseek-flash · 3,214 token（入 2,501 / 出 713）」。"""
    tk = tokens or {}
    total = int(tk.get("total_tokens") or 0)
    if not total:
        return "本次未拿到 token 统计（模型未返回 usage）"
    who = f"{model} · " if model else ""
    return (f"{who}{total:,} token（输入 {int(tk.get('prompt_tokens') or 0):,} / "
            f"输出 {int(tk.get('completion_tokens') or 0):,}）")


async def status() -> Dict[str, Any]:
    """给后台看的通道状态。"""
    local_cfg = lane_config(LANE_LOCAL)
    cloud_cfg = lane_config(LANE_CLOUD)
    local_up = await _probe_local()
    return {
        "llm_enabled": LLM_ENABLED,
        "global_policy": GLOBAL_POLICY or "auto",
        "task_policy": TASK_POLICY,
        "preferred_platform": PREFERRED_PLATFORM,
        "allow_fallback": False,
        "rate_limit_waits": _RATE_WAITS,
        "lanes": {
            LANE_LOCAL: {
                "reachable": local_up,
                "model": local_cfg["model"],
                "api_base": local_cfg["api_base"],
                "cooldown": max(0, int(_state[LANE_LOCAL]["cool_until"] - time.time())),
                "consecutive_fail": _state[LANE_LOCAL]["fail"],
            },
            LANE_CLOUD: {
                "reachable": not _in_cooldown(LANE_CLOUD),
                "configured": bool(cloud_cfg["api_base"] and cloud_cfg["api_key"]),
                "model": cloud_cfg["model"],
                "cooldown": max(0, int(_state[LANE_CLOUD]["cool_until"] - time.time())),
                "consecutive_fail": _state[LANE_CLOUD]["fail"],
            },
        },
    }
