import { fileIo } from '@kit.CoreFileKit';
import { preferences } from '@kit.ArkData';
import { common } from '@kit.AbilityKit';

const DRAFT_DIR = 'drafts';
const MARKS_STORE = 'memoir_upload_marks';
const KEEP_DAYS = 7;
const KEEP_COUNT = 30;

export interface Draft {
  id: string;
  wavPath: string;
  recordedAt: string; // ISO 字符串
  durationMs: number;
  createdAt: number;  // 毫秒时间戳
  uploaded: boolean;
}

interface DraftMeta {
  id: string;
  recorded_at: string;
  duration_ms: number;
  created_at: number;
}

/**
 * 草稿本地存储：一段录音 = 一个 .wav + 同名 .json（元数据）。
 * 对齐 Android UploadQueue.kt：上传到标记 up::<id> 落 preferences，wav 保留可回放。
 * 🔴 标记必须 boolean（Android 踩过写成 string 导致 getBoolean 崩溃的坑）。
 */
class DraftStoreClass {
  private dir: string = '';

  init(filesDir: string): void {
    this.dir = `${filesDir}/${DRAFT_DIR}`;
    try {
      fileIo.mkdirSync(this.dir);
    } catch (err) {
      // 已存在
    }
    // 标记用同步获取 preferences 不方便，这里存路径，用时再取
  }

  /**
   * 保存一段录音草稿，返回 Draft。
   * 🔴 id 可以由调用方给：边录边传是用这个 id 当 upload_id 往服务端送段的
   *    （对齐 Android：id = wav 文件名），录完再用同一个 id 走整段兜底，
   *    服务端只认一次台账，不会因为两条路都跑而多建记录。
   */
  async save(wavPath: string, recordedAt: string, durationMs: number, id?: string): Promise<Draft> {
    const draftId = (id !== undefined && id.length > 0)
      ? id
      : `${Date.now()}_${Math.floor(Math.random() * 100000)}`;
    const base = `${this.dir}/${draftId}`;
    const targetWav = `${base}.wav`;
    fileIo.copyFileSync(wavPath, targetWav);

    const meta: DraftMeta = {
      id: draftId,
      recorded_at: recordedAt,
      duration_ms: durationMs,
      created_at: Date.now(),
    };
    const file = fileIo.openSync(`${base}.json`, fileIo.OpenMode.READ_WRITE | fileIo.OpenMode.CREATE | fileIo.OpenMode.TRUNC);
    fileIo.writeSync(file.fd, JSON.stringify(meta));
    fileIo.closeSync(file);

    return {
      id: draftId,
      wavPath: targetWav,
      recordedAt: recordedAt,
      durationMs: durationMs,
      createdAt: meta.created_at,
      uploaded: false,
    };
  }

  /** 列出所有草稿（按创建时间倒序），带上传标记 */
  list(): Draft[] {
    const result: Draft[] = [];
    let names: string[] = [];
    try {
      names = fileIo.listFileSync(this.dir);
    } catch (err) {
      return result;
    }
    for (const name of names) {
      if (!name.endsWith('.json')) {
        continue;
      }
      try {
        const content = fileIo.readTextSync(`${this.dir}/${name}`);
        const meta = JSON.parse(content) as DraftMeta;
        result.push({
          id: meta.id,
          wavPath: `${this.dir}/${meta.id}.wav`,
          recordedAt: meta.recorded_at,
          durationMs: meta.duration_ms,
          createdAt: meta.created_at,
          uploaded: false, // 标记异步读，UI 层补
        });
      } catch (err) {
        // 坏元数据跳过
      }
    }
    result.sort((a, b) => b.createdAt - a.createdAt);
    return result;
  }

  /** 标记已上传（boolean，勿改 string） */
  async markUploaded(id: string, ctx: common.Context): Promise<void> {
    const marks = await preferences.getPreferences(ctx, MARKS_STORE);
    await marks.put(`up::${id}`, true);
    await marks.flush();
  }

  /** 查是否已上传 */
  async isUploaded(id: string, ctx: common.Context): Promise<boolean> {
    const marks = await preferences.getPreferences(ctx, MARKS_STORE);
    return await marks.get(`up::${id}`, false) as boolean;
  }

  /** 删除草稿（wav + json） */
  remove(id: string): void {
    try {
      fileIo.unlinkSync(`${this.dir}/${id}.wav`);
    } catch (err) {
      // 忽略
    }
    try {
      fileIo.unlinkSync(`${this.dir}/${id}.json`);
    } catch (err) {
      // 忽略
    }
  }

  /** 滚动清理：转写成功 7 天 / 30 条外只删文件（对齐 audio_gc 口径） */
  gc(): number {
    const drafts = this.list();
    let removed = 0;
    const now = Date.now();
    for (let i = 0; i < drafts.length; i++) {
      const d = drafts[i];
      const tooOld = now - d.createdAt > KEEP_DAYS * 24 * 3600 * 1000;
      if (i >= KEEP_COUNT || tooOld) {
        this.remove(d.id);
        removed++;
      }
    }
    return removed;
  }
}

export const DraftStore = new DraftStoreClass();
