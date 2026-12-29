import { AppLog } from './AppLog';
import { uploadSegment, SegmentAck } from './Uploader';
import { SegmentPiece } from './Recorder';

/** 16k / 单声道 / 16bit = 32 字节/毫秒 */
const BYTES_PER_SEC: number = 32000;

function sleep(ms: number): Promise<void> {
  return new Promise<void>((resolve: () => void) => {
    setTimeout(() => resolve(), ms);
  });
}

/**
 * 录音过程中的「边录边传」（对齐 Android SegmentSpool.kt，2026-12-06）。
 *
 * 工作方式：录音写到一个停顿点 → 交出一段裸 PCM → 这里排进**串行队列**，
 * 一次 POST（final=false）。最后一段带 final=true，服务端当场把所有段
 * 按序号拼成整段、落库、入队转写。
 *
 * 🔴 为什么必须串行：段是有序的（0,1,2…），服务端按 index 拼；并发发出去
 *    会让段序乱掉。这里用一条 promise 链保证「上一个发完才发下一个」。
 * 🔴 为什么不在录音线程里发：录音读循环卡一下就可能丢采样。Recorder 只做
 *    一次本地读 + 一次回调，网络全在这里。
 * 🔴 段是「附加品」不是「本体」：这一段就算全程失败，WAV 还完整躺在手机上，
 *    录音结束后 uploadDraft（整段分片）会兜底；两边共用同一个 upload_id 台账，
 *    所以「传完了」只认一次，不会重复建记录。
 */
export class SegmentSpool {
  private uploadId: string = '';
  private recordedAt: string = '';
  private chain: Promise<void> = Promise.resolve();
  private nextIndex: number = 0;
  private totalBytes: number = 0;
  private lastIndex: number = -1;
  private lastBytes: Uint8Array | null = null;
  private lastDurSec: number = 0;
  private finalSent: boolean = false;
  private recordingId: string = '';
  private active: boolean = false;
  private okCount: number = 0;

  /** 开始一段录音：upload_id 与草稿 id 相同（后端靠它去重，别自己另造） */
  begin(uploadId: string, recordedAt: string): void {
    this.uploadId = uploadId;
    this.recordedAt = recordedAt;
    this.chain = Promise.resolve();
    this.nextIndex = 0;
    this.totalBytes = 0;
    this.lastIndex = -1;
    this.lastBytes = null;
    this.lastDurSec = 0;
    this.finalSent = false;
    this.recordingId = '';
    this.okCount = 0;
    this.active = true;
    AppLog.info('segment', `边录边传开始 ${uploadId}`);
  }

  isActive(): boolean {
    return this.active;
  }

  sentCount(): number {
    return this.okCount;
  }

  /** 录音线程回调：把一段排进队列就返回，绝不等网络 */
  submit(piece: SegmentPiece, onCount?: (n: number) => void): void {
    if (!this.active) {
      return;
    }
    const bytes = piece.bytes;
    const index = this.nextIndex;
    this.nextIndex++;
    this.totalBytes += bytes.length;
    const durSec = Math.round(this.totalBytes / BYTES_PER_SEC);
    this.lastIndex = index;
    this.lastBytes = bytes;
    this.lastDurSec = durSec;

    this.chain = this.chain.then(async (): Promise<void> => {
      const ok = await this.send(index, bytes, piece.isLast, durSec);
      if (ok) {
        this.okCount++;
      }
      if (onCount) {
        onCount(this.okCount);
      }
    });
  }

  /**
   * 录音停止后调：等队列排空，再补一次 final。
   * 返回 recording_id（服务端拼段入库成功才有值；空串表示要走整段兜底）。
   */
  async finish(): Promise<string> {
    this.active = false;
    await this.chain;
    // 最后一段没能带上 final（那一次失败了，或被跳过）→ 同 index 再发一遍：
    // 服务端按 index 覆盖落盘，final 触发拼接，幂等，不会多出记录。
    if (!this.finalSent && this.lastBytes !== null && this.lastIndex >= 0) {
      AppLog.info('segment', `补发 final：第 ${this.lastIndex + 1} 段`);
      await this.send(this.lastIndex, this.lastBytes, true, this.lastDurSec);
    }
    AppLog.info('segment', `边录边传结束 ok=${this.okCount}/${this.nextIndex} recording=${this.recordingId}`);
    return this.recordingId;
  }

  /** 发一段，最多 3 次（隧道抖动是常态，不因为一次 502 就把这段丢掉） */
  private async send(index: number, bytes: Uint8Array, isFinal: boolean,
                     durSec: number): Promise<boolean> {
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        const ack: SegmentAck = await uploadSegment(
          this.uploadId, index, isFinal, bytes, this.recordedAt, durSec);
        if (ack.ok) {
          if (ack.recordingId.length > 0) {
            this.recordingId = ack.recordingId;
          }
          if (isFinal) {
            this.finalSent = true;
          }
          return true;
        }
      } catch (err) {
        AppLog.error('segment', `第 ${index + 1} 段异常：${JSON.stringify(err)}`);
      }
      await sleep(1000 * (attempt + 1));
    }
    AppLog.error('segment', `第 ${index + 1} 段三次都没传上（整段兜底会重传）`);
    return false;
  }
}
