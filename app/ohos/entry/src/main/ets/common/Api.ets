import { http } from '@kit.NetworkKit';
import { fileIo } from '@kit.CoreFileKit';
import { AppConfig } from './Config';
import { LocalCache } from './LocalCache';
import { AppLog } from './AppLog';
import {
  MemoirEvent, TimelineResult, EventDetail, Person, PeopleResult,
  TermHit, TermResult, DocStatus, JobBrief, JobsResult, RecordingBrief,
  SyncSummary, MemoirGraph, GraphSnapshot, SnapshotsResult,
  MemoirDoc, DocsResult, Coverage, Outline, Continuation, Stats,
  ExtractPending, QueuedJob,
  InterviewSession, InterviewTts, InterviewAsr,
} from './Models';

// ── 数据模型 ────────────────────────────────────────────────────────────
/** /api/ai/memoir/recordings 返回的是裸数组，字段名也和 UI 模型不同（对齐安卓 parseRecordings） */
interface RecordingWire {
  id: string;
  duration?: number;
  recorded_at?: string;
  status?: string;
  transcript_chars?: number;
  source_type?: string;
}

export interface AccountInfo {
  username: string;
  display_name: string;
  pair_id: number;
  token: string;
  status: string;
}

export interface ProfileApp {
  id: number;
  app_name: string;
  user_name: string;
  pair_id: number;
  llm_lane: string;
}

export interface ProfileUsage {
  recordings: number;
  events: number;
  people: number;
}

export interface ProfileResult {
  app: ProfileApp;
  usage: ProfileUsage;
  llm_enabled: boolean;
}

export interface AppVersionInfo {
  versionName: string;
  versionCode: number;
  notes: string;
}
export interface Credentials {
  username: string;
  password: string;
}

interface RegisterBody {
  username: string;
  password: string;
  display_name: string;
}
interface BulkStatusBody {
  pair_id: number;
  event_ids: string[];
  status: string;
}
interface GenBookBody {
  pair_id: number;
  title: string;
  style: string;
  use_style: boolean;
}
interface TextUploadBody {
  text: string;
  recorded_at: string;
  duration: number;
  kind: string;
}
interface OutlineSaveBody {
  outline: Outline;
  status: string;
}

// ── 错误 ────────────────────────────────────────────────────────────────
export class ApiError extends Error {
  code: number;

  constructor(message: string, code: number) {
    super(message);
    this.code = code;
  }
}

function friendly(code: number, fallback: string): string {
  if (code === 401) {
    return '登录已失效，请重新登录';
  }
  if (code === 403) {
    return '没有权限，请重新登录';
  }
  if (code === 429) {
    return '操作太频繁，请稍后再试';
  }
  if (code === 400) {
    return fallback;
  }
  if (code >= 500) {
    return '服务器开了小差，请稍后再试';
  }
  return fallback;
}

// ── 通用请求 ────────────────────────────────────────────────────────────
/**
 * JSON 请求。bodyJson 传 JSON.stringify 后的字符串；withToken 控制是否带 X-Memoir-Token。
 * 对齐 Android 端 Api.kt：所有业务请求都带 token，登录/注册不带。
 */
async function requestJson<T>(
  method: http.RequestMethod,
  path: string,
  bodyJson?: string,
  withToken: boolean = true,
  baseOverride?: string,
  connectTimeoutMs?: number,
  readTimeoutMs?: number,
): Promise<T> {
  const token = withToken ? AppConfig.getToken() : '';
  const candidates: string[] = baseOverride !== undefined
    ? [baseOverride]
    : AppConfig.getLoginBaseCandidates();
  let lastErr: ApiError = new ApiError('连不上服务器，检查网络或服务器地址', -1);
  for (const base of candidates) {
    const url = base + path;
    const options: http.HttpRequestOptions = {
      method: method,
      header: {
        'Content-Type': 'application/json',
        'X-Memoir-Token': token,
      },
      expectDataType: http.HttpDataType.STRING,
      connectTimeout: connectTimeoutMs !== undefined ? connectTimeoutMs : 10000,
      readTimeout: readTimeoutMs !== undefined ? readTimeoutMs : 30000,
    };
    if (bodyJson !== undefined) {
      options.extraData = bodyJson;
    }
    const req = http.createHttp();
    try {
      const resp = await req.request(url, options);
      const code = resp.responseCode;
      const raw = typeof resp.result === 'string' ? resp.result : '';
      if (code < 200 || code >= 300) {
        let detail = '';
        try {
          const obj = JSON.parse(raw) as Record<string, Object>;
          const d = obj['detail'];
          if (typeof d === 'string') {
            detail = d;
          }
        } catch (err) {
          detail = raw;
        }
        // 服务器已应答（401/403/429/4xx 等）：换线路没有意义，直接返回真实原因
        throw new ApiError(friendly(code, detail || '请求失败'), code);
      }
      if (baseOverride === undefined && base !== AppConfig.getBaseUrl()) {
        await AppConfig.setBaseUrl(base);
      }
      return JSON.parse(raw) as T;
    } catch (err) {
      if (err instanceof ApiError && err.code !== -1) {
        AppLog.error('api', `${path} → ${err.message}`);
        throw err;
      }
      lastErr = new ApiError('连不上服务器，检查网络或服务器地址', -1);
    } finally {
      req.destroy();
    }
  }
  AppLog.error('api', `${path} → 网络错误（已尝试 ${candidates.length} 条线路）`);
  throw lastErr;
}

// ── 业务接口 ────────────────────────────────────────────────────────────
export async function login(username: string, password: string): Promise<AccountInfo> {
  const body: Credentials = { username: username, password: password };
  const json = JSON.stringify(body);
  const candidates = AppConfig.getLoginBaseCandidates();
  let lastErr: ApiError = new ApiError('连不上服务器，检查网络或服务器地址', -1);
  for (const base of candidates) {
    try {
      const acc = await requestJson<AccountInfo>(
        http.RequestMethod.POST,
        '/api/ai/memoir/account/login',
        json,
        false,
        base,
        3000,
        8000,
      );
      await AppConfig.setBaseUrl(base);
      return acc;
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.code !== -1) {
          throw err;   // 服务器已应答（账号/密码错等），不再换线
        }
        lastErr = err;
      } else {
        lastErr = new ApiError('连不上服务器，检查网络或服务器地址', -1);
      }
    }
  }
  throw lastErr;
}

export async function register(
  username: string,
  password: string,
  displayName: string,
): Promise<AccountInfo> {
  const body: RegisterBody = {
    username: username,
    password: password,
    display_name: displayName,
  };
  return await requestJson<AccountInfo>(
    http.RequestMethod.POST,
    '/api/ai/memoir/account/register',
    JSON.stringify(body),
    false,
  );
}

export async function appVersion(): Promise<AppVersionInfo> {
  return await requestJson<AppVersionInfo>(http.RequestMethod.GET, '/api/ai/memoir/app/version');
}

export async function profile(): Promise<ProfileResult> {
  return await requestJson<ProfileResult>(http.RequestMethod.GET, '/api/ai/memoir/app/profile');
}

// ── 以下接口覆盖 Android 端全部能力 ────────────────────────────────────
function pid(): number {
  return AppConfig.getPairId();
}

/** 时间线 / 最近讲过的事（拉取成功即落缓存，断网读缓存） */
export async function timeline(sort: 'time' | 'recent', includePending: boolean, limit: number): Promise<MemoirEvent[]> {
  const pending = includePending ? '&include_pending=true' : '&status=confirmed';
  const s = sort === 'recent' ? '&sort=recent' : '';
  const cacheKey = limit >= 100 ? (sort === 'recent' ? 'timeline_recent' : 'timeline') : '';
  try {
    const r = await requestJson<TimelineResult>(
      http.RequestMethod.GET,
      `/api/ai/memoir/timeline?pair_id=${pid()}&limit=${limit}${pending}${s}`,
    );
    if (cacheKey) {
      LocalCache.putRaw(cacheKey, r, pid());
    }
    return r.items;
  } catch (err) {
    if (cacheKey) {
      const cached = LocalCache.get(cacheKey, pid());
      if (cached.length > 0) {
        return (JSON.parse(cached) as TimelineResult).items;
      }
    }
    throw err as Error;
  }
}

function safeKey(s: string): string {
  return s.replace(/[^A-Za-z0-9_-]/g, '_');
}

function cachedTimeline(key: string): MemoirEvent[] | null {
  const raw = LocalCache.get(key, pid());
  if (raw.length === 0) {
    return null;
  }
  try {
    const r = JSON.parse(raw) as TimelineResult;
    return Array.isArray(r.items) ? r.items : null;
  } catch (err) {
    return null;
  }
}

/** 断网时读上一次存下来的时间线；没存过返回 null */
export function timelineCached(): MemoirEvent[] | null {
  return cachedTimeline('timeline');
}

/** 断网时读「最近讲的」那一份 */
export function timelineRecentCached(): MemoirEvent[] | null {
  return cachedTimeline('timeline_recent');
}

/** 事件详情（含正文/原话/同故事兄弟），拉取成功即落缓存 */
export async function eventDetail(eventId: string): Promise<EventDetail> {
  const d = await requestJson<EventDetail>(
    http.RequestMethod.GET, `/api/ai/memoir/events/${encodeURIComponent(eventId)}`,
  );
  LocalCache.putRaw(`ev_${safeKey(eventId)}`, d, pid());
  return d;
}

/** 断网时读手机上存过的那一份详情；没存过返回 null */
export function eventDetailCached(eventId: string): EventDetail | null {
  const raw = LocalCache.get(`ev_${safeKey(eventId)}`, pid());
  if (raw.length === 0) {
    return null;
  }
  try {
    return JSON.parse(raw) as EventDetail;
  } catch (err) {
    return null;
  }
}

export interface EventPatchBody {
  summary?: string;
  content?: string;
  time_label?: string;
  people?: string[];
  place_name?: string;
  original_quote?: string;
  emotion?: string;
  chapter?: string;
}
/** 单事件纠错：只提交改动过的字段 */
export async function patchEvent(eventId: string, patch: EventPatchBody): Promise<EventDetail> {
  return await requestJson<EventDetail>(
    http.RequestMethod.PATCH,
    `/api/ai/memoir/events/${encodeURIComponent(eventId)}`,
    JSON.stringify(patch),
  );
}
export async function setEventStatus(eventId: string, status: string): Promise<EventDetail> {
  return await requestJson<EventDetail>(
    http.RequestMethod.POST,
    `/api/ai/memoir/events/${encodeURIComponent(eventId)}/status`,
    JSON.stringify({ status: status }),
  );
}
export async function bulkStatus(eventIds: string[], status: string): Promise<number> {
  const body: BulkStatusBody = {
    pair_id: pid(), event_ids: eventIds, status: status,
  };
  const r = await requestJson<Record<string, Object>>(
    http.RequestMethod.POST, '/api/ai/memoir/events/bulk-status', JSON.stringify(body),
  );
  const u = r['updated'];
  return typeof u === 'number' ? u : 0;
}

/** 名词纠错：先看影响面，再执行 */
export async function termPreview(old: string): Promise<TermHit> {
  return await requestJson<TermHit>(
    http.RequestMethod.POST, '/api/ai/memoir/app/event/term/preview',
    JSON.stringify({ old: old }),
  );
}
export async function termReplace(old: string, newValue: string): Promise<TermResult> {
  return await requestJson<TermResult>(
    http.RequestMethod.POST, '/api/ai/memoir/app/event/term/replace',
    JSON.stringify({ old: old, new: newValue }),
  );
}

/** 人物 */
export async function people(): Promise<Person[]> {
  try {
    const r = await requestJson<PeopleResult>(http.RequestMethod.GET, `/api/ai/memoir/people?pair_id=${pid()}`);
    LocalCache.putRaw('people', r, pid());
    return r.items;
  } catch (err) {
    const cached = LocalCache.get('people', pid());
    if (cached.length > 0) {
      return (JSON.parse(cached) as PeopleResult).items;
    }
    throw err as Error;
  }
}
export async function personEvents(personId: string): Promise<MemoirEvent[]> {
  const r = await requestJson<TimelineResult>(
    http.RequestMethod.GET,
    `/api/ai/memoir/people/${encodeURIComponent(personId)}/events?pair_id=${pid()}&include_pending=true`,
  );
  return r.items;
}

/** 图谱 + 快照 */
export async function graph(ego: boolean): Promise<MemoirGraph> {
  try {
    const g = await requestJson<MemoirGraph>(
      http.RequestMethod.GET, `/api/ai/memoir/graph?pair_id=${pid()}&ego=${ego ? 'true' : 'false'}`,
    );
    LocalCache.putRaw('graph', g, pid());
    return g;
  } catch (err) {
    const cached = LocalCache.get('graph', pid());
    if (cached.length > 0) {
      return JSON.parse(cached) as MemoirGraph;
    }
    throw err as Error;
  }
}
export async function graphSnapshots(): Promise<GraphSnapshot[]> {
  const r = await requestJson<SnapshotsResult>(
    http.RequestMethod.GET, `/api/ai/memoir/graph/snapshots?pair_id=${pid()}`,
  );
  return r.items;
}
export async function graphSnapshot(snapshotId: string): Promise<GraphSnapshot> {
  return await requestJson<GraphSnapshot>(http.RequestMethod.GET, `/api/ai/memoir/graph/snapshots/${encodeURIComponent(snapshotId)}`);
}
export async function saveGraphSnapshot(note: string): Promise<GraphSnapshot> {
  return await requestJson<GraphSnapshot>(
    http.RequestMethod.POST, `/api/ai/memoir/graph/snapshot?pair_id=${pid()}&note=${encodeURIComponent(note)}`,
  );
}

/** 文档 */
export async function docs(scope: string): Promise<MemoirDoc[]> {
  const key = `docs_${scope}`;
  try {
    const r = await requestJson<DocsResult>(
      http.RequestMethod.GET, `/api/ai/memoir/docs?pair_id=${pid()}&scope=${scope}`,
    );
    LocalCache.putRaw(key, r, pid());
    return r.items;
  } catch (err) {
    const cached = LocalCache.get(key, pid());
    if (cached.length > 0) {
      return (JSON.parse(cached) as DocsResult).items;
    }
    throw err as Error;
  }
}
export async function docDetail(docId: string): Promise<MemoirDoc> {
  const key = `doc_${docId}`;
  try {
    const d = await requestJson<MemoirDoc>(http.RequestMethod.GET, `/api/ai/memoir/docs/${encodeURIComponent(docId)}`);
    LocalCache.putRaw(key, d, pid());
    return d;
  } catch (err) {
    const cached = LocalCache.get(key, pid());
    if (cached.length > 0) {
      return JSON.parse(cached) as MemoirDoc;
    }
    throw err as Error;
  }
}
export async function docStatus(): Promise<DocStatus> {
  return await requestJson<DocStatus>(http.RequestMethod.GET, '/api/ai/memoir/app/doc/status');
}

// ── 书稿网页：阅读窗只认这一份（2026-12-06）─────────────────────────────
// 整页 HTML 原样拿回来存成本机文件，Web 只负责显示。
// 正文、目录、锚点、A± 字号、深色模式全在这份 HTML 里 —— 安卓 / 鸿蒙 / 浏览器同一份排版。
function bookDir(): string {
  return `${AppConfig.getFilesDir()}/books`;
}

function htmlFile(docId: string): string {
  const safe = docId.replace(/[^A-Za-z0-9_-]/g, '_').slice(0, 64);
  return `${bookDir()}/${safe}.html`;
}

/** 本机存过的那一份（没有就返回空串） */
export function docHtmlCached(docId: string): string {
  const p = htmlFile(docId);
  try {
    if (!fileIo.accessSync(p)) {
      return '';
    }
    return fileIo.readTextSync(p);
  } catch (err) {
    return '';
  }
}

/**
 * 拉最新一版整页 HTML，写成本机文件，返回文件路径。
 * 先写 .tmp 再改名：写一半断了不会留半页顶掉旧的那份。
 */
export async function docHtml(docId: string): Promise<string> {
  const url = AppConfig.getBaseUrl() + `/api/ai/memoir/docs/${encodeURIComponent(docId)}/html`;
  const options: http.HttpRequestOptions = {
    method: http.RequestMethod.GET,
    header: { 'X-Memoir-Token': AppConfig.getToken() },
    expectDataType: http.HttpDataType.STRING,
    connectTimeout: 15000,
    readTimeout: 30000,
  };
  const req = http.createHttp();
  let html = '';
  try {
    const resp = await req.request(url, options);
    const code = resp.responseCode;
    html = typeof resp.result === 'string' ? resp.result : '';
    if (code < 200 || code >= 300) {
      throw new ApiError(friendly(code, '读不到这一章'), code);
    }
    if (html.length === 0) {
      throw new ApiError('这一版还是空的', -1);
    }
  } catch (err) {
    if (err instanceof ApiError) {
      throw err;
    }
    throw new ApiError('连不上服务器，检查网络或服务器地址', -1);
  } finally {
    req.destroy();
  }
  const dir = bookDir();
  try {
    if (!fileIo.accessSync(dir)) {
      fileIo.mkdirSync(dir);
    }
  } catch (err) {
    AppLog.error('api', '建 books 目录失败');
  }
  const path = htmlFile(docId);
  const tmp = `${path}.tmp`;
  try {
    const f = fileIo.openSync(tmp, fileIo.OpenMode.READ_WRITE | fileIo.OpenMode.CREATE | fileIo.OpenMode.TRUNC);
    fileIo.writeSync(f.fd, html);
    fileIo.closeSync(f);
    if (fileIo.accessSync(path)) {
      fileIo.unlinkSync(path);
    }
    fileIo.renameSync(tmp, path);
  } catch (err) {
    AppLog.error('api', '书稿 HTML 落盘失败');
    throw new ApiError('这一章存不到手机里', -1);
  }
  return path;
}

/** 生成回忆录（入队，异步） */
export async function generateBook(title: string, style: string): Promise<QueuedJob> {
  const body: GenBookBody = { pair_id: pid(), title: title, style: style, use_style: true };
  return await requestJson<QueuedJob>(http.RequestMethod.POST, '/api/ai/memoir/book/generate', JSON.stringify(body));
}

/** 结构大纲 */
export async function outlineSuggest(order: string): Promise<Outline> {
  return await requestJson<Outline>(
    http.RequestMethod.GET, `/api/ai/memoir/app/outline/suggest?order=${order}`,
  );
}
export async function outlineLatest(): Promise<Outline | null> {
  const r = await requestJson<Record<string, Object>>(http.RequestMethod.GET, '/api/ai/memoir/app/outline/latest');
  const o = r['outline'];
  if (!o) {
    return null;
  }
  return o as Outline;
}
export async function outlineSave(outline: Outline, statusValue: string): Promise<Record<string, Object>> {
  const body: OutlineSaveBody = { outline: outline, status: statusValue };
  return await requestJson<Record<string, Object>>(
    http.RequestMethod.POST, '/api/ai/memoir/app/outline/save', JSON.stringify(body),
  );
}
export async function outlineGenerate(style: string): Promise<QueuedJob> {
  return await requestJson<QueuedJob>(
    http.RequestMethod.POST, '/api/ai/memoir/app/outline/generate',
    JSON.stringify({ style: style, use_style: true }),
  );
}

/** 盘点 / 接续 / 状态 / 任务 */
export async function coverage(refresh: boolean): Promise<Coverage> {
  const r = await requestJson<Coverage>(
    http.RequestMethod.GET, `/api/ai/memoir/app/coverage?refresh=${refresh ? 'true' : 'false'}`,
  );
  LocalCache.putRaw('coverage', r, pid());
  return r;
}
/** 断网时读手机里存的那份盘点；没存过返回 null */
export function coverageCached(): Coverage | null {
  const raw = LocalCache.get('coverage', pid());
  if (raw.length === 0) {
    return null;
  }
  try {
    return JSON.parse(raw) as Coverage;
  } catch (err) {
    return null;
  }
}
export async function continuation(): Promise<Continuation> {
  return await requestJson<Continuation>(http.RequestMethod.GET, '/api/ai/memoir/app/continuation');
}

// ── 采访引导（2026-12-17）──────────────────────────────────────────────
const INTERVIEW_KEY: string = 'interview_session';

/** 断网/秒开：读手机上存的上一份采访会话 */
export function interviewSessionCached(): InterviewSession | null {
  const raw = LocalCache.get(INTERVIEW_KEY, pid());
  if (raw.length === 0) {
    return null;
  }
  try {
    return JSON.parse(raw) as InterviewSession;
  } catch (err) {
    return null;
  }
}

export async function interviewSession(): Promise<InterviewSession> {
  const r = await requestJson<InterviewSession>(
    http.RequestMethod.GET, '/api/ai/memoir/app/interview/session');
  LocalCache.putRaw(INTERVIEW_KEY, r, pid());
  return r;
}

export async function interviewDone(topicId: string): Promise<InterviewSession> {
  const r = await requestJson<InterviewSession>(
    http.RequestMethod.POST, '/api/ai/memoir/app/interview/topic/done',
    JSON.stringify({ topic_id: topicId }));
  LocalCache.putRaw(INTERVIEW_KEY, r, pid());
  return r;
}

export async function interviewKeep(): Promise<InterviewSession> {
  const r = await requestJson<InterviewSession>(
    http.RequestMethod.POST, '/api/ai/memoir/app/interview/topic/keep', '{}');
  LocalCache.putRaw(INTERVIEW_KEY, r, pid());
  return r;
}

export async function interviewRefresh(): Promise<InterviewSession> {
  const r = await requestJson<InterviewSession>(
    http.RequestMethod.POST, '/api/ai/memoir/app/interview/suggestions/refresh', '{}');
  LocalCache.putRaw(INTERVIEW_KEY, r, pid());
  return r;
}

export async function interviewDialogue(role: string, text: string): Promise<InterviewSession> {
  const r = await requestJson<InterviewSession>(
    http.RequestMethod.POST, '/api/ai/memoir/app/interview/dialogue',
    JSON.stringify({ role: role, text: text }));
  LocalCache.putRaw(INTERVIEW_KEY, r, pid());
  return r;
}

export async function interviewTts(text: string): Promise<InterviewTts> {
  return await requestJson<InterviewTts>(
    http.RequestMethod.POST, '/api/ai/memoir/app/interview/tts',
    JSON.stringify({ text: text }));
}

export async function interviewAsr(audioBase64: string): Promise<InterviewAsr> {
  return await requestJson<InterviewAsr>(
    http.RequestMethod.POST, '/api/ai/memoir/app/interview/asr_json',
    JSON.stringify({ audio_base64: audioBase64, format: 'wav' }));
}
export async function extractPending(): Promise<ExtractPending> {
  return await requestJson<ExtractPending>(http.RequestMethod.GET, '/api/ai/memoir/app/extract/pending');
}
export async function extract(): Promise<QueuedJob> {
  return await requestJson<QueuedJob>(http.RequestMethod.POST, '/api/ai/memoir/app/extract', '{}');
}
export async function jobs(limit: number): Promise<JobBrief[]> {
  const r = await requestJson<JobsResult>(http.RequestMethod.GET, `/api/ai/memoir/app/jobs?limit=${limit}`);
  return r.items;
}
export async function recordings(): Promise<RecordingBrief[]> {
  // 后端返回裸数组：原来按 {items:[]} 读会拿到 undefined，整张「录音记录」直接空掉。
  // 🔴 再加一道 Array.isArray 兜底：万一哪天外层包了壳，也只是这一块空，
  //    不会因为 for...of 抛异常把整页数据带崩（2026-12-08）。
  const arr = await requestJson<RecordingWire[]>(
    http.RequestMethod.GET, `/api/ai/memoir/recordings?pair_id=${pid()}&limit=300`,
  );
  const list: RecordingWire[] = Array.isArray(arr) ? arr : [];
  const out: RecordingBrief[] = [];
  for (const r of list) {
    out.push({
      id: r.id,
      duration_sec: r.duration ? r.duration : 0,
      recorded_at: r.recorded_at ? r.recorded_at : '',
      status: r.status ? r.status : '',
      chars: r.transcript_chars ? r.transcript_chars : 0,
      source_type: r.source_type ? r.source_type : '',
    });
  }
  return out;
}
export async function stats(): Promise<Stats> {
  return await requestJson<Stats>(http.RequestMethod.GET, `/api/ai/memoir/stats?pair_id=${pid()}`);
}
export async function syncSummary(): Promise<SyncSummary> {
  return await requestJson<SyncSummary>(http.RequestMethod.GET, '/api/ai/memoir/app/sync/summary');
}

/** 打字说一段 */
export async function uploadText(text: string, recordedAt: string, durationSec: number): Promise<QueuedJob> {
  const body: TextUploadBody = {
    text: text, recorded_at: recordedAt, duration: durationSec, kind: 'memoir',
  };
  return await requestJson<QueuedJob>(http.RequestMethod.POST, '/api/ai/memoir/app/upload/text', JSON.stringify(body));
}
