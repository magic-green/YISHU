// 后端返回结构（对齐 Android net/Models.kt）。字段用可选，兼容老后端缺字段。
// 注：账号/profile 类型在 Api.ets 里已有（AccountInfo/ProfileResult），这里不重复。

export interface StorySibling {
  id: string;
  summary: string;
  time_label?: string;
}

/** 事件——Android MemoirEvent 全字段 */
export interface MemoirEvent {
  id: string;
  time_label: string;
  time_display?: string;
  kind?: string;          // episode / habit / setting
  year_start?: number | null;
  summary: string;
  content?: string;
  original_quote?: string;
  people?: string[];
  place?: string;
  status?: string;        // pending / confirmed / conflict / archived
  emotion?: string;
  chapter?: string;
  topic?: string;
  story_id?: string;
  story_title?: string;
  story_siblings?: StorySibling[];
  recorded_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface TimelineResult {
  pair_id?: number;
  count?: number;
  items: MemoirEvent[];
}

export interface EventDetail extends MemoirEvent {
  people_detail?: Person[];
}

export interface Person {
  id: string;
  name: string;
  relation?: string;
  background?: string;
  first_seen_year?: number | null;
  event_count?: number;
}

export interface PeopleResult {
  pair_id?: number;
  items: Person[];
}

export interface TermHit {
  old?: string;
  events?: number;
  people?: string[];
  places?: string[];
  samples?: string[];
}
export interface TermResult {
  events?: number;
  people_renamed?: number;
  people_merged?: number;
  places_renamed?: number;
  places_merged?: number;
  summary?: string;
}

export interface DocStatus {
  last_recording_at?: string | null;
  asr_pending?: number;
  last_extract_at?: string | null;
  last_doc_at?: string | null;
  last_doc_title?: string;
  last_doc_version?: number;
  last_doc_word_count?: number;
  chars_since_doc?: number;
  recordings_since_doc?: number;
  events_since_doc?: number;
  event_chars_since_doc?: number;
  server_time?: string;
}

export interface JobBrief {
  id: string;
  job_type: string;
  status: string;
  progress?: number;
  error?: string;
  created_at?: string;
  token_label?: string;
}
export interface JobsResult {
  items: JobBrief[];
}

export interface RecordingBrief {
  id: string;
  duration_sec?: number;
  recorded_at?: string;
  status?: string;
  chars?: number;
  source_type?: string;
}
export interface RecordingsResult {
  items: RecordingBrief[];
}

export interface SyncDocBrief {
  id: string;
  title: string;
  version: number;
  word_count: number;
  created_at?: string | null;
  doc_type?: string;
}
export interface SyncSummary {
  events_total?: number;
  events_confirmed?: number;
  events_pending?: number;
  latest_recorded_at?: string | null;
  docs_total?: number;
  docs?: SyncDocBrief[];
  graph_people?: number;
  graph_edges?: number;
  graph_events?: number;
  people?: number;
  recordings?: number;
  server_time?: string | null;
}

export interface GraphNode {
  id: string;
  name: string;
  relation?: string;
  first_seen_year?: number | null;
  event_count?: number;
  ego?: boolean;
  chapters?: string[];
}
export interface GraphEdge {
  source: string;
  target: string;
  weight: number;
}
export interface GraphStats {
  people?: number;
  edges?: number;
  events?: number;
}
export interface MemoirGraph {
  nodes: GraphNode[];
  edges: GraphEdge[];
  stats?: GraphStats;
  events?: number;
  year_min?: number | null;
  year_max?: number | null;
}
export interface GraphSnapshot {
  id: string;
  version?: number;
  doc_id?: string | null;
  node_count?: number;
  edge_count?: number;
  event_count?: number;
  note?: string;
  created_at?: string | null;
  graph?: MemoirGraph;
}
export interface SnapshotsResult {
  items: GraphSnapshot[];
}

export interface DocOutlineItem {
  index: number;
  title: string;
  offset?: number;
  chars?: number;
  /** 2=章 3=节，老缓存没有就当章 */
  level?: number;
}
export interface MemoirDoc {
  id: string;
  title: string;
  version: number;
  word_count: number;
  created_at?: string | null;
  content?: string;
  outline?: DocOutlineItem[];
}
export interface DocsResult {
  items: MemoirDoc[];
}

export interface CoverageEvent {
  id: string;
  summary: string;
  time_label: string;
  chapter?: string;
}
export interface CoverageGroup {
  key: string;
  title: string;
  count: number;
  events: CoverageEvent[];
}
export interface BlankYear {
  key: string;
  title: string;
  hint: string;
}
export interface Coverage {
  spoken_count?: number;
  unfinished_count?: number;
  blank_count?: number;
  headline?: string;
  spoken?: CoverageGroup[];
  unfinished?: CoverageEvent[];
  blank_years?: BlankYear[];
  promise_words?: string;
  open_threads?: string[];
  next_promise?: string;
  refresh_triggered?: number;
}

export interface OutlinePiece {
  id: string;
  title: string;
  event_ids: string[];
  word_count?: number;
  note?: string;
  topic?: string;
}
export interface OutlineChapter {
  id: string;
  title: string;
  group_key?: string;
  pieces: OutlinePiece[];
}
export interface Outline {
  title: string;
  order?: string;
  chapters: OutlineChapter[];
  chapter_count?: number;
  piece_count?: number;
  event_count?: number;
  hint?: string;
}

export interface LastRecord {
  id: string;
  recorded_at: string;
  time_label?: string;
  duration?: number;
  chars?: number;
  last_words?: string;
}
export interface RecentEvent {
  id: string;
  summary: string;
  time_label?: string;
  chapter?: string;
  pending?: boolean;
}
export interface PendingThread {
  id: string;
  summary: string;
  time_label?: string;
  chapter?: string;
}
export interface Continuation {
  has_last?: boolean;
  last?: LastRecord | null;
  open_threads?: string[];
  pending_events?: PendingThread[];
  recent_events?: RecentEvent[];
  hint?: string;
}

export interface Stats {
  recordings?: number;
  events?: number;
  events_confirmed?: number;
  events_pending?: number;
  people?: number;
  places?: number;
  docs?: number;
  llm_enabled?: boolean;
}

export interface ExtractPending {
  transcribed?: number;
  asr_pending?: number;
  recording_ids?: string[];
  minutes?: number;
  llm_enabled?: boolean;
}

export interface QueuedJob {
  queued?: number;
  job_id?: string;
  asr_pending?: number;
  note?: string;
}

// ── 常量：固定顺序 ──
export const TOPIC_ORDER: string[] = [
  '家与亲人', '上学读书', '工作谋生', '玩的事情',
  '吃穿住行', '身体病痛', '时代变化', '其他',
];
export const KIND_ORDER: string[] = ['episode', 'habit', 'setting'];

export function kindLabel(kind: string | undefined): string {
  if (kind === 'habit') {
    return '常这样';
  }
  if (kind === 'setting') {
    return '那时候就是那样';
  }
  return '那一件事';
}

export function isPending(e: MemoirEvent): boolean {
  return e.status === 'pending';
}
export function isArchived(e: MemoirEvent): boolean {
  return e.status === 'archived';
}
export function eventCategory(e: MemoirEvent): string {
  if (e.topic && e.topic.length > 0) {
    return e.topic;
  }
  if (e.chapter && e.chapter.length > 0) {
    return e.chapter;
  }
  return '其他';
}

// ── 一条已上传的录音（记录页「电脑上的录音」+ 统计）──────────────
// 对齐 Android Models.kt RecordingBrief 的 isPendingAsr / isFailed / statusLabel / sourceLabel。

export function recFailed(r: RecordingBrief): boolean {
  return r.status === 'failed';
}

export function recPendingAsr(r: RecordingBrief): boolean {
  return r.status === 'asr_pending';
}

export function recDuplicate(r: RecordingBrief): boolean {
  return (r.status ?? '').toLowerCase() === 'duplicate';
}

/**
 * 老人看得懂的状态。🔴 必须带主语「电脑」——转写、整理、成文全在 PC 上跑，
 * 只写「正在转写…」人会以为是手机在干活（2026-11-26 owner 亲自提的误解）。
 */
export function recStatusLabel(r: RecordingBrief): string {
  const s = r.status ?? '';
  if (s === 'asr_pending') {
    return '已在电脑上排队转写…';
  }
  if (s === 'transcribed') {
    return '电脑转写好了';
  }
  if (s === 'extracted') {
    return '已整理成事';
  }
  if (s === 'reviewed') {
    return '已整理 · 已核对';
  }
  if (s === 'failed') {
    return '电脑转写失败，稍后自动重试';
  }
  if (s === 'duplicate') {
    return '同一段重复上传 · 已合并';
  }
  if (s.length === 0) {
    return '已传到电脑';
  }
  return s;
}

export function recSourceLabel(r: RecordingBrief): string {
  const t = r.source_type ?? '';
  if (t === 'watch') {
    return '手表';
  }
  if (t === 'interview') {
    return '访谈';
  }
  return '手机';
}

/** 录音时长的人话：0 → 未知，<60 → N 秒，整分 → N 分钟，否则 N 分M 秒 */
export function humanDuration(sec: number): string {
  if (sec <= 0) {
    return '时长未知';
  }
  if (sec < 60) {
    return `${sec} 秒`;
  }
  if (sec % 60 === 0) {
    return `${sec / 60} 分钟`;
  }
  return `${Math.floor(sec / 60)} 分${sec % 60} 秒`;
}


// ── 采访引导（2026-12-17，对齐安卓 net/Models.kt）─────────────────────
export interface InterviewTopic {
  id: string;
  title: string;
  question: string;
  hint: string;
  reason: string;
  status?: string;
}
export interface InterviewLine {
  role: string;
  text: string;
  at?: string;
}
export interface InterviewSession {
  pair_id?: number;
  display_name?: string;
  first_time?: boolean;
  opening: string;
  speak_text: string;
  confirm_text?: string;
  current?: InterviewTopic | null;
  alternatives?: InterviewTopic[];
  done_titles?: string[];
  history?: InterviewLine[];
  updated_at?: string;
  next_speak?: string;
}
export interface TtsSegment {
  text: string;
  start_ms: number;
  end_ms: number;
}
export interface InterviewTts {
  ok: boolean;
  audio?: string;
  mime?: string;
  duration_ms?: number;
  segments?: TtsSegment[];
  cached?: boolean;
  error?: string;
}
export interface InterviewAsr {
  text: string;
  error?: string;
  elapsed_ms?: number;
}
