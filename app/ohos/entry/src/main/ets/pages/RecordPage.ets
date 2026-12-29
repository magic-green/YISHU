import { abilityAccessCtrl, Permissions, common } from '@kit.AbilityKit';
import { promptAction, router, window } from '@kit.ArkUI';
import { preferences } from '@kit.ArkData';
import { util } from '@kit.ArkTS';
import { BusinessError } from '@kit.BasicServicesKit';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { Recorder, RecordResult, RecorderEvents, SegmentPiece } from '../common/Recorder';
import { DraftStore, Draft } from '../common/DraftStore';
import { uploadDraft, UploadResult } from '../common/Uploader';
import { SegmentSpool } from '../common/SegmentSpool';
import { Tone } from '../common/Tone';
import { InterviewPlayer } from '../common/InterviewPlayer';
import { AppConfig } from '../common/Config';
import { Continuation, RecentEvent, MemoirEvent, JobBrief, ExtractPending, RecordingBrief, Stats, InterviewSession, InterviewTts, InterviewTopic, TtsSegment, isArchived, isPending, eventCategory, kindLabel, recFailed, recPendingAsr, recDuplicate, recStatusLabel, recSourceLabel, humanDuration } from '../common/Models';
import * as Api from '../common/Api';
import { EventDetailDialog } from '../components/EventDetailDialog';
import { GearButton } from '../components/GearButton';
import { RECORD_BUSY, WARM_PRIMARY, WARM_PRIMARY_DARK, WARM_ACCENT, WARM_RED, TEXT_PRIMARY, TEXT_SECONDARY, TEXT_ON_PRIMARY, TEXT_HINT, DIVIDER, BG_CARD, BG_TINT, SUCCESS, CARD_STROKE, CARD_SHADOW, SECTION_RULE, R_CARD_LG, R_CARD_SM, R_PILL } from '../common/Theme';

// ── 波形节奏（2026-12-07 owner：「波形走的太快，减慢到 1 分钟一个屏幕宽」）──
// 一格 = 750ms，80 格正好 60 秒；一格宽随屏幕算（见 build 里的 onAreaChange），
// 所以 80 格刚好铺满一屏宽 —— 一屏 60 秒，慢到能看清「我刚才那句话在这一段里」。
const WAVE_BARS: number = 80;
const WAVE_STEP_MS: number = 750;

@Component
export struct RecordPage {
  private recorder: Recorder = new Recorder();
  @State recording: boolean = false;
  @State level: number = 0;          // 当前音量（画波形）
  @State elapsed: string = '00:00';  // 录音时长
  @State silenceLeft: number = 0;    // 静音倒数
  @State drafts: Draft[] = [];
  @State uploadedIds: string[] = [];
  @State uploadingId: string = '';
  @State statusText: string = '';
  @State tipText: string = '';
  // 全功能补齐字段
  @State greeting: string = '今天，想说点什么？';
  @State continuation: Continuation | null = null;
  @State recentEvents: MemoirEvent[] = [];
  @State extractPending: number = 0;
  @State extractTranscribed: number = 0;
  @State extracting: boolean = false;
  @State pipelineText: string = '';
  @State showTypeDialog: boolean = false;
  @State typeText: string = '';
  @State showStopDialog: boolean = false;
  @State stopReason: string = '';
  @State selectedEvent: MemoirEvent | null = null;
  // ── 采访引导（2026-12-17）──
  @State interview: InterviewSession | null = null;
  @State reporterText: string = '';
  @State replyText: string = '';
  @State showReply: boolean = false;
  @State interviewStatus: string = '';
  @State muted: boolean = false;
  @State speaking: boolean = false;
  @State segTexts: string[] = [];
  @State activeSegIndex: number = -1;
  @State showInterrupt: boolean = false;
  @State showStartMuted: boolean = false;
  @State showConfirm: boolean = false;
  @State paused: boolean = false;
  // 折叠：默认 3 行，展开态写本机（对齐 Android SectionFold）
  @State foldRecent: boolean = false;
  @State foldDrafts: boolean = false;
  @State foldRecs: boolean = false;
  private foldLimit: number = 3;
  // 录音列表 + 7/30 天统计（对齐 Android 记录页）
  @State recList: RecordingBrief[] = [];
  @State statRange: number = 7;
  @State statSummary: string = '';
  @State bottomStats: string = '';
  @State barHeights: number[] = [];
  // 「电脑上的录音」区块（对齐 Android fragment_record ⑤-b）
  @State recRangeText: string = '';
  @State upToDateText: string = '';
  @State upToDateColor: string = '#4A8062';
  @State syncingPc: boolean = false;
  @State recHintText: string = '';
  // 登录态变更通知（设置页登录/退出后，本页要立刻跟着变）
  // 🔴 Tabs 里的页面常驻，aboutToAppear 只跑一次 —— 早先登录完返回首页仍是「未登录」，
  //    必须杀进程才更新（2026-12-06 owner 反馈）。靠这个时间戳驱动重刷。
  @StorageLink('loginEpoch') @Watch('onLoginEpoch') loginEpoch: number = 0;
  // 配置就绪通知：EntryAbility 把 token/baseUrl/草稿目录读完之后写这个时间戳。
  // 正常情况下页面是「配置就绪后才铺」的，这里再兜一层 —— 万一哪天启动器又抢跑，
  // 收到这个变化就整页重拉，不至于停在「本机录音 0 段 / 已记录 0 段」（2026-12-08）。
  @StorageLink('cfgEpoch') @Watch('onLoginEpoch') cfgEpoch: number = 0;
  // 录音波形：80 格电平历史，一格 750ms（一屏正好 60 秒）
  @State waveform: number[] = [];
  @State waveBarW: number = 3;          // 一格宽，按屏幕实宽算
  private waveLastMs: number = 0;
  private wavePeak: number = 0;
  // 边录边传：录音还在进行就把刚说完的一段送上去（对齐 Android SegmentSpool）
  @State segSent: number = 0;
  private spool: SegmentSpool = new SegmentSpool();
  private currentRecId: string = '';   // 本次录音 id = 服务端 upload_id = 草稿 id
  private recordedAtIso: string = '';
  private startMs: number = 0;
  private tickTimer: number = -1;
  private autoRefreshTimer: number = -1;
  private ctx: common.Context = getContext(this) as common.Context;
  // ── 采访内部状态 ──
  private interviewPlayer: InterviewPlayer = new InterviewPlayer();
  private recordingKind: string = 'manual';
  private pendingKind: string = 'manual';
  private guidancePurpose: string = '';
  private guidanceWaiting: boolean = false;
  private reporterSegments: TtsSegment[] = [];
  private highlightTimer: number = -1;
  private highlightStart: number = 0;
  private speechSeq: number = 0;
  private liveReply: string = '';
  private captionTimer: number = -1;
  private captionCursor: number = 0;
  private captionInFlight: boolean = false;
  private pausedAt: number = 0;
  private pausedTotal: number = 0;
  private mutedPref: preferences.Preferences | null = null;
  private subtitleScroller: Scroller = new Scroller();

  private detailController: CustomDialogController = new CustomDialogController({
    builder: EventDetailDialog({
      event: this.selectedEvent as MemoirEvent,
      onChanged: () => { this.loadRecent(); },
    }),
    autoCancel: true,
    customStyle: true,
  });

  aboutToAppear(): void {
    this.loadMutedPref();
    this.loadInterviewSession();
    this.startAutoRefresh();
    this.foldRecent = AppConfig.isExpanded('fold_recent_v2');
    this.foldDrafts = AppConfig.isExpanded('fold_drafts');
    this.foldRecs = AppConfig.isExpanded('fold_recordings');
    this.refreshDrafts();
    this.loadHomeData();
    this.loadRecordings();
    this.loadStats();
  }

  /** 登录 / 退出后重刷整页（由设置页写 AppStorage.loginEpoch 触发） */
  onLoginEpoch(): void {
    this.refreshDrafts();
    this.loadInterviewSession();
    this.loadHomeData();
    this.loadRecordings();
    this.loadStats();
  }

  /** 后台自动提取完成后，前台每 5 分钟静默刷新一次最近事件/接续/流水线；
   *  采访对话是独立的聊天交互，不依赖事件流水线，不在这里刷新采访会话。 */
  private startAutoRefresh(): void {
    if (this.autoRefreshTimer >= 0) {
      clearInterval(this.autoRefreshTimer);
    }
    this.autoRefreshTimer = setInterval(() => {
      if (this.recording || !AppConfig.isLoggedIn()) {
        return;
      }
      this.loadHomeData();
      this.loadRecordings();
    }, 300000);
  }

  /** 最近录音：按天分桶画柱图，同时给「说了多少」一句人话 */
  private async loadRecordings(): Promise<void> {
    // 🔴 未登录不请求：401 不该被说成「连不上服务器」，那会把「没登录」误导成「网坏了」
    //    （对齐 Android loadRecordings 里的 `if (!Config.isConfigured()) return`）
    if (!AppConfig.isLoggedIn()) {
      this.rebuildBars();
      this.recRangeText = '';
      this.upToDateText = '';
      this.recHintText = '';
      return;
    }
    try {
      const all = await Api.recordings();
      this.recList = all.slice(0, 300);
      this.rebuildBars();
      this.renderRecRange();
      this.updateUpToDate();
    } catch (err) {
      // 断网也要有柱位和一句人话，否则「这些天说了多少」是一块空白的卡片
      this.rebuildBars();
      if (this.recList.length === 0) {
        this.recRangeText = '';
        this.upToDateText = '';
        this.recHintText = '暂时连不上服务器。已经录好的都在手机上，联网后会列在这里。';
      }
    }
  }

  /** 7 天内的（按 recorded_at 落本地日期，只比日期不比时分） */
  private withinDays(iso: string | undefined, days: number): boolean {
    if (!iso || iso.length < 10) {
      return false;
    }
    const t = new Date(iso.substring(0, 10) + 'T00:00:00').getTime();
    if (isNaN(t)) {
      return false;
    }
    return t >= this.dayStart(days - 1);
  }

  /** 7 天内的优先；都为 7 天前时退回全部（对齐 Android renderRecordings） */
  private recsOrdered(): RecordingBrief[] {
    const usable = this.recList.filter((r: RecordingBrief) => !recDuplicate(r));
    const in7 = usable.filter((r: RecordingBrief) => this.withinDays(r.recorded_at, 7));
    return in7.length > 0 ? in7 : usable;
  }

  private renderRecRange(): void {
    const ordered = this.recsOrdered();
    if (ordered.length === 0) {
      this.recRangeText = '';
      this.recHintText = '这 7 天还没录过。';
      return;
    }
    this.recHintText = '';
    const shown = this.shownCount(ordered.length);
    const in7 = this.recList.some((r: RecordingBrief) => this.withinDays(r.recorded_at, 7));
    this.recRangeText = in7
      ? `显示 ${shown}/${ordered.length} 段 · 7 天内`
      : `显示 ${shown}/${ordered.length} 段（都在 7 天前）`;
  }

  /**
   * 一句话说清「手机和电脑对不对得上」。
   * 上传是纯异步的，人不该等；但需要一眼确认最后那段是不是安全到了电脑、转写完没有。
   */
  private updateUpToDate(): void {
    const ordered = this.recsOrdered();
    if (ordered.length === 0) {
      this.upToDateText = '';
      return;
    }
    const pending = ordered.filter((r: RecordingBrief) => recPendingAsr(r)).length;
    const failed = ordered.filter((r: RecordingBrief) => recFailed(r)).length;
    const when = (ordered[0].recorded_at ?? '').replace('T', ' ').substring(0, 16);
    if (failed > 0) {
      this.upToDateText = `⚠ 有 ${failed} 段没传上去——点那一段可以重传，不影响其它段`;
      this.upToDateColor = '#B04A44';
    } else if (pending > 0) {
      this.upToDateText = `电脑上还有 ${pending} 段在转写（一般十分钟内）。不用等，也不用重说——录完就可以放下去做别的`;
      this.upToDateColor = '#B8873F';
    } else {
      this.upToDateText = `✓ 已是最新：${when} 那段已经传上去、也转写完了`;
      this.upToDateColor = '#4A8062';
    }
  }

  /** 「↻ 跟电脑对一次」：手动兜底，平时进页面会自动拉 */
  private async doSyncPc(): Promise<void> {
    if (this.syncingPc) {
      return;
    }
    this.syncingPc = true;
    try {
      await this.loadRecordings();
      await this.loadHomeData();
      await this.loadStats();
      this.toast('已经跟电脑对过一遍了');
    } catch (err) {
      this.toast('没对上，稍后再试');
    } finally {
      this.syncingPc = false;
    }
  }

  private async loadStats(): Promise<void> {
    // 录音是本地功能，未登录也要让老人放心用 —— 明确告诉他录音会存手机（对齐 Android record_offline_hint）
    if (!AppConfig.isLoggedIn()) {
      this.bottomStats = '本地录音模式 · 录音先存手机，登录账号后自动上传';
      return;
    }
    try {
      const s: Stats = await Api.stats();
      this.bottomStats = `已记录 ${s.recordings ?? 0} 段 · ${s.events ?? 0} 件事`;
    } catch (err) {
      this.bottomStats = '';
    }
  }

  private dayStart(offsetDays: number): number {
    const d = new Date();
    d.setHours(0, 0, 0, 0);
    return d.getTime() - offsetDays * 86400000;
  }

  /** 这 N 天内的录音（按 recorded_at 落本地时间） */
  private recsInRange(): RecordingBrief[] {
    const from = this.dayStart(this.statRange);
    const out: RecordingBrief[] = [];
    for (const r of this.recList) {
      if (!r.recorded_at) {
        continue;
      }
      const t = new Date(r.recorded_at).getTime();
      if (t >= from) {
        out.push(r);
      }
    }
    return out;
  }

  private rebuildBars(): void {
    const list = this.recsInRange();
    const bars = this.statRange <= 7 ? 7 : 15;
    const bucketDays = this.statRange <= 7 ? 1 : 2;
    const minutes: number[] = [];
    for (let i = 0; i < bars; i++) {
      minutes.push(0);
    }
    let totalSec = 0;
    for (const r of list) {
      const sec = r.duration_sec ?? 0;
      totalSec += sec;
      const t = new Date(r.recorded_at as string).getTime();
      const daysAgo = Math.floor((this.dayStart(0) + 86400000 - t) / 86400000);
      if (daysAgo < 0) {
        continue;
      }
      let idx = bars - 1 - Math.floor(daysAgo / bucketDays);
      if (idx < 0) {
        idx = 0;
      }
      if (idx > bars - 1) {
        idx = bars - 1;
      }
      minutes[idx] = minutes[idx] + sec / 60;
    }
    let maxV = 1;
    for (const m of minutes) {
      if (m > maxV) {
        maxV = m;
      }
    }
    const hs: number[] = [];
    for (const m of minutes) {
      hs.push(m <= 0 ? 4 : Math.max(6, Math.round((m / maxV) * 56)));
    }
    this.barHeights = hs;
    const mm = Math.round(totalSec / 60);
    this.statSummary = list.length === 0
      ? `这 ${this.statRange} 天还没说过，今天来一段？`
      : `这 ${this.statRange} 天：说了 ${list.length} 段 · 一共 ${mm} 分钟`;
  }

  private selectRange(days: number): void {
    this.statRange = days;
    this.rebuildBars();
  }

  /** 还没传上去的段数 */
  private pendingCount(): number {
    let n = 0;
    for (const d of this.drafts) {
      if (this.uploadedIds.indexOf(d.id) < 0) {
        n++;
      }
    }
    return n;
  }

  /** 「全部上传」按钮文案：把段数写在按钮上，老人不用去别处数还剩几段 */
  private uploadAllLabel(): string {
    const n = this.pendingCount();
    return n > 0 ? `↑  上传 ${n} 段` : '↑  全部上传';
  }

  /** 待传的一起传：一段接一段，不并发抢带宽 */
  private async uploadAll(): Promise<void> {
    for (const d of this.drafts) {
      if (this.uploadedIds.indexOf(d.id) < 0) {
        await this.doUpload(d);
      }
    }
    await this.refreshDrafts();
  }

  /** 折叠后可见的条数：展开或全局不限时时全给 */
  private shownCount(total: number): number {
    return this.foldLimit <= 0 ? total : Math.min(total, this.foldLimit);
  }

  private foldLabel(expanded: boolean, total: number): string {
    if (expanded || this.foldLimit <= 0) {
      return '▴ 收起';
    }
    const hidden = total - this.shownCount(total);
    return hidden > 0 ? `▾ 展开全部（还有 ${hidden} 条）` : '▾ 全部';
  }

  private async toggleFold(which: 'recent' | 'drafts' | 'recs'): Promise<void> {
    if (which === 'recent') {
      this.foldRecent = !this.foldRecent;
      await AppConfig.setExpanded('fold_recent_v2', this.foldRecent);
    } else if (which === 'drafts') {
      this.foldDrafts = !this.foldDrafts;
      await AppConfig.setExpanded('fold_drafts', this.foldDrafts);
    } else {
      this.foldRecs = !this.foldRecs;
      await AppConfig.setExpanded('fold_recordings', this.foldRecs);
    }
  }

  /** 转写在后台跑：传完立刻刷一次还拿不到新的「上次说到」，隔 20s / 90s 再各刷一次 */
  private refreshHomeSoon(): void {
    this.loadHomeData();
    setTimeout(() => { this.loadHomeData(); }, 20000);
    setTimeout(() => { this.loadHomeData(); }, 90000);
  }

  /** 加载首页数据：接续 / 最近讲过 / 待整理 / 流水线 */
  private async loadHomeData(): Promise<void> {
    const hour = new Date().getHours();
    const greet = hour < 6 ? '夜深了' : (hour < 12 ? '早上好' : (hour < 18 ? '下午好' : '晚上好'));
    // 未登录也必须有称呼：空白会让整行看起来像没加载出来（对齐 Android 「晚上好，你」）
    const raw = (AppConfig.getDisplayName() || AppConfig.getUsername() || '').trim();
    this.greeting = `${greet}，${raw.length > 0 ? raw : '你'}`;
    try {
      this.continuation = await Api.continuation();
    } catch (err) { /* 无接续卡 */ }
    this.loadRecent();
    try {
      const p = await Api.extractPending();
      this.extractPending = p.asr_pending ?? 0;
      this.extractTranscribed = p.transcribed ?? 0;
    } catch (err) { /* 空 */ }
    try {
      const js = await Api.jobs(5);
      const running = js.find((j: JobBrief) => j.status === 'running' || j.status === 'queued');
      if (running) {
        let label = '处理';
        if (running.job_type === 'asr') {
          label = '转写录音';
        } else if (running.job_type === 'extract') {
          label = '整理成事件';
        } else if (running.job_type === 'compose') {
          label = '写这一章';
        } else if (running.job_type === 'compose_book') {
          label = '写整本';
        } else if (running.job_type === 'outline_book') {
          label = '按结构写自传';
        }
        this.pipelineText = `电脑正在${label} ${running.progress ?? 0}%，稍等一下`;
      } else {
        this.pipelineText = '';
      }
    } catch (err) { /* 空 */ }
  }

  private async loadRecent(): Promise<void> {
    try {
      const list = await Api.timeline('recent', true, 20);
      this.recentEvents = list.filter((e: MemoirEvent) => !isArchived(e)).slice(0, 20);
    } catch (err) { /* 断网留空 */ }
  }

  /** 打字说一段 */
  private async doTypeText(): Promise<void> {
    if (!AppConfig.isLoggedIn()) {
      this.toast('还没设置上传凭证，去设置里登录后再写');
      return;
    }
    if (this.typeText.trim().length < 2) {
      this.toast('再多写几个字吧');
      return;
    }
    try {
      const r = await Api.uploadText(this.typeText.trim(), new Date().toISOString(), 0);
      this.toast(`存好了，${this.typeText.trim().length} 个字已收下`);
      this.typeText = '';
      this.showTypeDialog = false;
      this.loadRecent();
    } catch (err) {
      this.toast('没存上，稍后再试');
    }
  }

  /** 「更新记忆」按钮上的字：把电脑那边还有多少活写清楚，老人不用猜 */
  private extractButtonLabel(): string {
    if (this.extracting) {
      return '正在更新…';
    }
    if (this.extractTranscribed > 0) {
      return `↻ 更新记忆（电脑上有 ${this.extractTranscribed} 段待整理）`;
    }
    if (this.extractPending > 0) {
      return `↻ 更新记忆（电脑正在转写 ${this.extractPending} 段）`;
    }
    return '↻ 更新记忆';
  }

  /** 更新记忆：催整理 + 拉回成品 */
  private async doExtract(): Promise<void> {
    if (!AppConfig.isLoggedIn()) {
      this.toast('请先登录');
      return;
    }
    // ① 操作必有反馈：立刻变样子，不等网络
    this.extracting = true;
    this.statusText = '正在更新…';
    try {
      const r = await Api.extract();
      this.statusText = r.note || '电脑正在整理，稍等';
      this.toast('电脑开始整理了，完成后新事件会出现在下面');
      await this.loadHomeData();
      await this.loadRecordings();
      await this.loadStats();
    } catch (err) {
      this.statusText = '';
      this.toast('没能催促整理，稍后再试');
    } finally {
      this.extracting = false;
    }
  }

  aboutToDisappear(): void {
    this.stopTick();
    this.stopSpeaking();
    this.stopCaptionTimer();
    if (this.autoRefreshTimer >= 0) {
      clearInterval(this.autoRefreshTimer);
      this.autoRefreshTimer = -1;
    }
    // 🔴 页面被销毁（退出 APP / 返回桌面）时如果还在录音，必须当场收尾保存 + 出声，
    //    不能让它悄悄消失（对齐 Android reason="leaving"）。锁屏同理，所以上面还加了常亮。
    if (this.recording) {
      this.recording = false;
      this.setKeepScreenOn(false);
      this.recorder.stop().then((res: RecordResult | null) => {
        if (res !== null) {
          this.afterStopped(res, 'leaving');
        }
      });
    } else {
      this.setKeepScreenOn(false);
    }
  }

  private toast(msg: string): void {
    promptAction.showToast({ message: msg, duration: 2500 });
  }

  private async refreshDrafts(): Promise<void> {
    this.drafts = DraftStore.list();
    for (const d of this.drafts) {
      const up = await DraftStore.isUploaded(d.id, this.ctx);
      if (up && this.uploadedIds.indexOf(d.id) < 0) {
        this.uploadedIds = [...this.uploadedIds, d.id];
      }
    }
  }

  /** 申请麦克风权限 */
  private async ensureMicPermission(): Promise<boolean> {
    const atManager = abilityAccessCtrl.createAtManager();
    const perms: Array<Permissions> = ['ohos.permission.MICROPHONE'];
    try {
      const res = await atManager.requestPermissionsFromUser(this.ctx, perms);
      return res.authResults.length > 0 && res.authResults[0] === 0;
    } catch (err) {
      const e = err as BusinessError;
      hilog.error(0x9527, 'MemoirRec', 'permission fail code=%{public}d msg=%{public}s', e.code ?? -1, e.message ?? '');
      this.toast(`麦克风权限申请失败：${e.code}`);
      return false;
    }
  }

  private startTick(): void {
    this.startMs = Date.now();
    this.pausedAt = 0;
    this.pausedTotal = 0;
    this.tickTimer = setInterval(() => {
      const now = Date.now();
      const ref = (this.paused && this.pausedAt > 0) ? this.pausedAt : now;
      const sec = Math.max(0, Math.floor((ref - this.startMs - this.pausedTotal) / 1000));
      const m = Math.floor(sec / 60).toString().padStart(2, '0');
      const s = (sec % 60).toString().padStart(2, '0');
      this.elapsed = `${m}:${s}`;
    }, 300);
  }

  private stopTick(): void {
    if (this.tickTimer >= 0) {
      clearInterval(this.tickTimer);
      this.tickTimer = -1;
    }
  }

  /**
   * 录音期间不许锁屏（2026-12-07 owner：「录音过程出现锁屏退出，还没有提示」）。
   * 🔴 锁屏会直接把麦克风收走，录音就断了；老人看着屏幕黑掉会以为还在录。
   *    和安卓 `FLAG_KEEP_SCREEN_ON` 同一件事，`setWindowKeepScreenOn` 是鸿蒙的对应接口。
   */
  private async setKeepScreenOn(on: boolean): Promise<void> {
    try {
      const win = await window.getLastWindow(this.ctx);
      await win.setWindowKeepScreenOn(on);
      hilog.info(0x9527, 'MemoirRec', 'keepScreenOn=%{public}s', on ? 'on' : 'off');
    } catch (err) {
      const e = err as BusinessError;
      hilog.error(0x9527, 'MemoirRec', 'keepScreenOn fail code=%{public}d msg=%{public}s',
        e.code ?? -1, e.message ?? '');
    }
  }

  /** 手动按「说完了」 */
  private async finishRecording(reason: string): Promise<void> {
    // 🔴 先复位 UI 状态，再停录音：避免按钮卡在「停止」
    this.recording = false;
    this.stopCaptionTimer();
    this.stopTick();
    this.setKeepScreenOn(false);
    const result: RecordResult | null = await this.recorder.stop();
    this.level = 0;
    this.silenceLeft = 0;
    if (!result) {
      return;
    }
    await this.afterStopped(result, reason);
  }

  /**
   * 录音停止后的统一收尾：提示音 → 落草稿 → 边录边传收尾 → 兜底上传。
   * 🔴 顺序不能反：提示音必须**最先**响（老人听见「叮—咚」才知道不用再讲了），
   *    落草稿要赶在任何网络动作之前，网络失败也不许影响「已保存」这件事。
   */
  private async afterStopped(result: RecordResult, reason: string): Promise<void> {
    const sec = Math.round(result.durationMs / 1000);
    // ① 提示音：停止音和上传成功音听感相反，别混
    Tone.recordStopped();

    if (result.durationMs < 400) {
      // <400ms 判误触，不落草稿（对齐 Android）
      this.toast('太短了，没保存');
      this.tipText = '';
      await this.spool.finish();
      return;
    }

    // ② 落草稿（id 用录音开始时定下的那个，和边录边传的 upload_id 是同一个）
    const draft = await DraftStore.save(result.path, this.recordedAtIso, result.durationMs,
      this.currentRecId);
    this.toast(`录了 ${sec} 秒，已经存好`);
    await this.refreshDrafts();
    this.tipText = '';

    // ③ 不是用户自己按停的（静音收尾 / 麦克风被掐），必须让用户看见
    //    leaving 不弹框：页面正在销毁，弹框会 WindowLeaked（安卓同坑）
    if (this.recordingKind !== 'interview' && (reason === 'silence' || reason === 'error')) {
      const why = reason === 'silence'
        ? `安静了 90 秒，自动结束了。这 ${sec} 秒已经存好。`
        : `麦克风断了（可能被系统或别的应用占用了）。这 ${sec} 秒已经存好。`;
      this.statusText = why;
      this.showStoppedDialog(why);
    }

    // ④ 边录边传收尾：等队列排空，最后一段带 final → 服务端当场拼段入库
    let segRid = '';
    if (this.spool.isActive() || this.spool.sentCount() > 0) {
      this.statusText = this.segSent > 0
        ? `正在把最后一段送上去（已传 ${this.segSent} 段）`
        : '正在上传…';
      segRid = await this.spool.finish();
    }
    if (segRid.length > 0) {
      // 已经落库了：标记已传，**不再整段重传**（否则白传一遍几十 MB）
      await DraftStore.markUploaded(draft.id, this.ctx);
      this.uploadedIds = [...this.uploadedIds, draft.id];
      this.tipText = '';
      this.statusText = `已经送上去 ${this.spool.sentCount()} 段，电脑正在转写`;
      this.refreshHomeSoon();
    } else {
      // 一段都没送成功（没网 / 没登录）→ 走整段分片兜底，WAV 还在手机上
      this.tipText = `录了 ${sec} 秒，正在上传`;
      this.doUpload(draft);
    }
    if (this.recordingKind === 'interview') {
      this.flushFinalCaption();
      this.showConfirmFlow();
    } else {
      this.showReply = false;
      this.interviewStatus = '';
    }
  }

  /** 「录音停了」的大字框：toast 一闪而过，老人常常没看见（对齐安卓 showRecordingStopped） */
  private showStoppedDialog(message: string): void {
    AlertDialog.show({
      title: '录音已经停了',
      message: message,
      autoCancel: false,
      confirm: {
        value: '知道了',
        fontColor: WARM_PRIMARY,
        action: () => {
        },
      },
    });
  }

  // ── 采访引导：主按钮 / 手动小按钮 ──────────────────────────────
  private async onMainButton(): Promise<void> {
    if (!this.recording) {
      if (!(await this.ensureMicPermission())) {
        this.toast('需要麦克风权限才能录音');
        return;
      }
      this.pendingKind = 'interview';
      await this.playCurrentGuidance();
    } else {
      await this.finishRecording('manual');
    }
  }

  private async onManualButton(): Promise<void> {
    if (!this.recording) {
      this.stopSpeaking();
      this.guidanceWaiting = false;
      this.guidancePurpose = '';
      this.showInterrupt = false;
      this.showStartMuted = false;
      this.showConfirm = false;
      if (!(await this.ensureMicPermission())) {
        this.toast('需要麦克风权限才能录音');
        return;
      }
      this.pendingKind = 'manual';
      await this.startRecording();
    } else {
      this.togglePause();
    }
  }

  private async startRecording(): Promise<void> {
    this.recordingKind = this.pendingKind;
    const filePath = `${this.ctx.filesDir}/recording_${Date.now()}.wav`;
    this.currentRecId = `rec_${Date.now()}`;
    this.recordedAtIso = new Date().toISOString();
    this.segSent = 0;
    this.paused = false;
    this.pausedAt = 0;
    this.pausedTotal = 0;
    this.liveReply = '';
    this.captionCursor = 0;
    this.captionInFlight = false;
    this.showConfirm = false;
    this.showInterrupt = false;
    this.showStartMuted = false;
    if (AppConfig.isLoggedIn()) {
      this.spool.begin(this.currentRecId, this.recordedAtIso);
    }
    const events: RecorderEvents = {
      onLevel: (rms: number) => {
        this.pushWave(rms);
      },
      onSilenceWarn: (secondsLeft: number) => {
        this.silenceLeft = secondsLeft;
      },
      onError: (msg: string) => {
        this.statusText = msg;
      },
      onSegment: (seg: SegmentPiece) => {
        if (!this.spool.isActive()) {
          return;
        }
        this.spool.submit(seg, (n: number) => {
          this.segSent = n;
          this.tipText = `边录边传：已经送上去 ${n} 段`;
        });
      },
      onAutoStop: (r: RecordResult, why: string) => {
        this.recording = false;
        this.stopCaptionTimer();
        this.stopTick();
        this.setKeepScreenOn(false);
        this.level = 0;
        this.silenceLeft = 0;
        this.afterStopped(r, why);
      },
    };
    try {
      await this.recorder.start(filePath, events);
      this.recording = true;
      this.silenceLeft = 0;
      this.elapsed = '00:00';
      this.waveform = [];
      this.waveLastMs = Date.now();
      this.wavePeak = 0;
      this.interviewStatus = this.recordingKind === 'interview'
        ? '正在听您说…' : '正在录音，说完点「结束录音」';
      if (this.recordingKind === 'interview') {
        this.showReply = true;
        this.replyText = '正在听您说…';
        this.startCaptionTimer();
      }
      this.tipText = this.recordingKind === 'interview'
        ? '正在听您说…' : '正在录音，说完点「结束录音」';
      this.startTick();
      this.setKeepScreenOn(true);
    } catch (err) {
      const e = err as BusinessError;
      hilog.error(0x9527, 'MemoirRec', 'start fail code=%{public}d msg=%{public}s', e.code ?? -1, e.message ?? '');
      this.toast(`启动录音失败：${e.code ?? ''} ${e.message ?? ''}`);
    }
  }

  private togglePause(): void {
    if (!this.recording) {
      return;
    }
    this.paused = !this.paused;
    this.recorder.setPaused(this.paused);
    if (this.paused) {
      this.pausedAt = Date.now();
      this.interviewStatus = '已暂停 · 点「继续」接着说';
      this.tipText = '已暂停';
    } else {
      if (this.pausedAt > 0) {
        this.pausedTotal += Date.now() - this.pausedAt;
      }
      this.pausedAt = 0;
      this.interviewStatus = '正在听您说…';
      this.tipText = this.recordingKind === 'interview' ? '正在听您说…' : '正在录音';
    }
  }

  // ── 采访引导：会话 / 播报 / 确认 ───────────────────────────────
  private async loadMutedPref(): Promise<void> {
    try {
      this.mutedPref = await preferences.getPreferences(this.ctx, 'memoir_ui_prefs');
      const v = await this.mutedPref.get('interview_muted', false);
      this.muted = v === true;
    } catch (err) {
      this.muted = false;
    }
  }

  private saveMutedPref(): void {
    const p = this.mutedPref;
    if (p !== null) {
      p.put('interview_muted', this.muted);
      p.flush();
    }
  }

  private applyInterview(s: InterviewSession): void {
    this.interview = s;
    this.interviewStatus = '';
    if (!this.speaking && !this.guidanceWaiting && !this.showConfirm) {
      const q = (s.current !== null && s.current !== undefined) ? s.current.question : '';
      this.reporterText = `${s.opening}\n${q}`.trim();
      this.scrollSubtitlesTo(true);
      const hist = s.history ? s.history : [];
      for (let i = hist.length - 1; i >= 0; i--) {
        if (hist[i].role === 'user' && hist[i].text.trim().length > 0) {
          this.replyText = hist[i].text;
          this.showReply = true;
          break;
        }
      }
    }
  }

  private async loadInterviewSession(): Promise<void> {
    if (!AppConfig.isLoggedIn()) {
      return;
    }
    const cached = Api.interviewSessionCached();
    if (cached !== null) {
      this.applyInterview(cached);
    }
    try {
      const s = await Api.interviewSession();
      if (!this.speaking && !this.recording) {
        this.applyInterview(s);
      }
    } catch (err) {
      /* 保留缓存/空态 */
    }
  }

  private currentSpeakText(): string {
    const s = this.interview;
    if (s === null) {
      return '';
    }
    if (s.speak_text && s.speak_text.trim().length > 0) {
      return s.speak_text;
    }
    const q = (s.current !== null && s.current !== undefined) ? s.current.question : '';
    return `${s.opening}\n${q}`.trim();
  }

  private altText(): string {
    const s = this.interview;
    if (s === null || s.alternatives === undefined || s.alternatives === null) {
      return '';
    }
    const names: string[] = [];
    for (const t of s.alternatives) {
      if (t.title && t.title.length > 0) {
        names.push(t.title);
      }
    }
    return names.join(' · ');
  }

  private async playCurrentGuidance(): Promise<void> {
    if (this.recording) {
      return;
    }
    if (!AppConfig.isLoggedIn()) {
      this.toast('请先登录，记者才能准备话题');
      return;
    }
    if (this.interview === null) {
      this.interviewStatus = '记者正在准备…';
      try {
        const s = await Api.interviewSession();
        this.applyInterview(s);
      } catch (err) {
        this.interviewStatus = '';
        this.toast('连不上电脑，先用「直接录」也可以');
        return;
      }
    }
    this.speakFor('start', this.currentSpeakText());
  }

  private replayGuidance(): void {
    if (this.recording) {
      return;
    }
    if (this.guidanceWaiting) {
      return;
    }
    const p = this.guidancePurpose.length > 0 ? this.guidancePurpose : 'start';
    const text = this.reporterText;
    if (text.length === 0) {
      return;
    }
    if (p === 'confirm') {
      this.showConfirm = false;
      this.speakFor('confirm', text);
    } else {
      this.speakFor('start', text);
    }
  }

  private stopSpeaking(): void {
    this.speechSeq++;
    this.stopHighlight();
    this.interviewPlayer.stop();
    this.speaking = false;
    this.segTexts = [];
    this.activeSegIndex = -1;
    this.showInterrupt = false;
  }

  private speakFor(purpose: string, text: string): void {
    this.guidancePurpose = purpose;
    this.guidanceWaiting = false;
    this.stopSpeaking();
    this.reporterText = text;
    this.scrollSubtitlesTo(true);
    this.speaking = false;
    this.interviewStatus = this.muted ? '已静音 · 看文字' : '记者正在说…';
    if (purpose === 'confirm') {
      this.showInterrupt = false;
      this.showStartMuted = false;
    } else {
      this.showInterrupt = true;
      this.showStartMuted = false;
    }
    if (this.muted || !AppConfig.isLoggedIn()) {
      this.waitAfterGuidance(purpose);
      return;
    }
    const seq = ++this.speechSeq;
    Api.interviewTts(text).then((tts: InterviewTts) => {
      if (seq !== this.speechSeq) {
        return;
      }
      if (!tts.ok || !tts.audio || tts.audio.length === 0) {
        this.waitAfterGuidance(purpose);
        return;
      }
      this.playTts(tts, purpose, seq);
    }).catch(() => {
      if (seq !== this.speechSeq) {
        return;
      }
      this.waitAfterGuidance(purpose);
    });
  }

  private playTts(tts: InterviewTts, purpose: string, seq: number): void {
    const segs: TtsSegment[] = tts.segments ? tts.segments : [];
    this.reporterSegments = segs;
    const texts: string[] = [];
    for (const seg of segs) {
      texts.push(seg.text);
    }
    this.segTexts = texts;
    this.activeSegIndex = texts.length > 0 ? 0 : -1;
    this.speaking = true;
    this.interviewStatus = '记者正在说，可随时打断';
    this.startHighlight();
    this.interviewPlayer.playBase64(tts.audio ? tts.audio : '', (finished: boolean) => {
      if (seq !== this.speechSeq) {
        return;
      }
      this.stopHighlight();
      this.speaking = false;
      this.segTexts = [];
      this.activeSegIndex = -1;
      if (finished) {
        this.finishGuidance(purpose);
      }
    });
  }

  private startHighlight(): void {
    this.stopHighlight();
    this.highlightStart = Date.now();
    this.highlightTimer = setInterval(() => {
      const pos = Date.now() - this.highlightStart;
      const segs = this.reporterSegments;
      let active = -1;
      for (let i = 0; i < segs.length; i++) {
        if (pos >= segs[i].start_ms && pos < segs[i].end_ms) {
          active = i;
          break;
        }
      }
      if (active >= 0 && active !== this.activeSegIndex) {
        this.activeSegIndex = active;
      }
    }, 120);
  }

  private stopHighlight(): void {
    if (this.highlightTimer >= 0) {
      clearInterval(this.highlightTimer);
      this.highlightTimer = -1;
    }
  }

  private waitAfterGuidance(purpose: string): void {
    if (purpose === 'confirm') {
      this.showInterrupt = false;
      this.showStartMuted = false;
      this.showConfirm = true;
      this.guidanceWaiting = false;
      this.interviewStatus = '这个话题讲完了吗？';
    } else {
      this.guidanceWaiting = true;
      this.showInterrupt = true;
      this.showStartMuted = true;
      this.interviewStatus = this.muted
        ? '已静音 · 看完文字点「看完了，开始说」'
        : '语音暂时不可用 · 看完文字点「看完了，开始说」';
    }
  }

  private finishGuidance(purpose: string): void {
    if (purpose === 'confirm') {
      this.showInterrupt = false;
      this.showConfirm = true;
      this.showStartMuted = false;
      this.interviewStatus = '这个话题讲完了吗？';
    } else {
      this.beepThenRecord();
    }
  }

  private beepThenRecord(): void {
    this.guidanceWaiting = false;
    this.showInterrupt = false;
    this.showConfirm = false;
    this.showStartMuted = false;
    this.interviewStatus = '滴声后请开始说…';
    Tone.beep(() => {
      this.pendingKind = 'interview';
      if (!this.recording) {
        this.startRecording();
      }
    });
  }

  private interruptGuidance(): void {
    if (this.guidancePurpose === 'confirm') {
      return;
    }
    this.stopSpeaking();
    this.guidanceWaiting = false;
    this.guidancePurpose = '';
    this.beepThenRecord();
  }

  private continueAfterGuidance(): void {
    if (!this.guidanceWaiting) {
      return;
    }
    this.guidanceWaiting = false;
    this.beepThenRecord();
  }

  private toggleMute(): void {
    this.muted = !this.muted;
    this.saveMutedPref();
    if (this.speaking || this.guidanceWaiting) {
      const p = this.guidancePurpose;
      this.stopSpeaking();
      if (p === 'confirm') {
        this.showConfirm = true;
        this.showInterrupt = false;
        this.guidanceWaiting = false;
        this.interviewStatus = '这个话题讲完了吗？';
      } else if (p.length > 0) {
        this.waitAfterGuidance(p);
      }
    }
  }

  private showConfirmFlow(): void {
    const s = this.interview;
    const confirm = (s !== null && s.confirm_text && s.confirm_text.length > 0)
      ? s.confirm_text : '这个话题您讲完了吗？讲完了我就问下一个；还想补充就接着来。';
    this.showReply = this.liveReply.length > 0;
    if (this.liveReply.length > 0) {
      this.replyText = this.liveReply;
    }
    this.speakFor('confirm', confirm);
  }

  private async onTopicDone(): Promise<void> {
    this.stopSpeaking();
    this.showConfirm = false;
    this.showInterrupt = false;
    this.guidanceWaiting = false;
    this.interviewStatus = '正在准备下一个话题…';
    const s = this.interview;
    const topicId = (s !== null && s.current !== null && s.current !== undefined) ? s.current.id : '';
    try {
      const ns = await Api.interviewDone(topicId);
      this.guidancePurpose = '';
      this.applyInterview(ns);
      const next = (ns.next_speak && ns.next_speak.length > 0) ? ns.next_speak : this.currentSpeakText();
      this.speakFor('next', next);
    } catch (err) {
      this.toast('暂时连不上电脑，稍后再试');
      if (s !== null) {
        this.applyInterview(s);
      }
    }
  }

  private async onTopicKeep(): Promise<void> {
    this.stopSpeaking();
    this.showConfirm = false;
    this.showInterrupt = false;
    this.guidanceWaiting = false;
    this.interviewStatus = '好，接着刚才的话题说…';
    try {
      const ns = await Api.interviewKeep();
      this.guidancePurpose = '';
      this.applyInterview(ns);
      const next = (ns.next_speak && ns.next_speak.length > 0) ? ns.next_speak : this.currentSpeakText();
      this.speakFor('next', next);
    } catch (err) {
      const s = this.interview;
      const q = (s !== null && s.current !== null && s.current !== undefined) ? s.current.question : '';
      this.speakFor('next', `好，那咱们还接着刚才这个话题说。${q}`);
    }
  }

  private onFinishToday(): void {
    this.stopSpeaking();
    this.guidanceWaiting = false;
    this.guidancePurpose = '';
    this.showConfirm = false;
    this.showInterrupt = false;
    this.showStartMuted = false;
    this.interviewStatus = '今天先到这儿，下次打开还从「上次讲到哪」接着说。';
    const s = this.interview;
    if (s !== null) {
      const q = (s.current !== null && s.current !== undefined) ? s.current.question : '';
      this.reporterText = `${s.opening}\n${q}`.trim();
      this.scrollSubtitlesTo(true);
    }
  }

  // ── 实时字幕（分段刷新）────────────────────────────────────────
  private startCaptionTimer(): void {
    this.stopCaptionTimer();
    this.captionTimer = setInterval(() => {
      this.captionTick();
    }, 4500);
  }

  private stopCaptionTimer(): void {
    if (this.captionTimer >= 0) {
      clearInterval(this.captionTimer);
      this.captionTimer = -1;
    }
  }

  private appendLiveReply(text: string): void {
    const t = text.trim();
    if (t.length === 0) {
      return;
    }
    this.liveReply = this.liveReply.length === 0 ? t : this.liveReply + t;
    this.replyText = this.liveReply;
    this.showReply = true;
    this.scrollSubtitlesTo(false);
  }

  private async captionTick(): Promise<void> {
    if (!this.recording || this.recordingKind !== 'interview' || this.paused || this.captionInFlight) {
      return;
    }
    if (!AppConfig.isLoggedIn()) {
      return;
    }
    const data = this.recorder.currentDataBytes();
    if (data - this.captionCursor < 16000) {
      return;
    }
    const from = this.captionCursor;
    const to = data;
    this.captionCursor = to;
    const chunk = this.recorder.snapshotWavChunk(from, to);
    if (chunk === null) {
      return;
    }
    this.captionInFlight = true;
    try {
      const b64 = new util.Base64Helper().encodeToStringSync(chunk, util.Type.BASIC);
      const r = await Api.interviewAsr(b64);
      if (r.text && r.text.trim().length > 0) {
        this.appendLiveReply(r.text.trim());
      }
    } catch (err) {
      /* 字幕失败不影响录音 */
    } finally {
      this.captionInFlight = false;
    }
  }

  private async flushFinalCaption(): Promise<void> {
    let finalText = this.liveReply;
    const total = this.recorder.currentDataBytes();
    const from = this.captionCursor;
    if (!this.captionInFlight && total - from >= 8000) {
      const chunk = this.recorder.snapshotWavChunk(from, total);
      this.captionCursor = total;
      if (chunk !== null && AppConfig.isLoggedIn()) {
        try {
          const b64 = new util.Base64Helper().encodeToStringSync(chunk, util.Type.BASIC);
          const r = await Api.interviewAsr(b64);
          if (r.text && r.text.trim().length > 0) {
            this.appendLiveReply(r.text.trim());
            finalText = this.liveReply;
          }
        } catch (err) { /* ignore */ }
      }
    }
    if (finalText.length > 0 && AppConfig.isLoggedIn()) {
      try {
        await Api.interviewDialogue('user', finalText);
      } catch (err) { /* ignore */ }
    }
  }

  /** 上传一段草稿（分片、断点续传） */
  private async doUpload(draft: Draft): Promise<void> {
    if (!AppConfig.isLoggedIn()) {
      this.tipText = '草稿已存手机，登录后可以再传';
      return;
    }
    if (this.uploadingId.length > 0) {
      this.tipText = '有录音正在上传，这段已存草稿';
      return;
    }
    this.uploadingId = draft.id;
    this.statusText = '上传中…';
    try {
      const res: UploadResult = await uploadDraft(draft.id, draft.wavPath, draft.recordedAt, draft.durationMs);
      if (res.waitPc) {
        this.statusText = res.note;
      } else if (res.ok) {
        await DraftStore.markUploaded(draft.id, this.ctx);
        this.uploadedIds = [...this.uploadedIds, draft.id];
        this.statusText = res.note || '已上传，后台转写中';
        this.refreshHomeSoon();
      } else {
        this.statusText = res.note;
      }
    } catch (err) {
      this.statusText = '上传失败，草稿已保留，可点「重传」';
    } finally {
      this.uploadingId = '';
      if (this.tipText.indexOf('正在上传') >= 0) {
        this.tipText = '';
      }
    }
  }

  private fmtTime(iso: string): string {
    const d = new Date(iso);
    const mm = (d.getMonth() + 1).toString().padStart(2, '0');
    const dd = d.getDate().toString().padStart(2, '0');
    const hh = d.getHours().toString().padStart(2, '0');
    const mi = d.getMinutes().toString().padStart(2, '0');
    return `${mm}-${dd} ${hh}:${mi}`;
  }

  /** 录音行的时间：「今天 14:20」/「昨天 09:12」/「11.23 20:10」（对齐 Android formatDraftTime） */
  private fmtRecWhen(iso: string | undefined): string {
    if (!iso || iso.length < 10) {
      return '时间未知';
    }
    const d = new Date(iso);
    if (isNaN(d.getTime())) {
      return '时间未知';
    }
    const hh = d.getHours().toString().padStart(2, '0');
    const mi = d.getMinutes().toString().padStart(2, '0');
    const now = new Date();
    const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const that = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
    const dayDiff = Math.round((today - that) / 86400000);
    if (dayDiff === 0) {
      return `今天 ${hh}:${mi}`;
    }
    if (dayDiff === 1) {
      return `昨天 ${hh}:${mi}`;
    }
    const mm = (d.getMonth() + 1).toString().padStart(2, '0');
    const dd = d.getDate().toString().padStart(2, '0');
    return `${mm}.${dd} ${hh}:${mi}`;
  }

  /** 录音第二行：状态 · 多少字 · 从哪来。老人最关心「我那段传上去了没有」 */
  private recMeta(r: RecordingBrief): string {
    const parts: string[] = [];
    parts.push(recStatusLabel(r));
    const c = r.chars ?? 0;
    if (c > 0) {
      parts.push(`${c} 字`);
    }
    parts.push(recSourceLabel(r));
    return parts.join(' · ');
  }
  /**
   * 波形推进：**每 750ms 才推一格**（80 格 = 一屏 = 60 秒）。
   * 🔴 以前是每来一帧电平就推一格（约 20ms 一格）→ 40 格 0.8 秒走完，
   *    看着像"飞快扫过"，而且每次都 `waveform = next` 触发整页重排（2026-12-07 owner 反馈）。
   *    现在一格取这 750ms 里的**峰值**，静音时也不会把波形压成一条线。
   */
  private pushWave(rms: number): void {
    const v = Math.min(1, rms / 2000);
    if (v > this.wavePeak) {
      this.wavePeak = v;
    }
    const now = Date.now();
    if (this.waveLastMs === 0) {
      this.waveLastMs = now;
    }
    if (now - this.waveLastMs < WAVE_STEP_MS) {
      return;
    }
    this.waveLastMs = now;
    const next = this.waveform.slice();
    next.push(this.wavePeak);
    this.wavePeak = 0;
    while (next.length > WAVE_BARS) {
      next.shift();
    }
    this.waveform = next;
  }

  private scrollSubtitlesTo(top: boolean): void {
    setTimeout(() => {
      this.subtitleScroller.scrollEdge(top ? Edge.Top : Edge.Bottom);
    }, 60);
  }

  private topicTitle(): string {
    const s = this.interview;
    if (s === null || s.current === undefined || s.current === null) {
      return '采访';
    }
    return s.current.title.length > 0 ? s.current.title : '采访';
  }

  build() {
    Column() {
      // ① 顶部问候行：小字问候 + 头像圈（点头像进设置，对齐 Android 48dp 行高）
      Row() {
        Text(this.greeting)
          .fontSize(15)
          .fontColor(TEXT_SECONDARY)
          .layoutWeight(1)
          .maxLines(1)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
        Stack() {
          Text('述')
            .fontSize(16)
            .fontWeight(FontWeight.Bold)
            .fontColor(WARM_PRIMARY_DARK)
        }
        .width(48)
        .height(48)
        .borderRadius(24)
        .backgroundColor(BG_TINT)
        .border({ width: 1.5, color: WARM_ACCENT })
        .onClick(() => {
          router.pushUrl({ url: 'pages/SettingsEntry' });
        })
        // 设置齿轮：和头像同一个 Row、同一个 alignItems 中线，圆心必然重合
        GearButton().margin({ left: 12 })
      }
      .width('100%')
      .height(48)
      .padding({ left: 20, right: 14 })
      .alignItems(VerticalAlign.Center)

      // ② 主标题 / 副标题
      Text('采访')
        .fontSize(26)
        .fontWeight(FontWeight.Bold)
        .fontColor(TEXT_PRIMARY)
        .width('100%')
        .padding({ left: 20, right: 20 })
        .margin({ top: 12 })
      Text('忆述 · 传记记者陪着您，把往事慢慢讲出来')
        .fontSize(14)
        .fontColor(TEXT_SECONDARY)
        .width('100%')
        .padding({ left: 20, right: 20 })
        .margin({ top: 4 })

      Scroll() {
        Column() {
          // 🔴 未登录提示：数据都在服务器、按账号隔离，没登录就一条也看不到。
          //    实测鸿蒙端 preferences 为空 → 整页空态，用户会以为"东西丢了"（2026-12-05）。
          if (!AppConfig.isLoggedIn()) {
            Row() {
              Row() {
                Text('未登录 · 登录后才有记忆和回忆录')
                  .fontSize(12).fontColor(WARM_PRIMARY_DARK).layoutWeight(1)
                  .maxLines(1).textOverflow({ overflow: TextOverflow.Ellipsis })
                Text('去登录 ›')
                  .fontSize(12).fontWeight(FontWeight.Bold).fontColor(WARM_PRIMARY)
                  .margin({ left: 6 })
              }
              .width('100%')
              .padding({ left: 14, top: 11, right: 14, bottom: 11 })
              .backgroundColor(BG_TINT).borderRadius(12)
              .border({ width: 1, color: DIVIDER })
              .alignItems(VerticalAlign.Center)
              .onClick(() => { router.pushUrl({ url: 'pages/SettingsEntry' }); })
            }
            .width('100%').padding({ left: 20, right: 20, bottom: 12 })
          }

          // ④ 录音卡：状态圈 + 大按钮同一行，按钮位置固定不跳
          Column() {
            Row() {
              // 🔴 状态圈用两个 Circle 画，不用「◉」字符。
              //    字符有字形基线，视觉重心天然偏上偏右，两个圆看着就是不同心
              //    （2026-12-06 owner：「左边两个同心圆似乎都不够同心」）。
              //    尺寸取 56 = 按钮高，两者圆心落在同一水平线上，装不下 64 的落差。
              Stack() {
                Circle()
                  .width(56)
                  .height(56)
                  .fill(BG_TINT)
                  .stroke(WARM_ACCENT)
                  .strokeWidth(2)
                if (this.recording) {
                  Text(this.elapsed)
                    .fontSize(13)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(WARM_ACCENT)
                } else {
                  Circle()
                    .width(20)
                    .height(20)
                    .fill(WARM_PRIMARY)
                }
              }
              .width(56)
              .height(56)
              .alignContent(Alignment.Center)

              Button(this.recording ? '结束录音' : '采访引导')
                .layoutWeight(1)
                .height(56)
                .margin({ left: 14 })
                .fontSize(17)
                .fontWeight(FontWeight.Bold)
                .fontColor(TEXT_ON_PRIMARY)
                .backgroundColor(this.recording ? RECORD_BUSY : WARM_PRIMARY)
                .borderRadius(28)
                .onClick(() => {
                  this.onMainButton();
                })

              Button(this.recording ? (this.paused ? '继续' : '暂停') : '直接录')
                .height(48)
                .margin({ left: 8 })
                .padding({ left: 12, right: 12 })
                .fontSize(13)
                .fontColor(WARM_PRIMARY)
                .backgroundColor(Color.Transparent)
                .borderRadius(24)
                .border({ width: 1, color: DIVIDER })
                .onClick(() => {
                  this.onManualButton();
                })
            }
            .width('100%')
            .alignItems(VerticalAlign.Center)

            if (this.recording) {
              // 说话/静音提示：录音中才有，长在按钮下面，不顶按钮
              if (this.silenceLeft > 0) {
                Text(`好像安静很久了，${this.silenceLeft} 秒后自动结束`)
                  .fontSize(14)
                  .fontColor(WARM_ACCENT)
                  .width('100%')
                  .textAlign(TextAlign.Center)
                  .margin({ top: 8 })
              } else {
                Text('正在听您说…')
                  .fontSize(14)
                  .fontColor(TEXT_SECONDARY)
                  .width('100%')
                  .textAlign(TextAlign.Center)
                  .margin({ top: 8 })
              }

              // 波形：80 格电平历史（一屏正好 60 秒），向左推出屏幕
              Row() {
                ForEach(this.waveform, (v: number, i: number) => {
                  Column()
                    .width(this.waveBarW)
                    .height(Math.max(3, Math.round(v * 40)))
                    .backgroundColor(WARM_ACCENT)
                    .borderRadius(2)
                    .margin({ right: 1 })
                }, (v: number, i: number) => `${i}_${v}`)
              }
              .width('100%')
              .height(44)
              .alignItems(VerticalAlign.Center)
              .justifyContent(FlexAlign.Start)
              .clip(true)
              // 一格多宽按实际可用宽度算：80 格铺满一屏，换机型也是「60 秒一屏」
              .onAreaChange((_o: Area, n: Area) => {
                const w: number = n.width as number;
                if (w > 0) {
                  const barW = Math.max(1, w / WAVE_BARS - 1);
                  if (Math.abs(barW - this.waveBarW) > 0.2) {
                    this.waveBarW = barW;
                  }
                }
              })
              .margin({ top: 4 })
            }

            if (this.statusText.length > 0) {
              Text(this.statusText)
                .fontSize(14)
                .fontColor(TEXT_SECONDARY)
                .width('100%')
                .textAlign(TextAlign.Center)
                .margin({ top: 6 })
            } else if (!this.recording) {
              Text('按一下，慢慢说')
                .fontSize(14)
                .fontColor(TEXT_SECONDARY)
                .width('100%')
                .textAlign(TextAlign.Center)
                .margin({ top: 6 })
            }

            if (this.tipText.length > 0) {
              Text(this.tipText)
                .fontSize(13)
                .fontColor(TEXT_HINT)
                .width('100%')
                .textAlign(TextAlign.Center)
                .margin({ top: 6 })
            }
          }
          .width('100%')
          .padding(14)
          .backgroundColor(BG_CARD)
          .borderRadius(R_CARD_LG)
          .border({ width: 1, color: CARD_STROKE })
          .shadow({ radius: 8, color: CARD_SHADOW, offsetX: 0, offsetY: 2 })
          .margin({ top: 14 })


          // ★ 采访引导卡：页面重心 = 采访对话交互（2026-12-17）
          Column() {
            Row() {
              Text('采访引导')
                .fontSize(15)
                .fontWeight(FontWeight.Bold)
                .fontColor(WARM_PRIMARY)
              Blank()
              Text(this.muted ? '🔇 已静音' : '🔊 有声')
                .fontSize(13)
                .fontColor(WARM_PRIMARY)
                .height(48)
                .padding({ left: 10, right: 6 })
                .onClick(() => { this.toggleMute(); })
            }
            .width('100%')
            .alignItems(VerticalAlign.Center)

            Text(this.topicTitle())
              .fontSize(16)
              .fontWeight(FontWeight.Bold)
              .fontColor(TEXT_PRIMARY)
              .width('100%')
              .margin({ top: 4 })

            // 双方字幕滚动框（记者播报 + 我的回复）
            Scroll(this.subtitleScroller) {
              Column() {
                // 记者播报框：同步显示文字（播放时当前句高亮置顶）
                Column() {
                  Row() {
                    Text('忆述记者')
                      .fontSize(13)
                      .fontWeight(FontWeight.Bold)
                      .fontColor(WARM_ACCENT)
                    Blank()
                    Text('🔁 再听一遍')
                      .fontSize(13)
                      .fontColor(WARM_PRIMARY)
                      .height(48)
                      .padding({ left: 8, right: 4 })
                      .onClick(() => { this.replayGuidance(); })
                  }
                  .width('100%')
                  .alignItems(VerticalAlign.Center)

                  if (this.speaking && this.activeSegIndex >= 0 && this.activeSegIndex < this.segTexts.length) {
                    Text(this.segTexts[this.activeSegIndex])
                      .fontSize(17)
                      .fontWeight(FontWeight.Bold)
                      .fontColor(WARM_PRIMARY)
                      .lineHeight(25)
                      .width('100%')
                      .margin({ top: 4 })
                  }
                  Text(this.reporterText.length > 0 ? this.reporterText :
                    '点下方「采访引导」，忆述陪您慢慢聊；也可以点旁边「直接录」。')
                    .fontSize(this.speaking ? 14 : 16)
                    .fontColor(this.speaking ? TEXT_SECONDARY : TEXT_PRIMARY)
                    .lineHeight(24)
                    .width('100%')
                    .margin({ top: 4 })
                }
                .width('100%')
                .padding(12)
                .backgroundColor(BG_TINT)
                .borderRadius(R_CARD_SM)
                .margin({ top: 10 })
                .alignItems(HorizontalAlign.Start)

                // 我的回复框：实时字幕
                if (this.showReply && this.replyText.length > 0) {
                  Column() {
                    Text('我')
                      .fontSize(13)
                      .fontWeight(FontWeight.Bold)
                      .fontColor(WARM_PRIMARY)
                      .width('100%')
                    Text(this.replyText)
                      .fontSize(15)
                      .fontColor(TEXT_PRIMARY)
                      .lineHeight(23)
                      .width('100%')
                      .margin({ top: 4 })
                  }
                  .width('100%')
                  .padding(12)
                  .backgroundColor(BG_TINT)
                  .borderRadius(R_CARD_SM)
                  .margin({ top: 8 })
                  .alignItems(HorizontalAlign.Start)
                }
              }
              .width('100%')
              .alignItems(HorizontalAlign.Start)
            }
            .width('100%')
            .height(220)
            .margin({ top: 10 })
            .scrollBar(BarState.Auto)

            if (this.interviewStatus.length > 0) {
              Text(this.interviewStatus)
                .fontSize(14)
                .fontColor(TEXT_SECONDARY)
                .width('100%')
                .textAlign(TextAlign.Center)
                .margin({ top: 8 })
            }

            if (this.altText().length > 0) {
              Text('备选话题：' + this.altText())
                .fontSize(13)
                .fontColor(TEXT_HINT)
                .width('100%')
                .margin({ top: 8 })
            }

            // 播报中：打断并直接说 / 静音看字后开始说
            if (this.showInterrupt) {
              Row() {
                if (!this.showStartMuted) {
                  Button('打断并直接说')
                    .layoutWeight(1)
                    .height(52)
                    .fontSize(15)
                    .fontColor(TEXT_ON_PRIMARY)
                    .backgroundColor(WARM_ACCENT)
                    .borderRadius(24)
                    .onClick(() => { this.interruptGuidance(); })
                } else {
                  Button('看完了，开始说')
                    .layoutWeight(1)
                    .height(52)
                    .fontSize(15)
                    .fontColor(TEXT_ON_PRIMARY)
                    .backgroundColor(WARM_PRIMARY)
                    .borderRadius(24)
                    .onClick(() => { this.continueAfterGuidance(); })
                }
              }
              .width('100%')
              .margin({ top: 10 })
            }

            // 确认是否讲完
            if (this.showConfirm) {
              Row() {
                Button('讲完了，下一个')
                  .layoutWeight(1)
                  .height(52)
                  .fontSize(15)
                  .fontColor(TEXT_ON_PRIMARY)
                  .backgroundColor(WARM_PRIMARY)
                  .borderRadius(24)
                  .onClick(() => { this.onTopicDone(); })
                Button('还没，再补几句')
                  .layoutWeight(1)
                  .height(52)
                  .margin({ left: 8 })
                  .fontSize(14)
                  .fontColor(WARM_PRIMARY)
                  .backgroundColor(Color.Transparent)
                  .borderRadius(24)
                  .border({ width: 1, color: DIVIDER })
                  .onClick(() => { this.onTopicKeep(); })
              }
              .width('100%')
              .margin({ top: 10 })

              Text('今天先到这儿')
                .fontSize(14)
                .fontColor(TEXT_SECONDARY)
                .height(48)
                .width('100%')
                .textAlign(TextAlign.Center)
                .onClick(() => { this.onFinishToday(); })
            }
          }
          .width('100%')
          .padding(14)
          .backgroundColor(BG_CARD)
          .borderRadius(R_CARD_LG)
          .border({ width: 1, color: CARD_STROKE })
          .shadow({ radius: 8, color: CARD_SHADOW, offsetX: 0, offsetY: 2 })
          .margin({ top: 14 })

          // ⑤ 快捷行：说不出口时可以打字；有待传时才出现「上传」（对齐 Android ③）
          Row() {
            Button('✎  打字说一段')
              .layoutWeight(1)
              .height(48)
              .fontSize(14)
              .fontColor(WARM_PRIMARY)
              .backgroundColor(Color.Transparent)
              .borderRadius(24)
              .border({ width: 1, color: DIVIDER })
              .onClick(() => {
                this.showTypeDialog = true;
              })
            if (this.pendingCount() > 0 && this.uploadingId.length === 0) {
              Button(this.uploadAllLabel())
                .layoutWeight(1)
                .height(48)
                .margin({ left: 8 })
                .fontSize(14)
                .fontColor(WARM_PRIMARY)
                .backgroundColor(Color.Transparent)
                .borderRadius(24)
                .border({ width: 1, color: DIVIDER })
                .onClick(() => { this.uploadAll(); })
            }
          }
          .width('100%')
          .margin({ top: 10 })

          // ④ 本机录音：录完最关心「传没传上去」，所以排在最近记录之前
          Row() {
            Text('本机录音')
              .fontSize(15)
              .fontWeight(FontWeight.Bold)
              .fontColor(TEXT_PRIMARY)
            Text(`${this.drafts.length} 段`)
              .fontSize(13)
              .fontColor(WARM_PRIMARY)
              .margin({ left: 8 })
            Blank()
            // 折叠标签常显（0 条时是「▾ 全部」），对齐 Android SectionFold 的行为
            Text(this.foldLabel(this.foldDrafts, this.drafts.length))
              .fontSize(14)
              .fontColor(WARM_PRIMARY)
              .height(48)
              .padding({ left: 8, right: 4 })
              .onClick(() => { this.toggleFold('drafts'); })
          }
          .width('100%')
          .alignItems(VerticalAlign.Center)
          // 板块之间一条极淡的分隔线：米黄纸面上纯靠间距分不出「从哪开始是新的一块」
          .border({ width: { top: 1 }, color: SECTION_RULE })
          .padding({ top: 14 })
          .margin({ top: 20, bottom: 10 })

          if (this.drafts.length === 0) {
            Text('还没有录音，点上面的按钮说一段吧')
              .fontSize(14)
              .fontColor(TEXT_HINT)
              .width('100%')
          } else {
            ForEach(this.drafts.slice(0, this.shownCount(this.drafts.length)), (d: Draft) => {
              Row() {
                Column() {
                  Text(`${this.fmtTime(d.recordedAt)} · ${Math.round(d.durationMs / 1000)} 秒`)
                    .fontSize(15)
                    .fontColor(TEXT_PRIMARY)
                  Text(this.uploadedIds.indexOf(d.id) >= 0 ? '已上传' :
                    (this.uploadingId === d.id ? '上传中…' : '待上传'))
                    .fontSize(13)
                    .fontColor(this.uploadedIds.indexOf(d.id) >= 0 ? SUCCESS : WARM_ACCENT)
                    .margin({ top: 3 })
                }
                .layoutWeight(1)
                .alignItems(HorizontalAlign.Start)

                if (this.uploadedIds.indexOf(d.id) < 0 && this.uploadingId !== d.id) {
                  Text('重传')
                    .fontSize(13)
                    .fontColor(WARM_ACCENT)
                    .height(48)
                    .padding({ left: 14, right: 14 })
                    .borderRadius(14)
                    .backgroundColor(BG_TINT)
                    .onClick(() => {
                      this.doUpload(d);
                    })
                }
              }
              .width('100%')
              .padding({ left: 14, right: 14, top: 12, bottom: 12 })
              .backgroundColor(BG_CARD)
              .borderRadius(R_CARD_SM)
              .border({ width: 1, color: CARD_STROKE })
              .margin({ bottom: 8 })
            }, (d: Draft) => d.id)
          }

          // 后台处理进度：那段录音整理成事件了没有
          if (this.pipelineText.length > 0) {
            Text(this.pipelineText)
              .fontSize(12)
              .fontColor(WARM_ACCENT)
              .width('100%')
              .margin({ top: 8 })
          }

          // 主动更新记忆：手机上的第二个命令（第一个是上传）。
          // 电脑收到录音会自动转写+整理；这里只是「现在就对一次」的显式入口。
          // 🔴 常驻，不再「有事才出现」——老人不用猜什么时候该点。
          if (AppConfig.isLoggedIn()) {
            Button(this.extractButtonLabel())
              .width('100%')
              .height(52)
              .margin({ top: 8 })
              .fontSize(15)
              .fontColor(TEXT_ON_PRIMARY)
              .backgroundColor(WARM_PRIMARY)
              .borderRadius(26)
              .enabled(!this.extracting)
              .opacity(this.extracting ? 0.6 : 1)
              .onClick(() => this.doExtract())
          }

          // ⑤ 最近讲过的事：与图谱页「事件」是同一份数据，按「最近讲的」倒序。
          // 2026-11-26 owner 要求：先把最近讲的摆出来，这是这个 APP 的重点。
          Row() {
            Text('最近讲过的事')
              .fontSize(15)
              .fontWeight(FontWeight.Bold)
              .fontColor(TEXT_PRIMARY)
            Blank()
            if (this.recentEvents.length > 0) {
              Text(this.foldRecent ? '▴ 收起' : `▾ 展开（${this.recentEvents.length} 条）`)
                .fontSize(14)
                .fontColor(WARM_PRIMARY)
                .height(48)
                .padding({ left: 8, right: 4 })
                .onClick(() => { this.toggleFold('recent'); })
            }
            Text('查看全部 ›')
              .fontSize(14)
              .fontColor(WARM_PRIMARY)
              .height(48)
              .padding({ left: 8, right: 4 })
              .onClick(() => { AppStorage.setOrCreate('tabIndex', 1); })
          }
          .width('100%')
          .alignItems(VerticalAlign.Center)
          .border({ width: { top: 1 }, color: SECTION_RULE })
          .padding({ top: 14 })
          .margin({ top: 20, bottom: 10 })

          if (this.foldRecent && this.recentEvents.length === 0) {
            Text('还没有整理好的事。录一段，过一会儿这里就会出现您讲的事。')
              .fontSize(13)
              .fontColor(TEXT_HINT)
              .width('100%')
          } else if (this.foldRecent) {
            ForEach(this.recentEvents.slice(0, 3), (e: MemoirEvent) => {
              Column() {
                Text(e.summary || '（这条还没写摘要）')
                  .fontSize(15)
                  .fontColor(TEXT_PRIMARY)
                  .maxLines(3)
                  .textOverflow({ overflow: TextOverflow.Ellipsis })
                  .lineHeight(23)
                  .width('100%')
                Row() {
                  Text(eventCategory(e)).fontSize(12).fontColor(WARM_ACCENT);
                  if (e.kind && e.kind !== 'episode') {
                    Text(` · ${kindLabel(e.kind)}`).fontSize(12).fontColor(TEXT_HINT);
                  }
                  if (isPending(e)) {
                    Text(' · 待确认').fontSize(12).fontColor(WARM_RED);
                  }
                }
                .width('100%')
                .margin({ top: 6 })
              }
              .width('100%')
              .padding(14)
              .backgroundColor(BG_CARD)
              .borderRadius(R_CARD_SM)
              .border({ width: 1, color: CARD_STROKE })
              .margin({ bottom: 8 })
              .onClick(() => {
                this.selectedEvent = e;
                this.detailController.open();
              })
            }, (e: MemoirEvent) => e.id)
          }

          // ⑤-b 电脑上的录音：7 天内的优先，每段都写清传没传上去、转出多少字。
          // 主动同步入口：录音/转写/整理都在电脑上做，手机只展示成品。
          // 平时进页面会自动拉一次，这个按钮是「我就要现在对一次」的手动兜底。
          Row() {
            Text('电脑上的录音')
              .fontSize(15)
              .fontWeight(FontWeight.Bold)
              .fontColor(TEXT_PRIMARY)
            Blank()
            if (this.recRangeText.length > 0) {
              Text(this.recRangeText)
                .fontSize(12)
                .fontColor(TEXT_HINT)
            }
            if (this.recsOrdered().length > 0) {
              Text(this.foldLabel(this.foldRecs, this.recsOrdered().length))
                .fontSize(12)
                .fontColor(WARM_PRIMARY)
                .height(48)
                .margin({ left: 4 })
                .padding({ left: 6, right: 4 })
                .onClick(() => { this.toggleFold('recs'); })
            }
            Text(this.syncingPc ? '正在对…' : '↻ 跟电脑对一次')
              .fontSize(12)
              .fontColor(WARM_PRIMARY)
              .height(48)
              .margin({ left: 2 })
              .padding({ left: 6, right: 4 })
              .onClick(() => { this.doSyncPc(); })
          }
          .width('100%')
          .alignItems(VerticalAlign.Center)
          .border({ width: { top: 1 }, color: SECTION_RULE })
          .padding({ top: 14 })
          .margin({ top: 20, bottom: 10 })

          // 一句话说清「手机和电脑对不对得上」：上传纯异步，但人需要一眼确认
          if (this.upToDateText.length > 0) {
            Text(this.upToDateText)
              .fontSize(13)
              .fontColor(this.upToDateColor)
              .lineHeight(19)
              .width('100%')
              .margin({ top: 6 })
          }

          if (this.recHintText.length > 0) {
            Text(this.recHintText)
              .fontSize(12)
              .fontColor(TEXT_HINT)
              .width('100%')
              .margin({ top: 8 })
          } else {
            ForEach(this.recsOrdered().slice(0, this.shownCount(this.recsOrdered().length)), (r: RecordingBrief) => {
              Row() {
                Column()
                  .width(8)
                  .height(8)
                  .borderRadius(4)
                  .backgroundColor(recFailed(r) ? WARM_RED : (recPendingAsr(r) ? WARM_ACCENT : SUCCESS))
                  .margin({ right: 10 })
                Column() {
                  Text(`${this.fmtRecWhen(r.recorded_at)} · ${humanDuration(r.duration_sec ?? 0)}`)
                    .fontSize(15)
                    .fontColor(TEXT_PRIMARY)
                    .width('100%')
                  Text(this.recMeta(r))
                    .fontSize(13)
                    .fontColor(recFailed(r) ? WARM_RED : TEXT_SECONDARY)
                    .width('100%')
                    .margin({ top: 3 })
                }
                .layoutWeight(1)
                .alignItems(HorizontalAlign.Start)
              }
              .width('100%')
              .padding({ left: 12, right: 12, top: 10, bottom: 10 })
              .backgroundColor(BG_CARD)
              .borderRadius(14)
              .margin({ top: 8 })
              .alignItems(VerticalAlign.Center)
            }, (r: RecordingBrief) => r.id)
          }

          // ⑧ 这些天说了多少：7 天 / 30 天
          Column() {
            Row() {
              Text('这些天说了多少')
                .fontSize(15)
                .fontWeight(FontWeight.Bold)
                .fontColor(TEXT_PRIMARY)
                .layoutWeight(1)
              Text('7 天')
                .fontSize(13)
                .fontColor(this.statRange === 7 ? TEXT_ON_PRIMARY : WARM_PRIMARY_DARK)
                .backgroundColor(this.statRange === 7 ? WARM_PRIMARY : BG_TINT)
                .height(48)
                .padding({ left: 14, right: 14 })
                .borderRadius(12)
                .onClick(() => { this.selectRange(7); })
              Text('30 天')
                .fontSize(13)
                .margin({ left: 6 })
                .fontColor(this.statRange === 30 ? TEXT_ON_PRIMARY : WARM_PRIMARY_DARK)
                .backgroundColor(this.statRange === 30 ? WARM_PRIMARY : BG_TINT)
                .height(48)
                .padding({ left: 14, right: 14 })
                .borderRadius(12)
                .onClick(() => { this.selectRange(30); })
            }
            .width('100%')

            Text(this.statSummary)
              .fontSize(14)
              .fontColor(TEXT_SECONDARY)
              .width('100%')
              .margin({ top: 8 })

            Row() {
              ForEach(this.barHeights, (h: number, i: number) => {
                Column()
                  .width(14)
                  .height(h)
                  .backgroundColor(WARM_ACCENT)
                  .borderRadius(3)
                  .margin({ right: 4 })
              }, (h: number, i: number) => `${i}_${h}`)
            }
            .width('100%')
            .height(60)
            .alignItems(VerticalAlign.Bottom)
            .margin({ top: 8 })
          }
          .width('100%')
          .padding(14)
          .backgroundColor(BG_CARD)
          .borderRadius(R_CARD_LG)
          .border({ width: 1, color: CARD_STROKE })
          .shadow({ radius: 8, color: CARD_SHADOW, offsetX: 0, offsetY: 2 })
          .margin({ top: 18 })

          if (this.bottomStats.length > 0) {
            Text(this.bottomStats)
              .fontSize(13)
              .fontColor(TEXT_HINT)
              .width('100%')
              .textAlign(TextAlign.Center)
              .margin({ top: 14 })
          }
        }
        .width('100%')
        .padding({ left: 20, right: 20, top: 14, bottom: 96 })
      }
      .layoutWeight(1)
      .scrollBar(BarState.Off)

      // 打字说一段：底部弹层
      if (this.showTypeDialog) {
        Column() {
          Text('打字说一段').fontSize(17).fontWeight(FontWeight.Bold).fontColor(TEXT_PRIMARY);
          Text('写下来和说出来一样，都会整理进您的人生记录。')
            .fontSize(14).fontColor(TEXT_HINT).margin({ top: 4, bottom: 10 });
          TextArea({ placeholder: '想到什么写什么，不用讲究顺序', text: this.typeText })
            .fontSize(15).height(140).margin({ bottom: 12 })
            .fontColor(TEXT_PRIMARY)
            .placeholderColor(TEXT_HINT)
            .caretColor(WARM_PRIMARY)
            .backgroundColor(BG_TINT)
            .borderRadius(R_CARD_SM)
            .onChange((v: string) => { this.typeText = v; });
          Row() {
            Button('取消')
              .layoutWeight(1).height(42).fontSize(15)
              .backgroundColor(BG_TINT).fontColor(TEXT_SECONDARY)
              .borderRadius(R_PILL + 9)
              .onClick(() => { this.showTypeDialog = false; })
            Button('保存')
              .layoutWeight(1).height(42).fontSize(15).margin({ left: 10 })
              .backgroundColor(WARM_PRIMARY).fontColor(TEXT_ON_PRIMARY)
              .borderRadius(R_PILL + 9)
              .onClick(() => this.doTypeText())
          }.width('100%')
        }
        .width('100%')
        .padding(18)
        .backgroundColor(BG_CARD)
        .borderRadius(R_CARD_LG)
        .border({ width: 1, color: DIVIDER })
        .shadow({ radius: 16, color: CARD_SHADOW, offsetX: 0, offsetY: 4 })
        .margin({ left: 16, right: 16, bottom: 16 })
      }
    }
    .width('100%')
    .height('100%')
    .backgroundColor(Color.Transparent)
  }
}
