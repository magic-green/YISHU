import { audio } from '@kit.AudioKit';
import { BusinessError } from '@kit.BasicServicesKit';
import { hilog } from '@kit.PerformanceAnalysisKit';

/**
 * 操作音反馈（对齐 Android `record/Tone.kt`，2026-12-07）。
 *
 * 为什么要有：owner 反馈「录音退出必须有提示音」—— 录音停了、屏幕锁了、
 * 页面被切走了，如果只有界面变一下，老人根本不知道「刚说的话没被记下来」。
 *
 * 为什么自己合成 PCM 而不放音频文件：
 *   项目里没有 rawfile 音频资源，加二进制资源还要过打包；两声正弦足够区分，
 *   而且频率/音长能直接和安卓那两声「叮—咚」对齐。
 *
 * 🔴 频率顺序必须**下行**（880 → 587）：和「上传成功」的提示音（上行短促）
 *    听感相反，老人才分得清「这是停了」还是「这是传好了」。
 * 🔴 每段两头做 5ms 淡入淡出：直接截断正弦会有「咔」的爆音。
 */
const SAMPLE_RATE: number = 44100;
const LOG_DOMAIN: number = 0x9527;

interface ToneSeg {
  freq: number;
  ms: number;
  amp: number;
}

/** 一段正弦（16bit / 单声道），两端带 5ms 包络 */
function toneSeg(freq: number, ms: number, amp: number): ArrayBuffer {
  const n = Math.floor(SAMPLE_RATE * ms / 1000);
  const buf = new ArrayBuffer(n * 2);
  const view = new DataView(buf);
  const fade = Math.max(1, Math.floor(SAMPLE_RATE * 0.005));
  for (let i = 0; i < n; i++) {
    let g = amp;
    if (i < fade) {
      g = g * i / fade;
    }
    const tail = n - i;
    if (tail < fade) {
      g = g * tail / fade;
    }
    const s = Math.sin(2 * Math.PI * freq * i / SAMPLE_RATE);
    view.setInt16(i * 2, Math.round(s * g * 32767), true);
  }
  return buf;
}

/** 静音间隔（两声之间要断开，否则连成一个长音） */
function gapSeg(ms: number): ArrayBuffer {
  const n = Math.floor(SAMPLE_RATE * ms / 1000);
  return new ArrayBuffer(n * 2);
}

function concat(list: ArrayBuffer[]): ArrayBuffer {
  let total = 0;
  for (const b of list) {
    total += b.byteLength;
  }
  const out = new Uint8Array(total);
  let off = 0;
  for (const b of list) {
    out.set(new Uint8Array(b), off);
    off += b.byteLength;
  }
  return out.buffer;
}

function sleep(ms: number): Promise<void> {
  return new Promise<void>((resolve: () => void) => {
    setTimeout(() => resolve(), ms);
  });
}

/** 把一段 PCM 放出来；write 只是入队，所以要等时长再释放，否则最后一声被掐掉 */
async function playPcm(buf: ArrayBuffer, ms: number): Promise<void> {
  const opts: audio.AudioRendererOptions = {
    streamInfo: {
      samplingRate: SAMPLE_RATE,
      channels: audio.AudioChannel.CHANNEL_1,
      sampleFormat: audio.AudioSampleFormat.SAMPLE_FORMAT_S16LE,
      encodingType: audio.AudioEncodingType.ENCODING_TYPE_RAW,
    },
    rendererInfo: {
      // 走闹钟流：静音/勿扰下也能响（和安卓 ToneGenerator 用 STREAM_ALARM 同口径）
      usage: audio.StreamUsage.STREAM_USAGE_ALARM,
      rendererFlags: 0,
    },
  };
  let renderer: audio.AudioRenderer | null = null;
  try {
    renderer = await audio.createAudioRenderer(opts);
    await renderer.start();
    await renderer.write(buf);
    await sleep(ms + 200);
    await renderer.stop();
  } finally {
    if (renderer !== null) {
      renderer.release();
    }
  }
}

export class Tone {
  private static busy: boolean = false;

  /**
   * 录音已停止：「叮—咚」两声下行。
   * 这是老人最需要听见的声音 —— 听到就知道「说话已经不被记下来了」。
   */
  static recordStopped(): void {
    Tone.play([
      { freq: 880, ms: 180, amp: 0.55 },
      { freq: 587, ms: 320, amp: 0.6 },
    ], 560);
  }

  /** 采访引导「滴」一声：提示滴声后开始收音（对齐安卓 Tone.beep） */
  static beep(onDone?: () => void): void {
    if (Tone.busy) {
      if (onDone) {
        onDone();
      }
      return;
    }
    Tone.busy = true;
    const parts: ArrayBuffer[] = [toneSeg(1000, 220, 0.5)];
    playPcm(concat(parts), 300).then(() => {
      Tone.busy = false;
      if (onDone) {
        onDone();
      }
    }).catch((err: BusinessError) => {
      Tone.busy = false;
      hilog.error(LOG_DOMAIN, 'MemoirTone', 'beep fail code=%{public}d msg=%{public}s',
        err.code ?? -1, err.message ?? '');
      if (onDone) {
        onDone();
      }
    });
  }

  /** 上传成功之类的一短声（上行），和「停止」明显不同 */
  static success(): void {
    Tone.play([
      { freq: 660, ms: 120, amp: 0.4 },
      { freq: 990, ms: 160, amp: 0.4 },
    ], 340);
  }

  private static play(segs: ToneSeg[], totalMs: number): void {
    // 两声重叠播放会糊成一片，直接丢掉后来的
    if (Tone.busy) {
      return;
    }
    Tone.busy = true;
    const parts: ArrayBuffer[] = [];
    let i = 0;
    for (const s of segs) {
      if (i > 0) {
        parts.push(gapSeg(70));
      }
      parts.push(toneSeg(s.freq, s.ms, s.amp));
      i++;
    }
    const body = concat(parts);
    playPcm(body, totalMs).then(() => {
      Tone.busy = false;
    }).catch((err: BusinessError) => {
      Tone.busy = false;
      hilog.error(LOG_DOMAIN, 'MemoirTone', 'play fail code=%{public}d msg=%{public}s',
        err.code ?? -1, err.message ?? '');
    });
  }
}
