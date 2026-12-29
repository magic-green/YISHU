import { audio } from '@kit.AudioKit';
import { util } from '@kit.ArkTS';
import { BusinessError } from '@kit.BasicServicesKit';
import { hilog } from '@kit.PerformanceAnalysisKit';

/**
 * 采访记者的语音播报（对齐 Android MediaPlayer 播 WAV）。
 * 服务端 MiMo TTS 返回 WAV（24kHz / mono / 16bit），这里解出 PCM 用 AudioRenderer 播放，
 * 支持随时 stop() 打断；播完/被打断都回调 onDone(stoped)。
 */
interface WavInfo {
  pcm: Uint8Array;
  sampleRate: number;
  durationMs: number;
}

function parseWav(bytes: Uint8Array): WavInfo | null {
  try {
    if (bytes.length < 44) {
      return null;
    }
    const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    if (bytes[0] !== 82 || bytes[1] !== 73 || bytes[2] !== 70 || bytes[3] !== 70) {
      return null;
    }
    let pos = 12;
    let sampleRate = 24000;
    let byteRate = 48000;
    let dataOff = -1;
    let dataLen = 0;
    while (pos + 8 <= bytes.length) {
      const id = String.fromCharCode(bytes[pos], bytes[pos + 1], bytes[pos + 2], bytes[pos + 3]);
      const size = dv.getUint32(pos + 4, true);
      if (id === 'fmt ' && pos + 8 + 16 <= bytes.length) {
        sampleRate = dv.getUint32(pos + 12, true) || sampleRate;
        byteRate = dv.getUint32(pos + 16, true) || byteRate;
      } else if (id === 'data') {
        dataOff = pos + 8;
        dataLen = Math.min(size, bytes.length - dataOff);
        break;
      }
      pos += 8 + size + (size & 1);
    }
    if (dataOff < 0 || dataLen <= 0) {
      // 兜底：按标准 44 字节头处理
      dataOff = 44;
      dataLen = bytes.length - 44;
    }
    const pcm = bytes.slice(dataOff, dataOff + dataLen);
    const durationMs = byteRate > 0 ? Math.round(dataLen * 1000 / byteRate) : 0;
    return { pcm, sampleRate, durationMs };
  } catch (err) {
    return null;
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise<void>((resolve: () => void) => {
    setTimeout(() => resolve(), ms);
  });
}

export class InterviewPlayer {
  private renderer: audio.AudioRenderer | null = null;
  private sessionSeq: number = 0;

  /** 正在播放？ */
  isPlaying(): boolean {
    return this.renderer !== null;
  }

  /** 播放 WAV base64；被 stop() 打断也会调用 onDone(false) */
  async playBase64(b64: string, onDone: (finished: boolean) => void): Promise<number> {
    this.stop();
    const seq = this.sessionSeq;
    let info: WavInfo | null = null;
    try {
      const raw = new util.Base64Helper().decodeSync(b64, util.Type.BASIC);
      info = parseWav(raw);
    } catch (err) {
      info = null;
    }
    if (info === null || info.pcm.length === 0) {
      onDone(false);
      return 0;
    }
    const wav: WavInfo = info;
    let renderer: audio.AudioRenderer | null = null;
    try {
      const opts: audio.AudioRendererOptions = {
        streamInfo: {
          samplingRate: wav.sampleRate,
          channels: audio.AudioChannel.CHANNEL_1,
          sampleFormat: audio.AudioSampleFormat.SAMPLE_FORMAT_S16LE,
          encodingType: audio.AudioEncodingType.ENCODING_TYPE_RAW,
        },
        rendererInfo: {
          usage: audio.StreamUsage.STREAM_USAGE_MUSIC,
          rendererFlags: 0,
        },
      };
      renderer = await audio.createAudioRenderer(opts);
      if (seq !== this.sessionSeq) {
        renderer.release();
        return 0;
      }
      this.renderer = renderer;
      await renderer.start();
      const CHUNK = 9600; // ~0.2s @24k/16bit/mono
      let off = 0;
      while (off < wav.pcm.length && seq === this.sessionSeq) {
        const end = Math.min(off + CHUNK, wav.pcm.length);
        const piece = wav.pcm.slice(off, end);
        await renderer.write(piece.buffer as ArrayBuffer);
        off = end;
      }
      if (seq === this.sessionSeq) {
        await sleep(320);
      }
      const finished = seq === this.sessionSeq;
      await this.releaseRenderer(seq);
      onDone(finished);
      return wav.durationMs;
    } catch (err) {
      const e = err as BusinessError;
      hilog.error(0x9527, 'InterviewPlayer', 'play fail code=%{public}d msg=%{public}s',
        e.code ?? -1, e.message ?? '');
      await this.releaseRenderer(seq);
      onDone(false);
      return 0;
    }
  }

  /** 打断当前播报（下一次 play/start 用） */
  stop(): void {
    this.sessionSeq++;
    const r = this.renderer;
    this.renderer = null;
    if (r !== null) {
      r.stop().then(() => {
        try { r.release(); } catch (e) { /* ignore */ }
      }).catch(() => {
        try { r.release(); } catch (e) { /* ignore */ }
      });
    }
  }

  private async releaseRenderer(seq: number): Promise<void> {
    const r = this.renderer;
    this.renderer = null;
    if (r === null) {
      return;
    }
    try {
      await r.stop();
    } catch (e) { /* ignore */ }
    try {
      r.release();
    } catch (e) { /* ignore */ }
  }
}
