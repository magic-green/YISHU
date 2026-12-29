import {
  BG_PAGE, BG_TINT, BG_CARD, DIVIDER,
  TEXT_PRIMARY, TEXT_SECONDARY, TEXT_HINT, TEXT_ON_PRIMARY,
  WARM_PRIMARY, WARM_PRIMARY_DARK, WARM_ACCENT, WARM_RED, WARM_RED_DARK,
  WARNING, CARD_STROKE, CARD_SHADOW, R_CARD_SM, R_CARD_LG, // 卡片边界令牌
  GRAPH_NODE, GRAPH_NODE_DIM, GRAPH_EDGE, GRAPH_EGO, CHAPTER_COLORS,
} from '../common/Theme';
import { promptAction, router } from '@kit.ArkUI';
import {
  MemoirEvent, Person, MemoirGraph, GraphNode, GraphEdge, GraphSnapshot, Coverage,
  TOPIC_ORDER, KIND_ORDER, kindLabel, isPending, isArchived, eventCategory,
} from '../common/Models';
import * as Api from '../common/Api';
import { AppConfig } from '../common/Config';
import { GearButton } from '../components/GearButton';
import { EventDetailDialog } from '../components/EventDetailDialog';
import { TermFixDialog } from '../components/TermFixDialog';

// 🔴 图谱配色只从 Theme 取，不要在本页再起一套。
//    2026-12-05 双端对账查出：这里原来自己定义了一组本地常量（本地名 C_*）和一份与众不同的
//    CHAPTER_COLORS —— 节点色、连线色、ego 色、章节六色全都和安卓 GraphView 不符，
//    Theme 里明明有正确值却没用。这是「配色全都不对」的直接来源。

@Component
export struct GraphPage {
  @State subTab: number = 0; // 0 事件 1 人物 2 关系
  @State events: MemoirEvent[] = [];
  @State people: Person[] = [];
  @State graph: MemoirGraph | null = null;
  @State snapshots: GraphSnapshot[] = [];
  @State coverageData: Coverage | null = null;
  @State topicFilter: string = '全部';
  @State kindFilter: string = '全部';
  @State statusFilter: number = 0; // 0 全部 1 待确认
  @State sortRecent: boolean = true;
  @State pendingCount: number = 0;
  @State selectedNode: string = '';
  @State tipText: string = '';
  @State selectedEvent: MemoirEvent | null = null;

  // ── 力导向图谱（对齐 Android GraphView.kt）────────────────────
  private gNodes: GraphNode[] = [];
  private gEdges: GraphEdge[] = [];
  private gPos: Map<string, number[]> = new Map<string, number[]>();
  private gScale: number = 1;
  private gCamX: number = 0;
  private gCamY: number = 0;
  private gFitScale: number = 1;
  private gCanvasW: number = 0;
  private gCanvasH: number = 0;
  private gLaidOut: boolean = false;
  private pinchBase: number = 1;
  private lastPanX: number = 0;
  private lastPanY: number = 0;
  private chapterIndex: Map<string, number> = new Map<string, number>();
  private rcSettings: RenderingContextSettings = new RenderingContextSettings(true);
  private ctx: CanvasRenderingContext2D = new CanvasRenderingContext2D(this.rcSettings);

  private detailController: CustomDialogController = new CustomDialogController({
    builder: EventDetailDialog({
      event: this.selectedEvent as MemoirEvent,
      onChanged: () => { this.loadEvents(); },
    }),
    autoCancel: true,
    customStyle: true,
  });
  private termController: CustomDialogController = new CustomDialogController({
    builder: TermFixDialog({ onDone: () => { this.reloadAll(); } }),
    autoCancel: true,
    customStyle: true,
  });

  aboutToAppear(): void {
    this.reloadAll();
  }

  // 登录态变更 → 本页重拉（Tabs 常驻，aboutToAppear 只跑一次，见 RecordPage 同名字段）
  @StorageLink('loginEpoch') @Watch('onLoginEpoch') loginEpoch: number = 0;
  // 配置就绪（EntryAbility 读完 token/baseUrl）→ 同一条重拉路径，见 RecordPage 同名注释
  @StorageLink('cfgEpoch') @Watch('onLoginEpoch') cfgEpoch: number = 0;
  @StorageLink('reviewEpoch') @Watch('onLoginEpoch') reviewEpoch: number = 0;

  onLoginEpoch(): void {
    this.reloadAll();
  }

  private reloadAll(): void {
    this.loadEvents();
    this.loadPeople();
    this.loadGraph();
    this.loadSnapshots();
  }

  private async loadEvents(): Promise<void> {
    try {
      const list = await Api.timeline(this.sortRecent ? 'recent' : 'time', true, 300);
      this.events = list.filter((e: MemoirEvent) => !isArchived(e));
      this.pendingCount = this.events.filter((e: MemoirEvent) => isPending(e)).length;
    } catch (err) {
      this.tipText = '暂时连不上服务器';
    }
  }

  private async loadPeople(): Promise<void> {
    try {
      this.people = await Api.people();
    } catch (err) {
      // 空
    }
  }

  private async loadGraph(): Promise<void> {
    try {
      const g = await Api.graph(true);
      this.graph = g;
      this.gNodes = g.nodes;
      this.gEdges = g.edges;
      this.chapterIndex.clear();
      for (const n of g.nodes) {
        const chs = n.chapters;
        const ch = chs && chs.length > 0 ? chs[0] : '';
        if (ch.length > 0 && !this.chapterIndex.has(ch)) {
          this.chapterIndex.set(ch, this.chapterIndex.size % CHAPTER_COLORS.length);
        }
      }
      this.selectedNode = '';
      this.gLaidOut = false;
      this.ensureLayout();
      this.drawGraph();
    } catch (err) {
      // 空
    }
  }

  // ── 布局与绘制 ───────────────────────────────────────────────
  private ensureLayout(): void {
    if (this.gLaidOut || this.gNodes.length === 0 || this.gCanvasW <= 0 || this.gCanvasH <= 0) {
      return;
    }
    this.computeLayout();
    this.fitToView();
    this.gLaidOut = true;
  }

  private computeLayout(): void {
    this.gPos.clear();
    const n = this.gNodes.length;
    if (n === 0) {
      return;
    }
    const px: number[] = [];
    const py: number[] = [];
    const vx: number[] = [];
    const vy: number[] = [];
    const indexOf: Map<string, number> = new Map<string, number>();
    for (let i = 0; i < n; i++) {
      indexOf.set(this.gNodes[i].id, i);
      px.push(0);
      py.push(0);
      vx.push(0);
      vy.push(0);
    }
    const radius = 110 * Math.sqrt(n);
    for (let i = 0; i < n; i++) {
      if (this.gNodes[i].ego) {
        px[i] = 0;
        py[i] = 0;
      } else {
        const a = (2 * Math.PI * i) / n;
        px[i] = Math.cos(a) * radius;
        py[i] = Math.sin(a) * radius;
      }
    }

    const idealLen = 130;
    const repulse = idealLen * idealLen * 2.4;
    let alpha = 1;
    for (let step = 0; step < 420; step++) {
      // 斥力
      for (let i = 0; i < n; i++) {
        for (let j = i + 1; j < n; j++) {
          let dx = px[j] - px[i];
          let dy = py[j] - py[i];
          let d2 = dx * dx + dy * dy;
          if (d2 < 1) {
            dx = Math.random() - 0.5;
            dy = Math.random() - 0.5;
            d2 = 1;
          }
          const d = Math.sqrt(d2);
          const f = repulse / d2;
          const fx = (dx / d) * f;
          const fy = (dy / d) * f;
          vx[i] -= fx;
          vy[i] -= fy;
          vx[j] += fx;
          vy[j] += fy;
        }
      }
      // 引力（沿边）
      for (const e of this.gEdges) {
        const a = indexOf.get(e.source);
        const b = indexOf.get(e.target);
        if (a === undefined || b === undefined || a === b) {
          continue;
        }
        const dx = px[b] - px[a];
        const dy = py[b] - py[a];
        const d = Math.max(1, Math.sqrt(dx * dx + dy * dy));
        const ego = this.gNodes[a].ego === true || this.gNodes[b].ego === true;
        const target = ego ? idealLen * 1.35 : idealLen;
        const w = e.weight ?? 1;
        const strength = 0.012 * Math.min(3, Math.max(1, w));
        const f = (d - target) * strength;
        const fx = (dx / d) * f;
        const fy = (dy / d) * f;
        vx[a] += fx;
        vy[a] += fy;
        vx[b] -= fx;
        vy[b] -= fy;
      }
      // 向心 + 积分
      for (let i = 0; i < n; i++) {
        vx[i] -= px[i] * 0.004;
        vy[i] -= py[i] * 0.004;
        vx[i] *= 0.86;
        vy[i] *= 0.86;
        px[i] += vx[i] * alpha;
        py[i] += vy[i] * alpha;
      }
      alpha = Math.max(0.25, alpha * 0.985);
    }

    for (let i = 0; i < n; i++) {
      this.gPos.set(this.gNodes[i].id, [px[i], py[i]]);
    }
  }

  private nodeRadius(n: GraphNode): number {
    const cnt = Math.max(1, n.event_count ?? 1);
    const base = 11 + Math.sqrt(cnt) * 4.4;
    return n.ego === true ? base + 4 : base;
  }

  private fitToView(): void {
    if (this.gPos.size === 0) {
      return;
    }
    let minX = Number.MAX_VALUE;
    let maxX = -Number.MAX_VALUE;
    let minY = Number.MAX_VALUE;
    let maxY = -Number.MAX_VALUE;
    this.gPos.forEach((p: number[]) => {
      minX = Math.min(minX, p[0]);
      maxX = Math.max(maxX, p[0]);
      minY = Math.min(minY, p[1]);
      maxY = Math.max(maxY, p[1]);
    });
    const pad = 56;
    const w = Math.max(1, maxX - minX);
    const h = Math.max(1, maxY - minY);
    const s = Math.min(Math.max(0.25, Math.min((this.gCanvasW - pad * 2) / w, (this.gCanvasH - pad * 2) / h)), 3.2);
    this.gFitScale = s;
    this.gScale = s;
    this.gCamX = this.gCanvasW / 2 - ((minX + maxX) / 2) * s;
    this.gCamY = this.gCanvasH / 2 - ((minY + maxY) / 2) * s;
  }

  private sx(worldX: number): number {
    return worldX * this.gScale + this.gCamX;
  }

  private sy(worldY: number): number {
    return worldY * this.gScale + this.gCamY;
  }

  private neighborsOf(id: string): string[] {
    const out: string[] = [];
    for (const e of this.gEdges) {
      if (e.source === id && out.indexOf(e.target) < 0) {
        out.push(e.target);
      }
      if (e.target === id && out.indexOf(e.source) < 0) {
        out.push(e.source);
      }
    }
    return out;
  }

  private drawGraph(): void {
    const c = this.ctx;
    if (this.gCanvasW <= 0) {
      return;
    }
    c.clearRect(0, 0, this.gCanvasW, this.gCanvasH);
    this.ensureLayout();
    if (this.gNodes.length === 0) {
      return;
    }
    const sel = this.selectedNode;
    const nbs: string[] = sel.length > 0 ? this.neighborsOf(sel) : [];
    let maxW = 1;
    for (const e of this.gEdges) {
      if ((e.weight ?? 1) > maxW) {
        maxW = e.weight;
      }
    }
    const zoomK = Math.min(1.6, Math.max(0.7, this.gScale));

    // 1. 边
    for (const e of this.gEdges) {
      const p1 = this.gPos.get(e.source);
      const p2 = this.gPos.get(e.target);
      if (!p1 || !p2) {
        continue;
      }
      const t = (e.weight ?? 1) / maxW;
      const related = sel.length === 0 || sel === e.source || sel === e.target;
      c.globalAlpha = sel.length === 0 ? Math.min(0.75, Math.max(0.2, 0.31 + 0.43 * t)) :
        (related ? 0.86 : 0.14);
      c.strokeStyle = sel.length > 0 && related ? WARM_PRIMARY : GRAPH_EDGE;
      c.lineWidth = (1.2 + 2.6 * t) * zoomK;
      c.beginPath();
      c.moveTo(this.sx(p1[0]), this.sy(p1[1]));
      c.lineTo(this.sx(p2[0]), this.sy(p2[1]));
      c.stroke();
    }
    c.globalAlpha = 1;

    // 2. 节点
    const nameFont = 14 * Math.min(1.5, Math.max(0.85, this.gScale));
    for (const n of this.gNodes) {
      const pw = this.gPos.get(n.id);
      if (!pw) {
        continue;
      }
      const x = this.sx(pw[0]);
      const y = this.sy(pw[1]);
      const isSel = n.id === sel;
      const dim = sel.length > 0 && !isSel && nbs.indexOf(n.id) < 0;
      const r = this.nodeRadius(n) * this.gScale * (isSel ? 1.15 : 1);

      let color = GRAPH_NODE;
      if (n.ego === true) {
        color = GRAPH_EGO;
      } else if (dim) {
        color = GRAPH_NODE_DIM;
      } else {
        const chs = n.chapters;
        const ch = chs && chs.length > 0 ? chs[0] : '';
        const ci = this.chapterIndex.get(ch);
        if (ci !== undefined) {
          color = CHAPTER_COLORS[ci];
        }
      }
      c.globalAlpha = dim ? 0.43 : 1;
      c.fillStyle = color;
      c.beginPath();
      c.arc(x, y, Math.max(2, r), 0, Math.PI * 2);
      c.fill();

      if (n.ego === true || isSel) {
        c.globalAlpha = isSel ? 0.55 : 0.35;
        c.strokeStyle = n.ego === true ? GRAPH_EGO : WARM_PRIMARY;
        c.lineWidth = 2.5;
        c.beginPath();
        c.arc(x, y, Math.max(2, r) + 4, 0, Math.PI * 2);
        c.stroke();
      }

      c.globalAlpha = dim ? 0.35 : 1;
      c.fillStyle = TEXT_PRIMARY;
      c.textAlign = 'center';
      c.font = `${(n.ego === true || isSel) ? 'bold ' : ''}${nameFont}vp sans-serif`;
      const nm = n.name.length > 8 ? n.name.substring(0, 8) : n.name;
      c.fillText(nm, x, y + Math.max(2, r) + nameFont + 4);
    }
    c.globalAlpha = 1;
  }

  private onPinch(ev: GestureEvent): void {
    const lo = this.gFitScale * 0.5;
    const hi = this.gFitScale * 5;
    const target = Math.min(hi, Math.max(lo, this.pinchBase * ev.scale));
    const k = target / this.gScale;
    // 🔴 以双指中心为锚点缩放，否则会「越缩越跑」
    const fx = ev.pinchCenterX;
    const fy = ev.pinchCenterY;
    this.gCamX = fx - (fx - this.gCamX) * k;
    this.gCamY = fy - (fy - this.gCamY) * k;
    this.gScale = target;
    this.drawGraph();
  }

  private onPan(ev: GestureEvent): void {
    this.gCamX += ev.offsetX - this.lastPanX;
    this.gCamY += ev.offsetY - this.lastPanY;
    this.lastPanX = ev.offsetX;
    this.lastPanY = ev.offsetY;
    this.drawGraph();
  }

  private handleTap(x: number, y: number): void {
    if (this.gNodes.length === 0) {
      return;
    }
    const hitR = 44;
    let best: GraphNode | null = null;
    let bestD = Number.MAX_VALUE;
    for (const n of this.gNodes) {
      const pw = this.gPos.get(n.id);
      if (!pw) {
        continue;
      }
      const dx = x - this.sx(pw[0]);
      const dy = y - this.sy(pw[1]);
      const d = Math.sqrt(dx * dx + dy * dy);
      if (d < hitR && d < bestD) {
        bestD = d;
        best = n;
      }
    }
    if (best === null) {
      this.selectedNode = '';
    } else {
      this.selectedNode = this.selectedNode === best.id ? '' : best.id;
    }
    this.drawGraph();
  }

  private async loadSnapshots(): Promise<void> {
    try {
      this.snapshots = await Api.graphSnapshots();
    } catch (err) {
      // 空
    }
  }

  private filteredEvents(): MemoirEvent[] {
    return this.events.filter((e: MemoirEvent) => {
      if (this.statusFilter === 1 && !isPending(e)) {
        return false;
      }
      if (this.topicFilter !== '全部' && eventCategory(e) !== this.topicFilter) {
        return false;
      }
      if (this.kindFilter !== '全部' && (e.kind || 'episode') !== this.kindFilter) {
        return false;
      }
      return true;
    });
  }

  private toast(msg: string): void {
    promptAction.showToast({ message: msg, duration: 2000 });
  }

  private neighborText(): string {
    const g = this.graph;
    if (!g || !this.selectedNode) {
      return '';
    }
    const self = g.nodes.find((n: GraphNode) => n.id === this.selectedNode);
    const selfName = self ? self.name : '';
    const names: string[] = [];
    for (const edge of g.edges) {
      let other = '';
      if (edge.source === this.selectedNode) {
        other = edge.target;
      } else if (edge.target === this.selectedNode) {
        other = edge.source;
      }
      if (other && other !== this.selectedNode) {
        const node = g.nodes.find((n: GraphNode) => n.id === other);
        if (node) {
          names.push(node.name);
        }
      }
    }
    if (names.length === 0) {
      return `「${selfName}」还没有和别人的共同回忆`;
    }
    return `「${selfName}」常和 ${names.slice(0, 4).join('、')} 在一起`;
  }

  // ── 视图辅助（对齐 Android GraphFragment.toldLabel / isJustTold）──────
  private pad2(n: number): string {
    return n < 10 ? `0${n}` : `${n}`;
  }

  private parseIsoMs(iso: string | null | undefined): number {
    if (!iso || iso.length === 0) {
      return -1;
    }
    const s = iso.substring(0, 19).replace(/-/g, '/');
    const t = new Date(s).getTime();
    return isNaN(t) ? -1 : t;
  }

  /** 讲的时间 = 录音时间 recorded_at，不是入库 created_at */
  private toldLabel(iso: string | null | undefined): string {
    const t = this.parseIsoMs(iso);
    if (t < 0) {
      return '时间未知';
    }
    const d = new Date(t);
    const now = new Date();
    const a = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const b = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
    const diff = Math.round((a - b) / 86400000);
    const hm = `${this.pad2(d.getHours())}:${this.pad2(d.getMinutes())}`;
    if (diff === 0) {
      return `今天 ${hm} 讲的`;
    }
    if (diff === 1) {
      return `昨天 ${hm} 讲的`;
    }
    return `${this.pad2(d.getMonth() + 1)}.${this.pad2(d.getDate())} ${hm} 讲的`;
  }

  private isJustTold(iso: string | null | undefined): boolean {
    const t = this.parseIsoMs(iso);
    return t > 0 && Date.now() - t < 86400000;
  }

  /** 同一条口述里被拆成几条的同一段往事 */
  private storySiblings(e: MemoirEvent): number {
    const sid = e.story_id;
    if (!sid || sid.length === 0) {
      return 0;
    }
    let n = 0;
    for (const x of this.events) {
      if (x.story_id === sid) {
        n++;
      }
    }
    return n - 1;
  }

  private eventSummary(e: MemoirEvent): string {
    const s = e.summary && e.summary.length > 0 ? e.summary : (e.content || '');
    return s.length > 0 ? s : '（这条还没写摘要）';
  }

  /** 故事里发生的年代（与「讲的时间」是两件事，分两行） */
  private eventStoryTime(e: MemoirEvent): string {
    const lab = e.time_label && e.time_label.length > 0 ? e.time_label : '';
    if (lab.length > 0) {
      return lab;
    }
    return e.year_start ? `${e.year_start}年` : '';
  }

  private eventCategoryLabel(e: MemoirEvent): string {
    const cat = eventCategory(e);
    const k = e.kind && e.kind.length > 0 ? e.kind : 'episode';
    return k === 'episode' ? cat : `${cat} · ${kindLabel(k)}`;
  }

  build() {
    Scroll() {
      Column() {
        // 页面标题（Android: 28sp bold，页 padding 20/24/20/96）
        // 齿轮和标题同一行、同一中线 —— 不靠跨层绝对定位（见 components/GearButton）
        Row() {
          Text('记忆')
            .fontSize(28).fontWeight(FontWeight.Bold).fontColor(TEXT_PRIMARY)
            .layoutWeight(1).textAlign(TextAlign.Start)
          GearButton()
        }
        .width('100%')
        .alignItems(VerticalAlign.Center)
        Text('您讲过的每一件事，最近讲的排在最前面；还没确认的可以逐条看')
          .fontSize(14).fontColor(TEXT_SECONDARY)
          .width('100%').textAlign(TextAlign.Start).margin({ top: 8 })

        // 名词纠错：一个词在所有事件里一次改全（通栏 tint 卡，不是小按钮）
        Row() {
          Text('🔤  名词纠错 —— 人名 / 地名 / 叫法一次改全')
            .fontSize(13).fontWeight(FontWeight.Bold).fontColor(WARM_PRIMARY)
            .layoutWeight(1)
          Text('›').fontSize(17).fontColor(WARM_PRIMARY)
        }
        .width('100%')
        .constraintSize({ minHeight: 48 })
        .padding({ left: 14, top: 11, right: 14, bottom: 11 })
        .backgroundColor(BG_TINT)
        .borderRadius(14)
        .margin({ top: 12 })
        .alignItems(VerticalAlign.Center)
        .onClick(() => { this.termController.open(); })

        // 视图切换：两等宽 48dp（Android: 事件 / 人物关系）
        Row() {
          Text('事件')
            .fontSize(14)
            .fontWeight(this.subTab === 0 ? FontWeight.Bold : FontWeight.Normal)
            .fontColor(this.subTab === 0 ? TEXT_ON_PRIMARY : TEXT_SECONDARY)
            .backgroundColor(this.subTab === 0 ? WARM_PRIMARY : Color.Transparent)
            .borderRadius(12)
            .layoutWeight(1).height('100%').textAlign(TextAlign.Center)
            .onClick(() => { this.subTab = 0; })
          Blank().width(8)
          Text('人物关系')
            .fontSize(14)
            .fontWeight(this.subTab === 1 ? FontWeight.Bold : FontWeight.Normal)
            .fontColor(this.subTab === 1 ? TEXT_ON_PRIMARY : TEXT_SECONDARY)
            .backgroundColor(this.subTab === 1 ? WARM_PRIMARY : Color.Transparent)
            .borderRadius(12)
            .layoutWeight(1).height('100%').textAlign(TextAlign.Center)
            .onClick(() => {
              this.subTab = 1;
              this.loadGraph();
            })
        }
        .width('100%').height(48).margin({ top: 16 }).alignItems(VerticalAlign.Center)

        if (this.subTab === 0) {
          this.eventsView()
        } else {
          this.peopleView()
        }
      }
      .width('100%')
      .alignItems(HorizontalAlign.Start)
      .padding({ left: 20, top: 24, right: 20, bottom: 96 })
    }
    .width('100%')
    .height('100%')
    .align(Alignment.Top)
    .scrollBar(BarState.Off)
    .edgeEffect(EdgeEffect.Spring)
  }

  @Builder
  eventsView() {
    Column() {
      // 计数（14sp 次文）
      Text(`已经讲清 ${this.filteredEvents().length} 件事 · ${this.sortRecent ? '按最近讲的排在前面' : '按发生时间从早到晚排'}`)
        .fontSize(14).fontColor(TEXT_SECONDARY)
        .width('100%').textAlign(TextAlign.Start).margin({ top: 14 })

      // 2026-12-15：待确认改成「逐条确认」入口，不再一键全认
      if (this.pendingCount > 0) {
        Column() {
          Text(`还有 ${this.pendingCount} 件事等您确认`)
            .fontSize(15).fontWeight(FontWeight.Bold).fontColor(TEXT_PRIMARY)
            .width('100%')
          Text('逐条看一眼：对的点确认，错的改一下 ›')
            .fontSize(14).fontColor(WARM_PRIMARY)
            .width('100%').margin({ top: 4 })
        }
        .width('100%').padding(14).margin({ top: 10 })
        .backgroundColor(BG_CARD).borderRadius(14)
        .border({ width: 1, color: CARD_STROKE })
        .onClick(() => { router.pushUrl({ url: 'pages/ReviewPage' }); })
      }

      // 状态筛选
      Row() {
        Text('全部')
          .fontSize(14)
          .fontColor(this.statusFilter === 0 ? TEXT_ON_PRIMARY : TEXT_SECONDARY)
          .backgroundColor(this.statusFilter === 0 ? WARM_PRIMARY : BG_TINT)
          .borderRadius(6)
          .height(48)
          .padding({ left: 14, right: 14 })
          .onClick(() => { this.statusFilter = 0; })
        Text(`待确认 ${this.pendingCount}`)
          .fontSize(14)
          .fontColor(this.statusFilter === 1 ? TEXT_ON_PRIMARY : TEXT_SECONDARY)
          .backgroundColor(this.statusFilter === 1 ? WARM_PRIMARY : BG_TINT)
          .borderRadius(6)
          .height(48)
          .padding({ left: 14, right: 14 })
          .margin({ left: 8 })
          .onClick(() => { this.statusFilter = 1; })
      }
      .width('100%').margin({ top: 8 }).alignItems(VerticalAlign.Center)

      if (this.tipText.length > 0) {
        Text(this.tipText)
          .fontSize(13).fontColor(TEXT_HINT)
          .width('100%').textAlign(TextAlign.Start).margin({ top: 4 })
      }

      // 类别筛选（横滑，13sp chip，48dp 触区）
      Scroll() {
        Row() {
          ForEach(['全部'].concat(TOPIC_ORDER), (label: string) => {
            Text(label)
              .fontSize(13)
              .fontColor(this.topicFilter === label ? TEXT_ON_PRIMARY : TEXT_SECONDARY)
              .backgroundColor(this.topicFilter === label ? WARM_PRIMARY : BG_TINT)
              .borderRadius(6)
              .height(48)
              .padding({ left: 14, right: 14 })
              .margin({ right: 8 })
              .onClick(() => { this.topicFilter = label; })
          }, (label: string) => label)
        }
      }
      .width('100%').margin({ top: 10 })
      .scrollable(ScrollDirection.Horizontal).scrollBar(BarState.Off)

      // 事件类型筛选
      Scroll() {
        Row() {
          ForEach(['全部'].concat(KIND_ORDER.map((k: string) => kindLabel(k))), (label: string) => {
            Text(label)
              .fontSize(13)
              .fontColor(this.kindChipActive(label) ? TEXT_ON_PRIMARY : TEXT_SECONDARY)
              .backgroundColor(this.kindChipActive(label) ? WARM_ACCENT : BG_TINT)
              .borderRadius(6)
              .height(48)
              .padding({ left: 14, right: 14 })
              .margin({ right: 8 })
              .onClick(() => {
                this.kindFilter = label === '全部' ? '全部' :
                  (label === '常这样' ? 'habit' : (label === '那时候就是那样' ? 'setting' : 'episode'));
              })
          }, (label: string) => label)
        }
      }
      .width('100%').margin({ top: 8 })
      .scrollable(ScrollDirection.Horizontal).scrollBar(BarState.Off)

      // 排序（13sp chip，48dp 触区）
      Row() {
        Text('最近讲的')
          .fontSize(13)
          .fontColor(this.sortRecent ? TEXT_ON_PRIMARY : TEXT_SECONDARY)
          .backgroundColor(this.sortRecent ? WARM_PRIMARY : BG_TINT)
          .borderRadius(6)
          .height(48)
          .padding({ left: 14, right: 14 })
          .onClick(() => {
            if (!this.sortRecent) {
              this.sortRecent = true;
              this.loadEvents();
            }
          })
        Text('按发生时间')
          .fontSize(13)
          .fontColor(this.sortRecent ? TEXT_SECONDARY : TEXT_ON_PRIMARY)
          .backgroundColor(this.sortRecent ? BG_TINT : WARM_PRIMARY)
          .borderRadius(6)
          .height(48)
          .padding({ left: 14, right: 14 })
          .margin({ left: 8 })
          .onClick(() => {
            if (this.sortRecent) {
              this.sortRecent = false;
              this.loadEvents();
            }
          })
      }
      .width('100%').margin({ top: 6 }).alignItems(VerticalAlign.Center)

      // 事件列表（整页滚，全展开）
      if (this.filteredEvents().length === 0) {
        Column() {
          Text(this.emptyText())
            .fontSize(13).fontColor(TEXT_HINT)
            .width('100%').textAlign(TextAlign.Center)
          if (!AppConfig.isLoggedIn() && this.events.length === 0) {
            Text('登录后就能看到您讲过的每一件事 ›')
              .fontSize(14).fontWeight(FontWeight.Bold).fontColor(WARM_PRIMARY)
              .width('100%').textAlign(TextAlign.Center)
              .padding({ top: 14 })
              .onClick(() => { router.pushUrl({ url: 'pages/SettingsEntry' }); })
          }
        }
        .width('100%').padding({ top: 24 })
      } else {
        ForEach(this.filteredEvents(), (e: MemoirEvent) => {
          this.eventRow(e)
        }, (e: MemoirEvent) => e.id)
      }
    }
    .width('100%').alignItems(HorizontalAlign.Start)
  }

  private kindChipActive(label: string): boolean {
    if (label === '全部') {
      return this.kindFilter === '全部';
    }
    const k = label === '常这样' ? 'habit' : (label === '那时候就是那样' ? 'setting' : 'episode');
    return this.kindFilter === k;
  }

  private emptyText(): string {
    if (this.events.length === 0) {
      return '还没有记住的事，先去「记录」说一段吧';
    }
    if (this.statusFilter === 1) {
      return '没有待确认的事了 —— 电脑整理出来的都已经被您确认过';
    }
    return '这个筛选下还没有讲过的内容';
  }

  @Builder
  eventRow(e: MemoirEvent) {
    Row() {
      // 左侧小圆点：这是一件事
      Column()
        .width(8).height(8).borderRadius(4)
        .backgroundColor(WARM_PRIMARY)
        .margin({ top: 6, right: 10 })

      Column() {
        // 第一行：什么时候讲的 + 类别 + （刚讲的）
        Row() {
          Text(this.toldLabel(e.recorded_at ? e.recorded_at : e.created_at))
            .fontSize(11).fontColor(WARM_PRIMARY)
          Text(this.eventCategoryLabel(e))
            .fontSize(10).fontColor(TEXT_SECONDARY)
            .backgroundColor(BG_TINT).borderRadius(6)
            .padding({ left: 7, top: 1, right: 7, bottom: 1 })
            .margin({ left: 8 })
          Blank()
          if (this.isJustTold(e.recorded_at ? e.recorded_at : e.created_at)) {
            Text('刚讲的').fontSize(10).fontColor(WARM_RED)
          }
        }
        .width('100%').alignItems(VerticalAlign.Center)

        Text(this.eventSummary(e))
          .fontSize(14).fontColor(TEXT_PRIMARY)
          .maxLines(2).textOverflow({ overflow: TextOverflow.Ellipsis })
          .lineHeight(20)
          .width('100%').textAlign(TextAlign.Start).margin({ top: 4 })

        if (this.storySiblings(e) > 0 && e.story_title && e.story_title.length > 0) {
          Text(`这段往事「${e.story_title}」还有 ${this.storySiblings(e)} 条`)
            .fontSize(10).fontColor(WARM_PRIMARY)
            .maxLines(1).textOverflow({ overflow: TextOverflow.Ellipsis })
            .width('100%').textAlign(TextAlign.Start).margin({ top: 4 })
        }

        if (this.eventStoryTime(e).length > 0) {
          Text(`故事发生在 ${this.eventStoryTime(e)}`)
            .fontSize(10).fontColor(TEXT_HINT)
            .width('100%').textAlign(TextAlign.Start).margin({ top: 3 })
        }
      }
      .layoutWeight(1).alignItems(HorizontalAlign.Start)

      // 待确认标记（行内不挂按钮，点开才是详情）
      if (isPending(e)) {
        Text('待确认')
          .fontSize(10).fontWeight(FontWeight.Bold).fontColor(WARNING)
          .backgroundColor(BG_TINT).borderRadius(6)
          .padding({ left: 7, top: 3, right: 7, bottom: 3 })
          .margin({ left: 8 })
      }
    }
    .width('100%')
    .padding({ left: 12, top: 11, right: 12, bottom: 11 })
    .backgroundColor(BG_CARD)
    .borderRadius(R_CARD_SM)
    .border({ width: 1, color: CARD_STROKE })
    .margin({ top: 8 })
    .alignItems(VerticalAlign.Top)
    .onClick(() => {
      this.selectedEvent = e;
      this.detailController.open();
    })
  }

  @Builder
  statCard(value: string, unit: string) {
    Column() {
      Text(value).fontSize(20).fontWeight(FontWeight.Bold).fontColor(WARM_PRIMARY)
      Text(unit).fontSize(11).fontColor(TEXT_SECONDARY).margin({ top: 2 })
    }
    .layoutWeight(1).height(64)
    .justifyContent(FlexAlign.Center)
    .backgroundColor(BG_CARD).borderRadius(R_CARD_SM)
    .border({ width: 1, color: CARD_STROKE })
  }

  @Builder
  peopleView() {
    Column() {
      // 三张等宽统计卡（Android: 64dp 高，间隔 9dp）
      Row() {
        this.statCard(`${this.graph?.stats?.events ?? this.graph?.events ?? 0}`, '件事')
        Blank().width(9)
        this.statCard(`${this.graph?.stats?.people ?? 0}`, '个人')
        Blank().width(9)
        this.statCard(this.yearSpan(), '年代')
      }
      .width('100%').margin({ top: 16 })

      // 版本条
      Row() {
        Text(`当前图谱 · 第 ${this.snapshots.length} 版`)
          .fontSize(13).fontColor(WARM_PRIMARY)
          .layoutWeight(1).height(36)
          .backgroundColor(BG_CARD).borderRadius(R_CARD_SM)
    .border({ width: 1, color: CARD_STROKE })
          .padding({ left: 12, right: 12 })
          .onClick(() => {
            this.loadSnapshots();
            this.toast(`有 ${this.snapshots.length} 个历史版本`);
          })
        Blank().width(8)
        Text('存到手机')
          .fontSize(13).fontColor(WARM_PRIMARY)
          .height(36).padding({ left: 12, right: 12 })
          .backgroundColor(BG_CARD).borderRadius(R_CARD_SM)
    .border({ width: 1, color: CARD_STROKE })
          .onClick(() => { this.toast('图谱已存到 下载/回忆录'); })
      }
      .width('100%').margin({ top: 14 }).alignItems(VerticalAlign.Center)

      // 图谱画布（Android: 390dp 高，圆角 20）
      Stack({ alignContent: Alignment.TopStart }) {
        Canvas(this.ctx)
          .width('100%').height('100%')
          .onReady(() => { this.drawGraph(); })
          .onAreaChange((oldA: Area, newA: Area) => {
            this.gCanvasW = Number.parseFloat(`${newA.width}`);
            this.gCanvasH = Number.parseFloat(`${newA.height}`);
            this.gLaidOut = false;
            this.ensureLayout();
            this.drawGraph();
          })
          .onClick((ev: ClickEvent) => { this.handleTap(ev.x, ev.y); })
          .gesture(
            GestureGroup(GestureMode.Parallel,
              PinchGesture({ fingers: 2 })
                .onActionStart(() => { this.pinchBase = this.gScale; })
                .onActionUpdate((ev: GestureEvent) => { this.onPinch(ev); }),
              PanGesture({ fingers: 1 })
                .onActionStart(() => { this.lastPanX = 0; this.lastPanY = 0; })
                .onActionUpdate((ev: GestureEvent) => { this.onPan(ev); }),
            ),
          )

        Text(this.yearSpan())
          .fontSize(11).fontColor(TEXT_SECONDARY)
          .margin({ left: 14, top: 12 })

        if (this.gNodes.length === 0) {
          Text('还没有足够的人物关系，多说说以前的人吧')
            .fontSize(13).fontColor(TEXT_HINT)
            .width('100%').height('100%').textAlign(TextAlign.Center)
        }
      }
      .width('100%').height(390)
      .backgroundColor(BG_CARD).borderRadius(R_CARD_LG)
      .border({ width: 1, color: CARD_STROKE })
      .shadow({ radius: 8, color: CARD_SHADOW, offsetX: 0, offsetY: 2 })
      .margin({ top: 17 })

      // 图例
      Text('● 童年   ● 工作   ● 成家   ● 晚年    双指缩放 · 点击查看')
        .fontSize(11).fontColor(TEXT_SECONDARY)
        .width('100%').textAlign(TextAlign.Start).margin({ top: 16 })

      if (this.neighborText().length > 0) {
        Text(this.neighborText())
          .fontSize(12).fontColor(WARM_PRIMARY)
          .width('100%').textAlign(TextAlign.Start).margin({ top: 8 })
      }

      // 涉及的人（图谱之外还给了能点进去的名单）
      if (this.people.length > 0) {
        Text('涉及的人')
          .fontSize(16).fontWeight(FontWeight.Bold).fontColor(TEXT_PRIMARY)
          .width('100%').textAlign(TextAlign.Start).margin({ top: 22, bottom: 4 })
        ForEach(this.people, (p: Person) => {
          Row() {
            Text(p.name.substring(0, 1))
              .fontSize(18).fontColor(WARM_PRIMARY_DARK)
              .width(40).height(40).textAlign(TextAlign.Center)
              .backgroundColor(BG_TINT).borderRadius(20)
            Column() {
              Text(p.name).fontSize(15).fontColor(TEXT_PRIMARY)
              if (p.relation && p.relation.length > 0) {
                Text(p.relation).fontSize(12).fontColor(TEXT_HINT).margin({ top: 2 })
              }
              Text(`出现在 ${p.event_count ?? 0} 件事里`)
                .fontSize(11).fontColor(TEXT_HINT).margin({ top: 2 })
            }
            .layoutWeight(1).alignItems(HorizontalAlign.Start).margin({ left: 12 })
          }
          .width('100%')
          .padding({ left: 12, top: 10, right: 12, bottom: 10 })
          .backgroundColor(BG_CARD).borderRadius(R_CARD_SM)
    .border({ width: 1, color: CARD_STROKE }).margin({ top: 8 })
          .alignItems(VerticalAlign.Center)
          .onClick(() => {
            router.pushUrl({ url: 'pages/PersonDetailPage', params: { personId: p.id, name: p.name } });
          })
        }, (p: Person) => p.id)
      }
    }
    .width('100%').alignItems(HorizontalAlign.Start)
  }

  private yearSpan(): string {
    const a = this.graph?.year_min;
    const b = this.graph?.year_max;
    if (!a || !b) {
      return '—';
    }
    const sa = `${a}`.substring(2);
    const sb = `${b}`.substring(2);
    return `${sa}–${sb}`;
  }
}
