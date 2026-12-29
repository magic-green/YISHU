"""
Perception 适配器 — ASR/VAD/CloudASR → 能力接口
"""


class ASRAdapter:
    """→ ASRProtocol — 本地 Whisper ASR"""

    def __init__(self):
        from capabilities.perception.asr_service import transcribe_file, transcribe_bytes
        self._transcribe_file = transcribe_file
        self._transcribe_bytes = transcribe_bytes

    def transcribe_file(self, audio_path, language=None, beam_size=1, vad_filter=False):
        return self._transcribe_file(audio_path, language, beam_size, vad_filter)

    def transcribe_bytes(self, audio_bytes, language=None, beam_size=1):
        return self._transcribe_bytes(audio_bytes, language, beam_size)


class VADAdapter:
    """→ VADProtocol — EnergyVAD"""

    def __init__(self, aggressiveness=2):
        from capabilities.perception.asr_service import EnergyVAD
        self._vad = EnergyVAD(aggressiveness)

    def is_speech(self, frame_bytes, sample_rate=16000):
        return self._vad.is_speech(frame_bytes, sample_rate)


class CloudASRAdapter:
    """→ ASRProtocol — 云端 ASR"""

    def __init__(self):
        from capabilities.perception.cloud_asr_service import cloud_speech_to_text
        self._transcribe = cloud_speech_to_text

    def transcribe_file(self, audio_path, language=None, beam_size=1, vad_filter=False):
        return self._transcribe(audio_path, language=language)

    def transcribe_bytes(self, audio_bytes, language=None, beam_size=1, audio_format="wav"):
        return self._transcribe(audio_bytes, audio_format=audio_format, language=language)
