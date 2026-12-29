"""
ASR 服务层 - faster-whisper 双模式实现

方案一：文件转写 transcribe_file / transcribe_bytes
方案二：实时语音识别（sounddevice + webrtcvad VAD）

backend: faster-whisper (CTranslate2) → openai-whisper (备选)
"""
import os
import tempfile
import threading
import asyncio
import collections
import logging
from pathlib import Path
from typing import Optional, Callable, List, Generator
from zhconv import convert as zh_convert

logger = logging.getLogger(__name__)

_FFMPEG_DIRS = [r"C:\ffmpeg\bin", r"C:\ffmpeg"]
for _d in _FFMPEG_DIRS:
    if os.path.isdir(_d) and _d not in os.environ.get("PATH", ""):
        os.environ["PATH"] = _d + ";" + os.environ.get("PATH", "")
        break

_whisper_model = None
_whisper_backend = None
_whisper_lock = threading.Lock()


def get_whisper_backend() -> str:
    """Return the current ASR backend name (safe for cross-module use)."""
    return _whisper_backend


def _get_whisper_model():
    global _whisper_model, _whisper_backend
    if _whisper_model is not None:
        return _whisper_model

    with _whisper_lock:
        # Double-check after acquiring lock
        if _whisper_model is not None:
            return _whisper_model

        import os
        # 本地项目目录优先：JS-companion/models/faster-whisper-medium（已下载）
        # LocalSystem 服务的 ~ 是系统目录，不查 ~/.cache；改用项目内目录
        _proj_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        local_model_dir = os.path.join(_proj_root, "models", "faster-whisper-medium")
        model_path = local_model_dir if os.path.isdir(local_model_dir) else "Systran/faster-whisper-base"

        os.environ["HF_DATASETS_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"

        # ── Tier 1: faster-whisper (本地项目目录优先, GPU 加速) ──
        try:
            from faster_whisper import WhisperModel
            print(f"[ASR] Loading faster-whisper {model_path} ...")
            # GPU 优先（快 10 倍且绕过 CPU cudnn 崩溃）；GPU 不可用降级 CPU
            try:
                _whisper_model = WhisperModel(model_path, device="cuda", compute_type="float16",
                                              local_files_only=True)
                _whisper_backend = "faster-gpu"
                print(f"[ASR] faster-whisper loaded on GPU")
            except Exception as gpu_e:
                print(f"[ASR] GPU load failed ({gpu_e}), falling back to CPU")
                _whisper_model = WhisperModel(model_path, device="cpu", compute_type="int8",
                                              local_files_only=True)
                _whisper_backend = "faster"
                print(f"[ASR] faster-whisper loaded on CPU")
            return _whisper_model
        except Exception as e:
            print(f"[ASR] faster-whisper failed: {e}")

        # ── Tier 2: openai-whisper (本地缓存优先) ──
        try:
            import whisper
            print("[ASR] Loading openai-whisper tiny (offline)...")
            cache_dir = os.path.expanduser("~/.cache/whisper")
            if os.path.exists(cache_dir):
                tiny_dir = os.path.join(cache_dir, "tiny.pt")
                if os.path.exists(tiny_dir):
                    _whisper_model = whisper.load_model("tiny", download_root=cache_dir)
                else:
                    _whisper_model = whisper.load_model("tiny")
            else:
                _whisper_model = whisper.load_model("tiny")
            _whisper_backend = "openai"
            print("[ASR] openai-whisper loaded OK")
            return _whisper_model
        except Exception as e:
            print(f"[ASR] openai-whisper failed: {e}")

        # ── Tier 3: 云端 DashScope (API 直连) ──
        print("[ASR] Local models unavailable, will use cloud ASR only")
        _whisper_backend = "cloud-only"
        return None


def _wav_to_numpy_manual(path):
    """手动 RIFF 解析 wav → float32 numpy(16k mono)。能救回 fmt 头损坏的 wav。

    背景：部分客户端写 WAV 头时用字节反转写 16 位字段，
    fmt 块的 format/channels/blockAlign/bitsPerSample 全被写成 0（坏头）。
    stdlib wave.open 会拒绝(unknown format: 0)。手动解析忽略 fmt 损坏，
    按手表真实格式(16k/mono/16bit)读取 data 块 → 能救回。返回 None 表示非 wav。
    """
    import numpy as np
    with open(path, "rb") as f:
        data = f.read()
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    # 遍历 chunks；fmt 损坏时默认按 16k/mono/16bit（手表录音格式）
    sample_rate, channels, bits = 16000, 1, 16
    payload = b""
    i = 12
    while i + 8 <= len(data):
        cid = data[i:i + 4]
        csize = int.from_bytes(data[i + 4:i + 8], "little")
        i += 8
        cdata = data[i:i + csize]
        i += csize + (csize & 1)  # chunk 按 2 字节对齐
        if cid == b"fmt " and len(cdata) >= 16:
            if int.from_bytes(cdata[0:2], "little") == 1:  # 只认 PCM；损坏(0)保留默认值
                channels = int.from_bytes(cdata[2:4], "little")
                sample_rate = int.from_bytes(cdata[4:8], "little")
                bits = int.from_bytes(cdata[14:16], "little")
        elif cid == b"data":
            payload = cdata
            break
    if not payload or bits != 16:
        return None
    arr = np.frombuffer(payload, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        arr = arr.reshape(-1, channels).mean(axis=1)
    return arr


def _load_audio_to_numpy(audio_input):
    """音频文件 → float32 numpy 数组(16k mono)，绕过 PyAV 解码。

    faster-whisper 文件路径输入会走内部 decode_audio → PyAV(av/stream.pyd)，
    已确认对坏头 wav 必现原生崩溃(access violation)。numpy 数组输入完全绕过
    PyAV。wav 优先 stdlib wave；损坏头用 _wav_to_numpy_manual 救回；非 wav 用
    ffmpeg CLI 转 16k mono。返回 None 表示解码失败（调用方不再回退 PyAV）。
    """
    import io
    import wave
    import subprocess
    import numpy as np
    try:
        if isinstance(audio_input, np.ndarray):
            return audio_input
        if not isinstance(audio_input, str) or not os.path.exists(audio_input):
            return None
        logger.info(f"[ASR] numpy decode start: {os.path.basename(audio_input)}")
        if audio_input.lower().endswith(".wav"):
            # 1) stdlib wave 正常解
            try:
                with wave.open(audio_input, "rb") as w:
                    ch = w.getnchannels()
                    raw = w.readframes(w.getnframes())
                arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                if ch > 1:
                    arr = arr.reshape(-1, ch).mean(axis=1)
                logger.info(f"[ASR] numpy decode done: {arr.shape[0]} samples")
                return arr
            except Exception as e:
                logger.warning(f"[ASR] stdlib wave 拒绝({e})，尝试手动 RIFF 救回")
                arr = _wav_to_numpy_manual(audio_input)
                if arr is not None:
                    logger.info(f"[ASR] numpy decode done (manual rescue): {arr.shape[0]} samples")
                    return arr
                return None
        # 非 wav → ffmpeg CLI 转 16k mono wav 再解
        result = subprocess.run(
            [r'C:\ffmpeg\bin\ffmpeg.exe', '-i', audio_input,
             '-f', 'wav', '-ac', '1', '-ar', '16000', '-'],
            capture_output=True, check=True, timeout=30)
        with wave.open(io.BytesIO(result.stdout), "rb") as w:
            raw = w.readframes(w.getnframes())
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        logger.info(f"[ASR] numpy decode done (ffmpeg): {arr.shape[0]} samples")
        return arr
    except Exception as e:
        logger.warning(f"[ASR] numpy decode failed: {e}")
        return None


def _transcribe_with_model(
    audio_input,
    language: Optional[str] = None,
    beam_size: int = 1,
    vad_filter: bool = False,
):
    """统一转写入口，audio_input 可以是文件路径或 numpy 数组"""
    model = _get_whisper_model()
    if model is None:
        return "", _whisper_backend or "unknown"

    # numpy 数组喂 whisper，绕过 faster-whisper 内部 PyAV 解码（av/stream.pyd 必现崩溃）
    audio = _load_audio_to_numpy(audio_input)
    if audio is None:
        # 解码失败：不再回退文件路径(PyAV 崩溃点)。转写失败远比进程崩溃可接受
        logger.warning(f"[ASR] audio decode failed, skip transcribe: {audio_input}")
        return "", _whisper_backend

    def _run():
        if "faster" in (_whisper_backend or ""):
            logger.info(f"[ASR] whisper transcribe start ({_whisper_backend}, input={type(audio).__name__}, lang={language})")
            segments, info = model.transcribe(
                audio,
                language=language,
                beam_size=beam_size,
                vad_filter=vad_filter,
            )
            text = " ".join([seg.text for seg in segments]).strip()
            logger.info(f"[ASR] whisper transcribe done: {len(text)} chars")
        else:
            result = model.transcribe(audio, language=language)
            text = result.get("text", "").strip()
        return text

    try:
        text = _run()
        return text, _whisper_backend
    except Exception as e:
        logger.warning(f"[ASR] Transcribe error: {e}")
        global _whisper_model
        _whisper_model = None
        model = _get_whisper_model()
        if model:
            try:
                text = _run()
                return text, _whisper_backend
            except Exception as retry_error:
                logger.warning(f"[ASR] Retry failed: {retry_error}")
                return "", _whisper_backend
        return "", _whisper_backend


def _detect_audio_format(data: bytes) -> str:
    """Detect audio format from magic bytes for cloud ASR."""
    if len(data) < 4:
        return 'wav'
    if data[:4] == b'RIFF':
        return 'wav'
    if data[:4] == b'OggS':
        return 'ogg'
    if data[:4] == b'\x1aE\xdf\xa3':
        return 'webm'
    if data[:4] == b'fLaC':
        return 'flac'
    return 'wav'  # assume raw — Volcengine wraps in WAV


def _decode_to_wav(audio_bytes: bytes, afmt: str) -> bytes:
    """
    Decode non-WAV audio to 16kHz mono WAV using ffmpeg.
    Returns WAV bytes, or empty bytes on failure.
    """
    import subprocess
    try:
        result = subprocess.run(
            [r'C:\ffmpeg\bin\ffmpeg.exe', '-i', 'pipe:0',
             '-f', 'wav', '-ac', '1', '-ar', '16000', '-'],
            input=audio_bytes, capture_output=True, check=True, timeout=30)
        return result.stdout
    except Exception as e:
        print(f"[ASR] ffmpeg decode failed: {e}")
        return b''


# ============================================================
# 方案一：文件转写
# ============================================================

def transcribe_file(
    audio_path: str,
    language: Optional[str] = None,
    beam_size: int = 1,
    vad_filter: bool = False,
) -> dict:
    """
    从音频文件转写文本
    
    Args:
        audio_path: 音频文件路径（支持 mp3 / wav / webm / ogg / flac 等）
        language: 强制语言（"zh", "de", "en", None=auto）
        beam_size: 搜索宽度（1-5，越大越准但越慢）
        vad_filter: 是否启用 VAD 预处理
    
    Returns:
        {"text": str, "backend": str}
    
    Example:
        result = transcribe_file("audio.mp3", language="zh", beam_size=3)
        print(result["text"])
    """
    if not os.path.exists(audio_path):
        return {"error": f"File not found: {audio_path}", "text": "", "backend": None}

    text, backend = _transcribe_with_model(
        audio_path, language=language, beam_size=beam_size, vad_filter=vad_filter
    )

    # 中文识别结果转简体（Whisper 有时输出繁体）
    if language and language.startswith('zh'):
        text = zh_convert(text, 'zh-hans')

    return {"text": text, "backend": backend}


async def transcribe_bytes(
    audio_bytes: bytes,
    language: Optional[str] = None,
    beam_size: int = 1,
) -> dict:
    """
    从内存中的音频 bytes 转写文本（Web API 场景）

    引擎优先级：云端 ASR（Volcengine → DashScope）→ 本地 Whisper（兜底）

    Args:
        audio_bytes: 音频数据
        language: 强制语言
        beam_size: 搜索宽度（仅本地 Whisper 生效）

    Returns:
        {"text": str, "backend": str}
    """
    if not audio_bytes or len(audio_bytes) < 100:
        return {"error": "Audio too short", "text": "", "backend": None}

    # 处理 "auto" 语言代码（faster-whisper 不接受 "auto"）
    if language == "auto":
        language = None

    print(f"[ASR] audio size: {len(audio_bytes)} bytes, lang: {language}")

    afmt = _detect_audio_format(audio_bytes)

    # Step 1: Transcode to WAV for cloud ASR (webm/ogg → ffmpeg → WAV)
    wav_for_cloud = audio_bytes if afmt == 'wav' else _decode_to_wav(audio_bytes, afmt)
    if wav_for_cloud:
        try:
            from capabilities.perception.cloud_asr_service import cloud_speech_to_text
            cloud_result = await asyncio.wait_for(
                cloud_speech_to_text(wav_for_cloud, audio_format='wav', language=language or "zh"),
                timeout=15,
            )
            if cloud_result.get("text"):
                text = cloud_result["text"].strip()
                engine = cloud_result.get("engine", "cloud")
                print(f"[ASR] Cloud: '{text}' (engine: {engine})")
                if language and language.startswith('zh'):
                    text = zh_convert(text, 'zh-hans')
                return {"text": text, "backend": engine}
            print(f"[ASR] Cloud empty, using local Whisper")
        except asyncio.TimeoutError:
            print("[ASR] Cloud timed out (>5s), using local Whisper")
        except ImportError:
            print("[ASR] cloud_asr_service not available, using local Whisper")
        except Exception as e:
            print(f"[ASR] Cloud error: {e}, using local Whisper")
    else:
        print("[ASR] Transcode failed, using local Whisper")

    # Step 2: Local Whisper
    # 后缀必须匹配实际音频格式，否则 whisper 用 ffmpeg 按错误格式解码 → 识别为空
    if afmt == 'wav':
        _suffix = '.wav'
    elif afmt == 'mp3':
        _suffix = '.mp3'
    elif afmt == 'ogg':
        _suffix = '.ogg'
    else:
        _suffix = '.webm'
    tmp_path = tempfile.mktemp(suffix=_suffix)
    with open(tmp_path, "wb") as f:
        f.write(audio_bytes)

    text, backend = _transcribe_with_model(
        tmp_path, language=language, beam_size=beam_size
    )

    try:
        os.remove(tmp_path)
    except:
        pass

    print(f"[ASR] Local result: '{text}' (backend: {backend})")

    # 中文识别结果转简体（Whisper 有时输出繁体）
    if language and language.startswith('zh'):
        text = zh_convert(text, 'zh-hans')

    return {"text": text, "backend": backend}


# ============================================================
# 方案二：实时语音识别（sounddevice + VAD）
# ============================================================

class EnergyVAD:
    """纯 Python 能量检测 VAD，零依赖，无需编译"""

    def __init__(self, aggressiveness: int = 2):
        self.aggressiveness = aggressiveness
        # 不同激进程度对应的能量阈值（aggressiveness 越大越不敏感）
        self._thresholds = {0: 150, 1: 300, 2: 500, 3: 1000}

    def is_speech(self, frame_bytes: bytes, sample_rate: int = 16000) -> bool:
        import numpy as np
        audio = np.frombuffer(frame_bytes, dtype=np.int16).astype(np.float32)
        rms = np.sqrt(np.mean(audio ** 2))
        threshold = self._thresholds.get(self.aggressiveness, 500)
        return rms > threshold


class RealtimeASR:
    """
    本地实时麦克风语音识别

    使用 sounddevice 捕获麦克风音频，VAD 做语音活动检测，
    faster-whisper 做实时转写。

    VAD 优先级：webrtcvad（需编译安装）→ 纯 Python 能量检测（默认可用）

    Example:
        def on_transcription(text):
            print(f"识别: {text}")

        asr = RealtimeASR(on_transcription)
        asr.start()
        # ... 说话 ...
        asr.stop()
    """
    SAMPLE_RATE = 16000
    FRAME_DURATION_MS = 30
    FRAME_SIZE = int(SAMPLE_RATE * FRAME_DURATION_MS / 1000)
    SILENCE_TIMEOUT_SEC = 1.5

    def __init__(
        self,
        callback: Callable[[str], None],
        language: Optional[str] = None,
        silence_timeout: float = 1.5,
        vad_aggressiveness: int = 2,
    ):
        self.callback = callback
        self.language = language
        self.SILENCE_TIMEOUT_SEC = silence_timeout
        self.vad_aggressiveness = vad_aggressiveness

        self._stream = None
        self._running = False
        self._audio_queue = collections.deque()
        self._speech_frames: List[bytes] = []
        self._is_speaking = False
        self._silence_frames = 0
        self._model_loaded = False

    def _init_components(self):
        import sounddevice as sd
        import numpy as np

        self.sd = sd
        self.np = np

        # 优先使用 webrtcvad（更精准），不可用则回退到纯 Python 能量检测
        self.vad = None
        try:
            import webrtcvad
            self.vad = webrtcvad.Vad(self.vad_aggressiveness)
            print("[RealtimeASR] VAD: webrtcvad")
        except ImportError:
            self.vad = EnergyVAD(self.vad_aggressiveness)
            print("[RealtimeASR] VAD: 纯Python能量检测 (pip install webrtcvad 可获更精准效果)")

        self._model_loaded = True

    def _audio_callback(self, indata, frames, time_info, status):
        if status:
            print(f"[RealtimeASR] Audio status: {status}")
        self._audio_queue.append(bytes(indata))

    def _process_audio(self):
        while self._running:
            if not self._audio_queue:
                import time as _time
                _time.sleep(0.01)
                continue

            try:
                frame = self._audio_queue.popleft()
            except:
                import time as _time
                _time.sleep(0.01)
                continue

            is_speech = self.vad.is_speech(frame, self.SAMPLE_RATE)

            if is_speech:
                self._speech_frames.append(frame)
                self._silence_frames = 0
                if not self._is_speaking:
                    self._is_speaking = True
                    print("[RealtimeASR] Voice detected")
            else:
                if self._is_speaking:
                    self._silence_frames += 1
                    silence_sec = self._silence_frames * (self.FRAME_DURATION_MS / 1000)
                    if silence_sec >= self.SILENCE_TIMEOUT_SEC:
                        print("[RealtimeASR] Silence timeout, processing...")
                        self._transcribe_speech()
                        self._speech_frames = []
                        self._is_speaking = False

    def _transcribe_speech(self):
        if not self._speech_frames:
            return

        raw = b"".join(self._speech_frames)
        audio = self.np.frombuffer(raw, dtype=self.np.int16).astype(self.np.float32) / 32768.0

        text, _ = _transcribe_with_model(
            audio,
            language=self.language,
            beam_size=3,
            vad_filter=False,
        )

        if text:
            self.callback(text)

    def start(self):
        if not self._model_loaded:
            self._init_components()

        _get_whisper_model()

        self._running = True

        self._stream = self.sd.RawInputStream(
            samplerate=self.SAMPLE_RATE,
            blocksize=self.FRAME_SIZE,
            channels=1,
            dtype="int16",
            callback=self._audio_callback,
        )
        self._stream.start()
        print("[RealtimeASR] Listening... (Ctrl+C to stop)")

        self._thread = threading.Thread(target=self._process_audio, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._stream:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        print("[RealtimeASR] Stopped")


def run_realtime_demo(language: str = "zh"):
    """命令行实时 ASR 演示"""
    def on_result(text: str):
        print(f"\n>>> {text}\n")

    asr = RealtimeASR(callback=on_result, language=language)
    try:
        asr.start()
        import time
        while True:
            time.sleep(0.1)
    except KeyboardInterrupt:
        print("\nStopping...")
        asr.stop()


if __name__ == "__main__":
    import sys
    lang = sys.argv[1] if len(sys.argv) > 1 else "zh"
    run_realtime_demo(lang)
