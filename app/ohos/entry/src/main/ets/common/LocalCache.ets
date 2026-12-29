import { fileIo } from '@kit.CoreFileKit';

/**
 * 本地离线缓存：对齐 Android util/LocalCache.kt。
 * 纯 JSON 文件，目录 filesDir/memoir_offline/，文件名 {key}_p{pairId}.json 按账号隔离。
 * 目的：断网也能看到上次存下的事件/书稿/图谱，不让老人面对白屏。
 */
class LocalCacheClass {
  private dir: string = '';

  init(filesDir: string): void {
    this.dir = `${filesDir}/memoir_offline`;
    try {
      fileIo.mkdirSync(this.dir);
    } catch (err) {
      // 已存在
    }
  }

  private pathOf(key: string, pairId: number): string {
    return `${this.dir}/${key}_p${pairId}.json`;
  }

  /** 存一份原始 JSON 文本 */
  put(key: string, jsonText: string, pairId: number): void {
    if (!this.dir) {
      return;
    }
    try {
      const p = this.pathOf(key, pairId);
      const file = fileIo.openSync(p, fileIo.OpenMode.READ_WRITE | fileIo.OpenMode.CREATE | fileIo.OpenMode.TRUNC);
      fileIo.writeSync(file.fd, jsonText);
      fileIo.closeSync(file);
    } catch (err) {
      // 缓存失败不影响主流程
    }
  }

  /** 读一份原始 JSON 文本，没有返回空串 */
  get(key: string, pairId: number): string {
    if (!this.dir) {
      return '';
    }
    try {
      return fileIo.readTextSync(this.pathOf(key, pairId));
    } catch (err) {
      return '';
    }
  }

  /** 存 / 取列表接口的 items 数组（存整个响应 JSON 更通用） */
  putRaw(key: string, obj: object, pairId: number): void {
    this.put(key, JSON.stringify(obj), pairId);
  }
}

export const LocalCache = new LocalCacheClass();
