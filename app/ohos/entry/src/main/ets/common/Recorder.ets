import { audio } from '@kit.AudioKit';
import { fileIo } from '@kit.CoreFileKit';
import { BusinessError } from '@kit.BasicServicesKit';
import { hilog } from '@kit.PerformanceAnalysisKit';

// ── 录音参数（对齐 Android 端 WavRecorder.kt：16kHz / mono / 16bit PCM）──
const SAMPLE_RATE: number = 16000;
const CHANNELS: number = 1;
const BYTES_PER_SAMPLE: number = 2;
const BYTE_RATE: number = SAMPLE_RATE * CHANNELS * BYTES_PER_SAMPLE; // 32000 B/s
const HEADER_SIZE: number = 44;
/** getBufferSize() 返回 0 时的兜底帧长（20ms @16k/mono/S16） */
const FALLBACK_FRAME_BYTES: number = 640;

const LOG_DOMAIN: number = 0x9527;
const LOG_TAG: string = 'MemoirRec';

// VAD 双阈值迟滞（对齐 Android：进 500 / 退 180 / 连续 2 帧）
const RMS_ENTER: number = 500;
const RMS_EXIT: number = 180;
const SPEAK_FRAMES: number = 2;

// 静音收尾：满 90 秒静音自动停，60 秒开始倒数（对齐 Android）
const SILENCE_AUTO_STOP_MS: number = 90 * 1000;
const SILENCE_WARN_MS: number = 60 * 1000;

// ── 边录边传：停顿切段（对齐 Android WavRecorder/RecordFragment）──
/** 停顿 ≥8 秒就算「这一段说完了」（Android SILENCE_SEGMENT_MS） */
const SEGMENT_SILENCE_MS: number = 8000;
/** 太碎的段不值得单独传（0.5 秒，Android SEGMENT_MIN_BYTES） */
const SEGMENT_MIN_BYTES: number = 16000;
/** 一直说不换气时按字节硬切：4MB ≈ 2 分钟（服务端单段上限 8MB） */
const SEGMENT_MAX_BYTES: number = 4 * 1024 * 1024;

export interface RecorderEvents {
  onLevel?: (rms: number) => void;          // 每帧音量，画波形
  onSilenceWarn?: (secondsLeft: number) => void; // 静音倒数
  onError?: (msg: string) => void;
  /**
   * 录音**自己停了**（静音 90 秒收尾 / 读不到麦克风数据 / 被系统掐）。
   * 🔴 必须回调：以前只有按钮能停，静音自动停时 UI 还以为在录 ——
   *    按钮显示「说完了」、计时还在跑，实际早就没在采音了（2026-12-07 owner 反馈
   *    「锁屏退出还没有提示」就是这条）。
   */
  onAutoStop?: (result: RecordResult, reason: string) => void;
  /**
   * 交出一段刚说完的录音（录音还在继续）。
   * 🔴 bytes 是**裸 PCM**（不含 44 字节 WAV 头），服务端拼完自己补头。
   */
  onSegment?: (seg: SegmentPiece) => void;
}

/** 一段录音（字节区间 + 裸 PCM），对齐 Android onSpeechSegment(startByte, endByte, isLast) */
export interface SegmentPiece {
  index: number;      // 第几段，从 0 开始，服务端按它排序拼接
  bytes: Uint8Array;  // 裸 PCM
  durationMs: number;
  isLast: boolean;    // 停止时的最后一段：服务端收到就拼段入库
}

export interface RecordResult {
  path: string;      // WAV 文件路径（app sandbox）
  durationMs: number; // 真实 PCM 时长
  bytes: number;      // WAV 字节数
}

/**
 * 整段录音机：AudioCapturer 采 PCM → 实时写 WAV 头 + 数据 → 停止时回填长度。
 * 🔴 状态机与上传完全解耦：录音中不上传，录音结束落草稿后才触发上传。
 * 🔴 duration 用真实 PCM 字节算，不用墙钟（对齐 Android）。
 */
export class Recorder {
  private capturer: audio.AudioCapturer | null = null;
  private fd: number = -1;
  private filePath: string = '';
  private events: RecorderEvents = {};
  private running: boolean = false;
  private paused: boolean = false;
  private pauseStartedMs: number = 0;
  private dataBytes: number = 0;

  // VAD / 静音
  private speaking: boolean = false;
  private speakFrames: number = 0;
  private silenceStartMs: number = 0;
  private warned: boolean = false;
  private hadSpeech: boolean = false;

  // 切段：只记字节区间，段内容按需从文件里读（不把整段 PCM 常驻内存）
  private segStart: number = 0;      // 本段起点（PCM 数据区内偏移，不含 WAV 头）
  private segIndex: number = 0;      // 已交出的段数
  private segHadSpeech: boolean = false; // 本段里有没有说过话（纯静音不送）

  /** 需要麦克风权限，调用方负责先 requestPermissionsFromUser */
  async start(filePath: string, events: RecorderEvents): Promise<void> {
    if (this.running) {
      return;
    }
    this.events = events;
    this.filePath = filePath;
    this.dataBytes = 0;
    this.speaking = false;
    this.speakFrames = 0;
    this.silenceStartMs = 0;
    this.warned = false;
    this.hadSpeech = false;
    this.segStart = 0;
    this.segIndex = 0;
    this.segHadSpeech = false;
    this.paused = false;

    const streamInfo: audio.AudioStreamInfo = {
      samplingRate: SAMPLE_RATE,
      channels: audio.AudioChannel.CHANNEL_1,
      sampleFormat: audio.AudioSampleFormat.SAMPLE_FORMAT_S16LE,
      encodingType: audio.AudioEncodingType.ENCODING_TYPE_RAW,
    };
    const capturerInfo: audio.AudioCapturerInfo = {
      source: audio.SourceType.SOURCE_TYPE_MIC,
      capturerFlags: 0,
    };
    const options: audio.AudioCapturerOptions = {
      streamInfo: streamInfo,
      capturerInfo: capturerInfo,
    };
    this.capturer = await audio.createAudioCapturer(options);
    hilog.info(LOG_DOMAIN, LOG_TAG, 'capturer created');

    // 打开文件，先写 44 字节 WAV 头占位（openSync 返回 File，取 .fd）
    const file = fileIo.openSync(filePath, fileIo.OpenMode.READ_WRITE | fileIo.OpenMode.CREATE | fileIo.OpenMode.TRUNC);
    this.fd = file.fd;
    this.writeWavHeader(0);

    await this.capturer.start();
    const bufSize = await this.capturer.getBufferSize();
    hilog.info(LOG_DOMAIN, LOG_TAG, 'capturer started, bufferSize=%{public}d, fd=%{public}d', bufSize, this.fd);
    this.running = true;
    this.pump(); // 启动读取循环
    // 看门狗：3 秒还没拿到一帧，说明 read() 卡住（或服务端没给数据），单独记一条便于定位
    setTimeout(() => {
      if (this.running && this.dataBytes === 0) {
        hilog.warn(LOG_DOMAIN, LOG_TAG, 'watchdog: 3s no data (read blocked or mic no frames)');
      }
    }, 3000);
  }

  /** 循环读 PCM：算 RMS、写盘、判静音。用阻塞读，stop 后自然退出。 */
  private async pump(): Promise<void> {
    let frames: number = 0;
    let fails: number = 0;
    while (this.running && this.capturer) {
      try {
        let size: number = await this.capturer.getBufferSize();
        if (size <= 0) {
          size = FALLBACK_FRAME_BYTES;
        }
        const buf: ArrayBuffer = await this.capturer.read(size, true);
        if (buf.byteLength <= 0) {
          continue;
        }
        if (this.paused) {
          continue;   // 暂停：丢弃采样，不写盘、不计时/VAD
        }
        // 🔴 写盘只能传 ArrayBuffer（传 Uint8Array 会抛 13900020 参数错误），
        //    并且不给 offset —— 直接追加在当前文件指针后（WriteOptions.offset 是「指针 + offset」语义，
        //    给了绝对值反而会写到错位置）。
        fileIo.writeSync(this.fd, buf);

        // RMS（16bit PCM）
        const samples = new Int16Array(buf);
        let sum: number = 0;
        for (let i = 0; i < samples.length; i++) {
          sum += samples[i] * samples[i];
        }
        const rms = Math.sqrt(sum / samples.length);
        this.dataBytes += buf.byteLength;
        frames++;
        if (frames === 1) {
          hilog.info(LOG_DOMAIN, LOG_TAG, 'first frame len=%{public}d rms=%{public}d', buf.byteLength, Math.round(rms));
        } else if (frames % 300 === 0) {
          hilog.info(LOG_DOMAIN, LOG_TAG, 'frames=%{public}d bytes=%{public}d rms=%{public}d', frames, this.dataBytes, Math.round(rms));
        }
        fails = 0;
        if (this.events.onLevel) {
          this.events.onLevel(rms);
        }
        this.updateVad(rms);
        // 说完这一段就交出去（录音不停，边录边传）
        this.maybeFlushSegment();
      } catch (err) {
        const e = err as BusinessError;
        fails++;
        hilog.error(LOG_DOMAIN, LOG_TAG, 'pump fail #%{public}d frames=%{public}d bytes=%{public}d code=%{public}d msg=%{public}s',
          fails, frames, this.dataBytes, e.code ?? -1, e.message ?? '');
        if (!this.running) {
          break;
        }
        // 首帧就失败基本是参数/接口问题，连续 3 次仍失败才放弃，避免偶发抖动把整段录音丢掉
        if (fails >= 3) {
          if (this.events.onError) {
            this.events.onError(`录音读取失败：${e.code ?? ''} ${e.message ?? ''}`);
          }
          // 🔴 不能只 break：文件句柄和 WAV 头还挂着，草稿会是个 44 字节的空壳。
          //    必须走完整的收尾（释放采集器 + 关文件 + 回填头 + 通知 UI）。
          this.autoStop('error');
          break;
        }
        await this.sleep(30);
      }
    }
    hilog.info(LOG_DOMAIN, LOG_TAG, 'pump exit frames=%{public}d bytes=%{public}d', frames, this.dataBytes);
  }

  private sleep(ms: number): Promise<void> {
    return new Promise<void>((resolve: () => void) => {
      setTimeout(() => resolve(), ms);
    });
  }

  /** VAD：迟滞进/退 + 连续帧确认；静音计时只从「说过话」之后开始 */
  private updateVad(rms: number): void {
    if (rms >= RMS_ENTER) {
      this.speakFrames++;
      if (this.speakFrames >= SPEAK_FRAMES) {
        this.speaking = true;
        this.hadSpeech = true;
        this.segHadSpeech = true;
        this.silenceStartMs = 0;
        this.warned = false;
        if (this.events.onSilenceWarn) {
          this.events.onSilenceWarn(0);
        }
      }
    } else if (rms <= RMS_EXIT) {
      this.speakFrames = 0;
      if (this.speaking) {
        this.speaking = false;
        this.silenceStartMs = Date.now();
      }
    }
    // 静音收尾（仅在开口之后）
    if (this.hadSpeech && !this.speaking && this.silenceStartMs > 0) {
      const silent = Date.now() - this.silenceStartMs;
      if (silent >= SILENCE_WARN_MS && !this.warned) {
        this.warned = true;
      }
      if (this.warned && this.events.onSilenceWarn) {
        const left = Math.max(0, Math.ceil((SILENCE_AUTO_STOP_MS - silent) / 1000));
        this.events.onSilenceWarn(left);
      }
      if (silent >= SILENCE_AUTO_STOP_MS) {
        this.autoStop('silence'); // 静音自动收尾，由 onAutoStop 通知 UI 落草稿
      }
    }
  }

  /** 该切段了吗：停顿够久了，或者一直说不换气攒到 4MB */
  private maybeFlushSegment(): void {
    const size = this.dataBytes - this.segStart;
    if (size < SEGMENT_MIN_BYTES || !this.segHadSpeech) {
      return;
    }
    let silentMs = 0;
    if (!this.speaking && this.silenceStartMs > 0) {
      silentMs = Date.now() - this.silenceStartMs;
    }
    if (silentMs >= SEGMENT_SILENCE_MS || size >= SEGMENT_MAX_BYTES) {
      this.flushSegment(false);
    }
  }

  /**
   * 把 [segStart, dataBytes) 这段 PCM 交给上传侧（录音不中断）。
   * 🔴 这里只做一次本地读 + 一次回调，**不许等网络** —— 对齐 Android 的做法
   *    （AudioRecord 读循环里卡几十毫秒就可能丢采样），上传全在 RecordPage 的队列里。
   */
  private flushSegment(isLast: boolean): void {
    const start = this.segStart;
    const end = this.dataBytes;
    const size = end - start;
    if (size <= 0) {
      return;
    }
    if (!this.segHadSpeech) {
      // 纯静音：只有「前面已经送过段」的收尾段才值得送（它要带 final 入库）
      if (!isLast || this.segIndex === 0) {
        this.segStart = end;
        return;
      }
    }
    if (!isLast && size < SEGMENT_MIN_BYTES) {
      return;
    }
    if (!this.events.onSegment) {
      this.segStart = end;
      return;
    }
    let bytes: Uint8Array;
    try {
      bytes = this.readPcmRange(start, end);
    } catch (err) {
      const e = err as BusinessError;
      hilog.error(LOG_DOMAIN, LOG_TAG, 'seg read fail start=%{public}d end=%{public}d code=%{public}d',
        start, end, e.code ?? -1);
      this.segStart = end;
      this.segHadSpeech = false;
      return;
    }
    const piece: SegmentPiece = {
      index: this.segIndex,
      bytes: bytes,
      durationMs: Math.round(size / BYTE_RATE * 1000),
      isLast: isLast,
    };
    hilog.info(LOG_DOMAIN, LOG_TAG, 'segment #%{public}d bytes=%{public}d last=%{public}s',
      this.segIndex, size, isLast ? 'y' : 'n');
    this.segIndex++;
    this.segStart = end;
    this.segHadSpeech = false;
    this.events.onSegment(piece);
  }

  /** 从已经写好的 WAV 里读一段裸 PCM（跳过 44 字节头），不把整段录音常驻内存 */
  private readPcmRange(start: number, end: number): Uint8Array {
    const len = end - start;
    const out = new Uint8Array(len);
    let f: fileIo.File | null = null;
    try {
      f = fileIo.openSync(this.filePath, fileIo.OpenMode.READ_ONLY);
      fileIo.readSync(f.fd, out.buffer, { offset: HEADER_SIZE + start, length: len });
    } finally {
      if (f !== null) {
        fileIo.closeSync(f);
      }
    }
    return out;
  }

  /** 写 44 字节标准 WAV 头（PCM16 / mono / 16k）——只在文件指针位于 0 时调用 */
  private writeWavHeader(dataLen: number): void {
    const header = this.buildHeader(dataLen);
    // 🔴 不给 offset：传 {offset:0} 在部分机型上不会推进文件指针，后面的数据会从 0 开始覆盖，
    //    文件总长正好差一个头（实测 18:43 那次差 44 字节）。指针本来就在 0，直接写即可。
    fileIo.writeSync(this.fd, header);
    hilog.info(LOG_DOMAIN, LOG_TAG, 'header written placeholder dataLen=%{public}d', dataLen);
  }

  /** 组装 44 字节 WAV 头 */
  private buildHeader(dataLen: number): ArrayBuffer {
    const header = new ArrayBuffer(HEADER_SIZE);
    const dv = new DataView(header);
    const putStr = (off: number, s: string): void => {
      for (let i = 0; i < s.length; i++) {
        dv.setUint8(off + i, s.charCodeAt(i));
      }
    };
    putStr(0, 'RIFF');
    dv.setUint32(4, 36 + dataLen, true);
    putStr(8, 'WAVE');
    putStr(12, 'fmt ');
    dv.setUint32(16, 16, true);       // fmt chunk size
    dv.setUint16(20, 1, true);        // PCM
    dv.setUint16(22, CHANNELS, true);
    dv.setUint32(24, SAMPLE_RATE, true);
    dv.setUint32(28, BYTE_RATE, true);
    dv.setUint16(32, CHANNELS * BYTES_PER_SAMPLE, true); // block align
    dv.setUint16(34, 16, true);       // bits per sample
    putStr(36, 'data');
    dv.setUint32(40, dataLen, true);
    return header;
  }

  /** 停止后重开文件把 44 字节头按真实长度重写（指针从 0 开始才能覆盖） */
  private backfillHeader(dataLen: number): void {
    if (this.filePath.length === 0) {
      return;
    }
    let f: fileIo.File | null = null;
    try {
      f = fileIo.openSync(this.filePath, fileIo.OpenMode.READ_WRITE);
      const header = this.buildHeader(dataLen);
      fileIo.writeSync(f.fd, header);
      const st = fileIo.statSync(this.filePath);
      hilog.info(LOG_DOMAIN, LOG_TAG, 'header backfilled dataLen=%{public}d fileSize=%{public}d expect=%{public}d',
        dataLen, st.size, dataLen + HEADER_SIZE);
    } catch (err) {
      const e = err as BusinessError;
      hilog.error(LOG_DOMAIN, LOG_TAG, 'backfill fail code=%{public}d msg=%{public}s', e.code ?? -1, e.message ?? '');
    } finally {
      if (f !== null) {
        fileIo.closeSync(f);
      }
    }
  }

  /** 录音自己停了：妥善收尾并把结果交给 UI（不能只把 running 置 false 了事） */
  private autoStop(reason: string): void {
    if (!this.running) {
      return;
    }
    hilog.info(LOG_DOMAIN, LOG_TAG, 'auto stop reason=%{public}s bytes=%{public}d', reason, this.dataBytes);
    this.doStop().then((r: RecordResult | null) => {
      if (r !== null && this.events.onAutoStop) {
        this.events.onAutoStop(r, reason);
      }
    });
  }

  async stop(): Promise<RecordResult | null> {
    if (!this.running) {
      hilog.warn(LOG_DOMAIN, LOG_TAG, 'stop ignored: not running');
      return null;
    }
    return await this.doStop();
  }

  private async doStop(): Promise<RecordResult | null> {
    this.running = false;
    let result: RecordResult | null = null;
    try {
      if (this.capturer) {
        await this.capturer.stop();
        await this.capturer.release();
      }
    } catch (err) {
      const e = err as BusinessError;
      hilog.error(LOG_DOMAIN, LOG_TAG, 'stop fail code=%{public}d msg=%{public}s', e.code ?? -1, e.message ?? '');
      if (this.events.onError) {
        this.events.onError(`停止录音失败：${e.code ?? ''}`);
      }
    }
    // 收尾：把还没交出去的那一段也送上去（带 final，服务端收到就拼段入库）。
    // 必须在关 fd 之前 —— 段内容是照着这个文件读的。
    this.flushSegment(true);
    if (this.fd >= 0) {
      fileIo.closeSync(this.fd);
      this.fd = -1;
    }
    // 🔴 头回填必须重开文件：WriteOptions.offset 是「当前文件指针 + offset」，
    //    录音写到末尾后原 fd 的指针已在尾部，直接写会把头追加到数据后面。
    this.backfillHeader(this.dataBytes);
    this.capturer = null;
    result = {
      path: this.filePath,
      durationMs: Math.round(this.dataBytes / BYTE_RATE * 1000),
      bytes: 44 + this.dataBytes,
    };
    hilog.info(LOG_DOMAIN, LOG_TAG, 'stopped bytes=%{public}d durationMs=%{public}d', this.dataBytes, result.durationMs);
    return result;
  }

  isRecording(): boolean {
    return this.running;
  }

  /** 暂停/继续 */
  setPaused(p: boolean): void {
    if (p === this.paused) {
      return;
    }
    if (p) {
      this.pauseStartedMs = Date.now();
      this.paused = true;
    } else {
      this.paused = false;
      const delta = Date.now() - this.pauseStartedMs;
      this.pauseStartedMs = 0;
      // 暂停时间不算「安静了很久」，避免恢复后被静音自动收尾立刻打断
      if (this.silenceStartMs > 0 && delta > 0) {
        this.silenceStartMs += delta;
      }
    }
  }

  /** 当前已写入的 PCM 字节数（不含 WAV 头） */
  currentDataBytes(): number {
    return this.dataBytes;
  }

  /** 取 [fromPcm,toPcm) 裸 PCM 并补 44 字节 WAV 头（实时字幕分段用） */
  snapshotWavChunk(fromPcm: number, toPcm: number): Uint8Array | null {
    const len = toPcm - fromPcm;
    if (len <= 0) {
      return null;
    }
    try {
      const pcm = this.readPcmRange(fromPcm, toPcm);
      const header = this.buildHeader(len);
      const out = new Uint8Array(44 + len);
      out.set(new Uint8Array(header), 0);
      out.set(pcm, 44);
      return out;
    } catch (err) {
      return null;
    }
  }
}
