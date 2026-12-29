import { preferences } from '@kit.ArkData';
import { common } from '@kit.AbilityKit';

const STORE_NAME = 'memoir_cfg';
const K_TOKEN = 'token';
const K_BASE_URL = 'base_url';
const K_USERNAME = 'username';
const K_DISPLAY = 'display_name';
const K_PAIR_ID = 'pair_id';
// 三组列表的折叠开关（对齐 Android SectionFold.kt：状态写本机，反复安装不重置）
const K_FOLD_DRAFTS = 'fold_drafts';
const K_FOLD_RECENT = 'fold_recent';
const K_FOLD_RECORDINGS = 'fold_recordings';
// 阅读器字号（对齐 Android memoir_reader.reader_size）
const K_READER_SIZE = 'reader_size';
// 阅读器正文字体（对齐 Android memoir_reader.font，key 见 common/ReaderFont.ets）
const K_READER_FONT = 'reader_font';
const K_UPDATE_SEEN = 'update_seen_code';

export const DEFAULT_BASE_URL = 'https://your-server.example.com';

/**
 * APP 全局配置与会话。
 * 对齐 Android 端 Config.kt：token / base_url / pair_id 落 preferences。
 *
 * 🔴 用内存缓存 + 异步持久化：Api 层同步读配置，不受 init 时序影响。
 *    必须在 EntryAbility.onCreate 调 init(context)。
 */
class AppConfigClass {
  private store: preferences.Preferences | null = null;
  private token: string = '';
  private baseUrl: string = DEFAULT_BASE_URL;
  private username: string = '';
  private displayName: string = '';
  private pairId: number = 1;
  private filesDir: string = '';
  // 折叠展开态内存缓存，页面同步读
  private folds: Map<string, boolean> = new Map<string, boolean>();
  private readerSize: number = 19;
  private readerFont: string = '';
  private updateSeenCode: number = 0;
  // 配置是否已从 preferences 读回（页面据此判断能不能发请求）
  private ready: boolean = false;

  async init(ctx: common.Context): Promise<void> {
    this.filesDir = ctx.filesDir;
    this.store = await preferences.getPreferences(ctx, STORE_NAME);
    this.token = await this.readString(K_TOKEN, '');
    this.baseUrl = await this.readString(K_BASE_URL, DEFAULT_BASE_URL);
    this.username = await this.readString(K_USERNAME, '');
    this.displayName = await this.readString(K_DISPLAY, '');
    this.pairId = await this.readNumber(K_PAIR_ID, 1);
    this.readerSize = await this.readNumber(K_READER_SIZE, 19);
    this.readerFont = await this.readString(K_READER_FONT, '');
    this.updateSeenCode = await this.readNumber(K_UPDATE_SEEN, 0);
    this.folds.set(K_FOLD_DRAFTS, await this.readBool(K_FOLD_DRAFTS, false));
    this.folds.set(K_FOLD_RECENT, await this.readBool(K_FOLD_RECENT, false));
    this.folds.set(K_FOLD_RECORDINGS, await this.readBool(K_FOLD_RECORDINGS, false));
    this.ready = true;
  }

  /** 配置是否已可用（token / baseUrl / pairId 已从 preferences 读回） */
  isReady(): boolean {
    return this.ready;
  }

  /** 阅读器字号：14–28，跨次启动保持 */
  getReaderSize(): number {
    return this.readerSize;
  }

  async setReaderSize(size: number): Promise<void> {
    const v = Math.min(28, Math.max(14, size));
    this.readerSize = v;
    if (!this.store) {
      return;
    }
    await this.store.put(K_READER_SIZE, v);
    await this.store.flush();
  }

  /** 阅读器正文字体 key（'' = 系统默认字族），跨次启动保持 */
  getReaderFont(): string {
    return this.readerFont;
  }

  async setReaderFont(key: string): Promise<void> {
    this.readerFont = key;
    if (!this.store) {
      return;
    }
    await this.store.put(K_READER_FONT, key);
    await this.store.flush();
  }

  getUpdateSeenCode(): number {
    return this.updateSeenCode;
  }

  async setUpdateSeenCode(code: number): Promise<void> {
    this.updateSeenCode = code;
    if (!this.store) {
      return;
    }
    await this.store.put(K_UPDATE_SEEN, code);
    await this.store.flush();
  }

  /** 这一组是否展开（默认折叠） */
  isExpanded(key: string): boolean {
    return this.folds.get(key) === true;
  }

  async setExpanded(key: string, value: boolean): Promise<void> {
    this.folds.set(key, value);
    if (!this.store) {
      return;
    }
    await this.store.put(key, value);
    await this.store.flush();
  }

  private async readBool(key: string, def: boolean): Promise<boolean> {
    if (!this.store) {
      return def;
    }
    const v = await this.store.get(key, def);
    return typeof v === 'boolean' ? v : def;
  }

  getFilesDir(): string {
    return this.filesDir;
  }

  private async readString(key: string, def: string): Promise<string> {
    if (!this.store) {
      return def;
    }
    const v = await this.store.get(key, def);
    return typeof v === 'string' ? v : def;
  }

  private async readNumber(key: string, def: number): Promise<number> {
    if (!this.store) {
      return def;
    }
    const v = await this.store.get(key, def);
    return typeof v === 'number' ? v : def;
  }

  getToken(): string {
    return this.token;
  }

  getBaseUrl(): string {
    return this.baseUrl;
  }

  /** 登录候选线路：已保存地址 → 默认地址 */
  getLoginBaseCandidates(): string[] {
    const out: string[] = [];
    for (const u of [this.baseUrl, DEFAULT_BASE_URL]) {
      const t = u.replace(/\/$/, '');
      if (t.length > 0 && out.indexOf(t) < 0) {
        out.push(t);
      }
    }
    return out;
  }

  getUsername(): string {
    return this.username;
  }

  getDisplayName(): string {
    return this.displayName;
  }

  getPairId(): number {
    return this.pairId;
  }

  isLoggedIn(): boolean {
    return this.token.length > 0;
  }

  async saveSession(token: string, username: string, displayName: string, pairId: number): Promise<void> {
    this.token = token;
    this.username = username;
    this.displayName = displayName;
    this.pairId = pairId;
    if (!this.store) {
      return;
    }
    await this.store.put(K_TOKEN, token);
    await this.store.put(K_USERNAME, username);
    await this.store.put(K_DISPLAY, displayName);
    await this.store.put(K_PAIR_ID, pairId);
    await this.store.flush();
  }

  async setBaseUrl(url: string): Promise<void> {
    const trimmed = url.replace(/\/$/, '');
    this.baseUrl = trimmed;
    if (!this.store) {
      return;
    }
    await this.store.put(K_BASE_URL, trimmed);
    await this.store.flush();
  }

  async clearSession(): Promise<void> {
    this.token = '';
    this.username = '';
    this.displayName = '';
    if (!this.store) {
      return;
    }
    await this.store.delete(K_TOKEN);
    await this.store.delete(K_USERNAME);
    await this.store.delete(K_DISPLAY);
    await this.store.flush();
  }
}

export const AppConfig = new AppConfigClass();
