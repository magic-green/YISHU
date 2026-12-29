"""
云端 ASR 服务 — 多引擎路由 + 跨引擎 fallback
Engine 1: 火山引擎豆包语音识别 (Volcengine) — 极速 WebSocket
Engine 2: 阿里百炼 DashScope — 多 ASR 模型逐个尝试 (兜底)

调用链: Volcengine → DashScope 模型 A → B → C → 报告错误
"""

import os
import tempfile
import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from core.config import settings

_executor = ThreadPoolExecutor(max_workers=2)

# ── 阿里百炼 ASR 模型优先级队列 ──
# 按速度/质量排序，逐个尝试，成功即返回
DASHSCOPE_ASR_MODELS = [
    "paraformer-v2",     # 新版 Paraformer ✅ 可用
    "paraformer-v1",     # 当前使用的稳定版 ✅ 可用
    "qwen3-asr-flash",   # 最新最快（需单独开通）
]


# ====================================================================
# Engine 1: 阿里百炼 DashScope — 多模型路由
# ====================================================================

async def _upload_audio(audio_bytes: bytes, audio_format: str) -> str:
    """
    上传音频到阿里百炼临时存储，返回可访问的 OSS URL
    """
    import dashscope
    dashscope.api_key = settings.DASHSCOPE_API_KEY

    tmp = tempfile.mktemp(suffix=f".{audio_format}")
    with open(tmp, "wb") as f:
        f.write(audio_bytes)

    try:
        loop = asyncio.get_event_loop()
        upload_resp = await loop.run_in_executor(
            _executor,
            lambda: dashscope.Files.upload(file_path=tmp, purpose="inference"),
        )
        file_id = upload_resp["output"]["uploaded_files"][0]["file_id"]

        info_resp = await loop.run_in_executor(
            _executor,
            lambda: dashscope.Files.get(file_id=file_id),
        )
        url = info_resp["output"]["url"]
        return url
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass


async def _dashscope_transcribe(file_url: str, audio_format: str, model: str) -> dict:
    """
    阿里百炼语音识别（单模型）
    file_url: 已上传到 OSS 的音频 URL
    """
    if not settings.DASHSCOPE_API_KEY:
        return {"text": "", "error": "DASHSCOPE_API_KEY 未配置"}

    try:
        import dashscope
        from dashscope.audio.asr import Transcription

        dashscope.api_key = settings.DASHSCOPE_API_KEY

        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            _executor,
            lambda: Transcription().call(
                model=model,
                file_urls=[file_url],
                format=audio_format,
                sample_rate=16000,
            ),
        )

        text = ""
        if result is None:
            return {"text": "", "error": f"dashscope/{model}: 返回为空"}

        # TranscriptionResponse: output.results[].transcription_url → 独立 JSON
        if isinstance(result, dict):
            results = result.get("output", {}).get("results", [])
        elif hasattr(result, "output"):
            output = result.output
            results = output.get("results", []) if isinstance(output, dict) else []
        else:
            results = []

        for r_item in results:
            t_url = r_item.get("transcription_url") if isinstance(r_item, dict) else ""
            if t_url:
                try:
                    import urllib.request, json as _json
                    req = urllib.request.Request(t_url)
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        t_data = _json.loads(resp.read())
                    transcripts = t_data.get("transcripts", [])
                    for t in transcripts:
                        t_text = t.get("text", "")
                        if t_text:
                            text += t_text + " "
                except Exception:
                    pass  # 静默失败，用现有 text 字段兜底

        text = text.strip()
        if text:
            return {"text": text, "engine": f"dashscope/{model}"}
        return {"text": "", "error": f"dashscope/{model}: 识别结果为空"}

    except ImportError:
        return {"text": "", "error": "dashscope SDK 未安装 (pip install dashscope)"}
    except Exception as e:
        err = str(e)
        if settings.DASHSCOPE_API_KEY and settings.DASHSCOPE_API_KEY[:6] in err:
            err = err.replace(settings.DASHSCOPE_API_KEY, "***")
        return {"text": "", "error": f"dashscope/{model}: {err}"}


async def _dashscope_route(audio_bytes: bytes, audio_format: str) -> dict:
    """
    阿里百炼多模型路由
    1. 上传音频到 OSS
    2. 按 DASHSCOPE_ASR_MODELS 顺序逐个尝试，成功即返回
    """
    try:
        file_url = await _upload_audio(audio_bytes, audio_format)
    except Exception as e:
        return {"text": "", "engine": "", "error": f"dashscope: 上传失败 {str(e)}"}

    errors = []
    for model in DASHSCOPE_ASR_MODELS:
        result = await _dashscope_transcribe(file_url, audio_format, model)
        if result.get("text"):
            print(f"[CloudASR] OK {result['engine']} ({audio_format}): {result['text'][:80]}")
            return result
        errors.append(result.get("error", ""))
        print(f"[CloudASR] FAIL {model}")
    return {"text": "", "engine": "", "error": " | ".join(errors)}


# ====================================================================
# Engine 2: 火山引擎豆包语音识别 (Volcengine) — V3 WebSocket
# ====================================================================

_VOLC_WS_URL = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel"
_VOLC_RESOURCE_ID = "volc.bigasr.sauc.duration"


def _build_wav(pcm_data: bytes, sample_rate: int = 16000) -> bytes:
    """Wrap raw PCM 16bit mono into WAV with proper RIFF header."""
    import struct
    data_size = len(pcm_data)
    buf = bytearray(44)
    struct.pack_into('<4sI4s', buf, 0,
        b'RIFF', 36 + data_size, b'WAVE')
    struct.pack_into('<4sIHHIIHH', buf, 12,
        b'fmt ', 16, 1, 1, sample_rate, sample_rate * 2, 2, 16)
    struct.pack_into('<4sI', buf, 36, b'data', data_size)
    return bytes(buf) + pcm_data


def _make_volc_frame(body: bytes, msg_type: int = 0x01, flags: int = 0) -> bytes:
    """Build Volcengine V3 binary frame: 8B header + body.

    文档（豆包流式 ASR 协议）：
      Byte0: Protocol version(4b) | Header size(4b) → 0x11
      Byte1: Message type(4b) | Message type specific flags(4b)
             full request=0x01, audio=0x02, server resp=0x09, error=0x0F
             flags: 最后一包(负包)=0x10
      Byte2: Serialization(4b) | Compression(4b)  → 0x10 (JSON, no compression)
      Byte3: reserved → 0x00
      Payload size(4B 大端) + Payload
    """
    import struct
    b1 = (msg_type << 4) | (flags & 0x0F)
    return struct.pack(">BBH I", 0x11, b1, 0x10, len(body)) + body


async def _volcengine_transcribe(audio_bytes: bytes, audio_format: str, language: str = "zh") -> dict:
    """
    火山引擎豆包语音识别 — V3 WebSocket 协议
    Endpoint: /api/v3/sauc/bigmodel
    """
    import uuid
    import json
    import asyncio

    app_id = getattr(settings, "VOLCENGINE_ASR_APP_ID", "") or os.environ.get("VOLCENGINE_ASR_APP_ID", "")
    token = getattr(settings, "VOLCENGINE_ASR_TOKEN", "") or os.environ.get("VOLCENGINE_ASR_TOKEN", "")

    if not app_id or not token:
        return {"text": "", "error": "VOLCENGINE_ASR: 未配置（需 APP_ID + TOKEN）"}

    # Ensure WAV format
    if audio_bytes[:4] == b'RIFF':
        wav_data = audio_bytes
    else:
        # Wrap raw PCM in WAV header
        wav_data = _build_wav(audio_bytes)

    try:
        import websockets

        ws_headers = [
            ("X-Api-App-Key", app_id),
            ("X-Api-Access-Key", token),
            ("X-Api-Resource-Id", _VOLC_RESOURCE_ID),
            ("X-Api-Request-Id", str(uuid.uuid4())),
            ("X-Api-Sequence", "-1"),
        ]

        config = {
            "app": {"appid": app_id},
            "audio": {"format": "wav", "sample_rate": 16000},
            "request": {"model_name": "bigmodel", "enable_itn": True, "enable_punc": True},
        }
        config_frame = _make_volc_frame(json.dumps(config).encode(), msg_type=0x01)

        async with websockets.connect(
            _VOLC_WS_URL, additional_headers=ws_headers, open_timeout=10
        ) as ws:
            # 1) Send full client request (config)
            await ws.send(config_frame)
            resp = await asyncio.wait_for(ws.recv(), timeout=10)
            if len(resp) > 12:
                d = json.loads(resp[12:])
                if "error" in d:
                    return {"text": "", "error": f"volcengine: {d['error']}"}
            else:
                return {"text": "", "error": "volcengine: 配置响应异常"}

            # 2) Send audio in ~200ms chunks (协议要求 100-200ms/包)，最后一包标负包 flags=0x10
            #    16000Hz * 2 bytes * 0.2s = 6400 bytes/包
            CHUNK = 16000 * 2 * 2  # 200ms at 16k/16bit/mono
            data = wav_data[44:]  # 去掉 WAV 头，只发 PCM
            total = len(data)
            sent = 0
            while sent < total:
                chunk = data[sent:sent + CHUNK]
                is_last = (sent + CHUNK) >= total
                await ws.send(_make_volc_frame(chunk, msg_type=0x02, flags=0x10 if is_last else 0))
                sent += CHUNK

            # 3) Read results (server 响应含 4 字节 sequence，payload 从 12 字节后)
            result_text = ""
            while True:
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=15)
                    if len(msg) <= 12:
                        continue
                    d = json.loads(msg[12:])
                    text = d.get("result", {}).get("text", "")
                    if text:
                        result_text = text
                    if d.get("audio_info", {}).get("duration", 0) > 0:
                        break
                except asyncio.TimeoutError:
                    break
                except websockets.ConnectionClosed:
                    break

            if result_text:
                return {"text": result_text.strip(), "engine": "volcengine"}
            return {"text": "", "error": "volcengine: 识别结果为空"}

    except ImportError:
        return {"text": "", "error": "websockets 库未安装 (pip install websockets)"}
    except Exception as e:
        return {"text": "", "error": f"volcengine: {str(e)}"}


# ====================================================================
# Public API
# ====================================================================

async def cloud_speech_to_text(
    audio_bytes: bytes,
    audio_format: str = "wav",
    sample_rate: int = 16000,
    language: str = "zh",
) -> dict:
    """
    多模型 + 双引擎云端 ASR

    调用链:
      DashScope qwen3-asr-flash → paraformer-v2 → paraformer-v1 → 全部失败
        →  火山引擎豆包 (Volcengine)  →  全部失败 → 返回错误

    Args:
        audio_bytes: 音频原始数据
        audio_format: 音频格式 (wav/mp3/ogg/webm 等)
        sample_rate: 采样率

    Returns:
        成功: {"text": "...", "engine": "dashscope/qwen3-asr-flash|dashscope/paraformer-v2|...|volcengine", "error": ""}
        失败: {"text": "", "error": "...", "engine": ""}
    """
    errors = []

    # --- Engine 1: 阿里百炼多模型路由 (DashScope，已开通可用，~1.7s) ---
    result = await _dashscope_route(audio_bytes, audio_format)
    if result.get("text"):
        return result
    errors.append(result.get("error", "dashscope: 未知错误"))

    # --- Engine 2: 火山引擎豆包 (WebSocket，协议分包待完善，先作兜底) ---
    try:
        result = await asyncio.wait_for(
            _volcengine_transcribe(audio_bytes, audio_format, language=language),
            timeout=10,
        )
        if result.get("text"):
            print(f"[CloudASR] OK Volcengine ({audio_format}): {result['text'][:80]}")
            return result
        errors.append(result.get("error", "volcengine: 未知错误"))
    except asyncio.TimeoutError:
        errors.append("volcengine: 超时")
    errors.append(result.get("error", "dashscope: 全部模型失败"))

    return {"text": "", "engine": "", "error": " | ".join(errors)}
