import {
  BG_CARD, TEXT_PRIMARY, TEXT_SECONDARY, TEXT_HINT,
  WARM_PRIMARY, WARM_ACCENT, CARD_STROKE, CARD_SHADOW, R_CARD_SM, R_CARD_LG,
} from '../common/Theme';
import { promptAction } from '@kit.ArkUI';
import { router } from '@kit.ArkUI';
import { MemoirEvent, DocStatus, MemoirDoc, isPending, isArchived, eventCategory } from '../common/Models';
import * as Api from '../common/Api';
import { AppConfig } from '../common/Config';
import { EventDetailDialog } from '../components/EventDetailDialog';
import { GearButton } from '../components/GearButton';

@Component
export struct MemoirPage {
  @State subTab: number = 0; // 0 事件 1 书稿
  @State events: MemoirEvent[] = [];
  @State docs: MemoirDoc[] = [];
  @State docStatus: DocStatus | null = null;
  @State statsText: string = '';
  @State docFilter: number = 0; // 0 最新 1 历史 2 全部
  @State pendingCount: number = 0;
  @State loading: boolean = false;
  @State selectedEvent: MemoirEvent | null = null;
  @State tipText: string = '';

  private detailController: CustomDialogController = new CustomDialogController({
    builder: EventDetailDialog({
      event: this.selectedEvent as MemoirEvent,
      onChanged: () => {
        this.loadEvents();
      },
    }),
    autoCancel: true,
    customStyle: true,
  });

  aboutToAppear(): void {
    this.loadAll();
  }

  // 登录态变更 → 本页重拉（Tabs 常驻，aboutToAppear 只跑一次，见 RecordPage 同名字段）
  @StorageLink('loginEpoch') @Watch('onLoginEpoch') loginEpoch: number = 0;
  // 配置就绪（EntryAbility 读完 token/baseUrl）→ 同一条重拉路径，见 RecordPage 同名注释
  @StorageLink('cfgEpoch') @Watch('onLoginEpoch') cfgEpoch: number = 0;

  onLoginEpoch(): void {
    this.loadAll();
  }

  private async loadAll(): Promise<void> {
    this.loadEvents();
    this.loadDocs();
    this.loadStatus();
  }

  private async loadEvents(): Promise<void> {
    this.loading = true;
    try {
      const list = await Api.timeline('recent', true, 300);
      this.events = list.filter((e: MemoirEvent) => !isArchived(e));
      this.pendingCount = this.events.filter((e: MemoirEvent) => isPending(e)).length;
    } catch (err) {
      this.tipText = '暂时连不上服务器，联网后再看';
    } finally {
      this.loading = false;
    }
  }

  private async loadDocs(): Promise<void> {
    const scope = this.docFilter === 0 ? 'latest' : (this.docFilter === 1 ? 'history' : 'all');
    try {
      this.docs = await Api.docs(scope);
    } catch (err) {
      this.tipText = '书稿暂时取不到';
    }
  }

  private async loadStatus(): Promise<void> {
    try {
      const s = await Api.stats();
      this.statsText = `${s.events ?? 0} 件事 · ${s.people ?? 0} 个人 · ${s.recordings ?? 0} 段录音`;
    } catch (err) {
      this.statsText = '';
    }
    try {
      this.docStatus = await Api.docStatus();
    } catch (err) {
      // 顶部状态条可空
    }
  }

  private toast(msg: string): void {
    promptAction.showToast({ message: msg, duration: 2000 });
  }

  private statusText(): string {
    const d = this.docStatus;
    if (!d) {
      return '';
    }
    if ((d.events_since_doc ?? 0) > 0 || (d.chars_since_doc ?? 0) > 0) {
      return `成文之后新增 ${d.events_since_doc ?? 0} 件事，约 ${d.event_chars_since_doc ?? 0} 字 —— 家里人在电脑上可以更新一版`;
    }
    if (d.last_doc_at) {
      return `已经是最新的：成文后没再提取到新事件`;
    }
    return '还没有可成文的事件';
  }

  private fmtTime(s: string | null | undefined): string {
    if (!s) {
      return '';
    }
    const d = new Date(s);
    if (isNaN(d.getTime())) {
      return s;
    }
    return `${d.getMonth() + 1}月${d.getDate()}日 ${d.getHours().toString().padStart(2, '0')}:${d.getMinutes().toString().padStart(2, '0')}`;
  }

  private openDoc(doc: MemoirDoc): void {
    router.pushUrl({ url: 'pages/DocReaderPage', params: { docId: doc.id } });
  }

  build() {
    Scroll() {
      Column() {
        // 页面标题（Android: 28sp bold，边距 20/20）
        // 齿轮和标题同一行、同一中线 —— 不靠跨层绝对定位（见 components/GearButton）
        Row() {
          Text('回忆录')
            .fontSize(28).fontWeight(FontWeight.Bold).fontColor(TEXT_PRIMARY)
            .layoutWeight(1).textAlign(TextAlign.Start)
          GearButton()
        }
        .width('100%')
        .alignItems(VerticalAlign.Center)
        .padding({ left: 20, top: 20, right: 14 })
        Text('按你的口吻写下来的故事')
          .fontSize(14).fontColor(TEXT_SECONDARY)
          .width('100%').textAlign(TextAlign.Start)
          .padding({ left: 20, top: 8, right: 20 })

        this.docsView()
      }
      .width('100%')
      .alignItems(HorizontalAlign.Start)
      .padding({ bottom: 96 })
    }
    .width('100%')
    .height('100%')
    .align(Alignment.Top)
    .scrollBar(BarState.Off)
    .edgeEffect(EdgeEffect.Spring)
  }

  @Builder
  docsView() {
    Column() {
      // ── 状态卡：「最近讲到哪」——一进来就看见要不要更新一版 ──────────
      // 🔴 用「外层留白 + 卡片 width('100%')」，不要 width('calc(100% - 32px')) + margin：
      //    Scroll 内 Column 的百分比宽度算不稳，实测右侧会溢出屏幕（2026-12-05 真机截图确认）
      Row() {
        Column() {
        Text('最近讲到哪')
          .fontSize(12).fontWeight(FontWeight.Bold).fontColor(WARM_PRIMARY)
          .width('100%').textAlign(TextAlign.Start)

        if (this.docStatus) {
          Text(`最后一次录音：${this.docStatus.last_recording_at ? this.fmtTime(this.docStatus.last_recording_at) : '…'}`)
            .fontSize(13).fontColor(TEXT_PRIMARY)
            .width('100%').textAlign(TextAlign.Start).margin({ top: 10 })
          Text(`最后一次提取事件：${this.docStatus.last_extract_at ? this.fmtTime(this.docStatus.last_extract_at) : '…'}`)
            .fontSize(13).fontColor(TEXT_PRIMARY)
            .width('100%').textAlign(TextAlign.Start).margin({ top: 5 })
          Text(this.lastDocText())
            .fontSize(13).fontColor(TEXT_PRIMARY)
            .width('100%').textAlign(TextAlign.Start).margin({ top: 5 })
          Text(this.statusText())
            .fontSize(13).fontWeight(FontWeight.Bold).fontColor(TEXT_SECONDARY)
            .width('100%').textAlign(TextAlign.Start).margin({ top: 7 })
        } else {
          Text('最后一次录音：…').fontSize(13).fontColor(TEXT_PRIMARY)
            .width('100%').textAlign(TextAlign.Start).margin({ top: 10 })
          Text('最后一次提取事件：…').fontSize(13).fontColor(TEXT_PRIMARY)
            .width('100%').textAlign(TextAlign.Start).margin({ top: 5 })
          Text('最后一次成文：…').fontSize(13).fontColor(TEXT_PRIMARY)
            .width('100%').textAlign(TextAlign.Start).margin({ top: 5 })
          Text('…').fontSize(13).fontWeight(FontWeight.Bold).fontColor(TEXT_SECONDARY)
            .width('100%').textAlign(TextAlign.Start).margin({ top: 7 })
        }
        }
        .width('100%')
        .padding(16)
        .backgroundColor(BG_CARD).borderRadius(20)
        .alignItems(HorizontalAlign.Start)
      }
      .width('100%').padding({ left: 16, right: 16 }).margin({ top: 20 })

      // ── 补录清单入口（手机上只读；生成新版本在电脑上做）───────
      Row() {
        Row() {
          Text('📋  补录清单 · 看了什么还缺什么')
            .fontSize(14).fontWeight(FontWeight.Bold).fontColor(WARM_PRIMARY)
            .layoutWeight(1)
          Text('›').fontSize(17).fontColor(WARM_PRIMARY)
        }
        .width('100%')
        .constraintSize({ minHeight: 48 })
        .padding(14)
        .backgroundColor(BG_CARD).borderRadius(R_CARD_SM)
        .border({ width: 1, color: CARD_STROKE })
        .alignItems(VerticalAlign.Center)
        .onClick(() => { router.pushUrl({ url: 'pages/BookPage' }); })
      }
      .width('100%').padding({ left: 16, right: 16 }).margin({ top: 20 })

      // ── 分组标题 ─────────────────────────────────────────────────
      Text('已生成的章节')
        .fontSize(16).fontWeight(FontWeight.Bold).fontColor(TEXT_PRIMARY)
        .width('100%').textAlign(TextAlign.Start)
        .padding({ left: 20, top: 24, right: 20, bottom: 12 })

      // ── 版本筛选：三个等宽 48dp（选中只换字色，底都是卡片色）──────
      Row() {
        Row() {
          Text('最新')
            .fontSize(14)
            .fontColor(this.docFilter === 0 ? WARM_PRIMARY : TEXT_SECONDARY)
            .fontWeight(this.docFilter === 0 ? FontWeight.Bold : FontWeight.Normal)
            .layoutWeight(1).height(48).textAlign(TextAlign.Center)
            .backgroundColor(BG_CARD).borderRadius(R_CARD_SM)
        .border({ width: 1, color: CARD_STROKE })
            .onClick(() => { this.docFilter = 0; this.loadDocs(); })
          Blank().width(8)
          Text('历史')
            .fontSize(14)
            .fontColor(this.docFilter === 1 ? WARM_PRIMARY : TEXT_SECONDARY)
            .fontWeight(this.docFilter === 1 ? FontWeight.Bold : FontWeight.Normal)
            .layoutWeight(1).height(48).textAlign(TextAlign.Center)
            .backgroundColor(BG_CARD).borderRadius(R_CARD_SM)
        .border({ width: 1, color: CARD_STROKE })
            .onClick(() => { this.docFilter = 1; this.loadDocs(); })
          Blank().width(8)
          Text('全部')
            .fontSize(14)
            .fontColor(this.docFilter === 2 ? WARM_PRIMARY : TEXT_SECONDARY)
            .fontWeight(this.docFilter === 2 ? FontWeight.Bold : FontWeight.Normal)
            .layoutWeight(1).height(48).textAlign(TextAlign.Center)
            .backgroundColor(BG_CARD).borderRadius(R_CARD_SM)
        .border({ width: 1, color: CARD_STROKE })
            .onClick(() => { this.docFilter = 2; this.loadDocs(); })
        }
        .width('100%')
      }
      .width('100%').padding({ left: 16, right: 16 })

      // ── 运行态 + 手动刷新（外网不稳时人得有个地方能自己按一下）────
      Row() {
        Text(this.docsHint()).fontSize(13).fontColor(TEXT_SECONDARY)
          .layoutWeight(1).textAlign(TextAlign.Start)
        Text('↻ 刷新')
          .fontSize(14).fontColor(WARM_PRIMARY)
          .height(48).padding({ left: 12, right: 12 })
          .onClick(() => {
            this.loadDocs();
            this.loadStatus();
            this.toast('正在问电脑要最新的…');
          })
      }
      .width('100%')
      .padding({ left: 20, right: 12, top: 10 })
      .alignItems(VerticalAlign.Center)

      // ── 章节列表 ─────────────────────────────────────────────────
      if (!this.loading && this.docs.length === 0) {
        Column() {
          Text('还没有生成回忆录。\n等攒够了回忆，家里人在电脑上就能让它写出来。')
            .fontSize(14).fontColor(TEXT_HINT)
            .width('100%').textAlign(TextAlign.Center)
          // 🔴 没登录就看不到任何数据，却只给「还没有」会被当成"东西丢了"——
          //    必须把原因和出口摆在用户眼前（2026-12-05 实测鸿蒙端 preferences 为空）
          if (!AppConfig.isLoggedIn()) {
            Text('登录后就能看到电脑已经写好的章节 ›')
              .fontSize(14).fontWeight(FontWeight.Bold).fontColor(WARM_PRIMARY)
              .width('100%').textAlign(TextAlign.Center)
              .padding({ top: 14 })
              .onClick(() => { router.pushUrl({ url: 'pages/SettingsEntry' }); })
          }
        }
        .width('100%').padding(32)
      } else {
        Column() {
          ForEach(this.docs, (d: MemoirDoc) => {
            Column() {
              Text(d.title)
                .fontSize(17).fontWeight(FontWeight.Bold).fontColor(TEXT_PRIMARY)
                .width('100%').textAlign(TextAlign.Start)
              Text(this.docPeek(d))
                .fontSize(14).fontColor(TEXT_SECONDARY)
                .maxLines(1).textOverflow({ overflow: TextOverflow.Ellipsis })
                .width('100%').textAlign(TextAlign.Start).margin({ top: 4 })
              Text(`${d.word_count} 字 · 第 ${d.version} 版 · ${this.fmtTime(d.created_at)}`)
                .fontSize(13).fontColor(TEXT_HINT)
                .width('100%').textAlign(TextAlign.Start).margin({ top: 6 })
            }
            .width('100%')
            .padding(14)
            .backgroundColor(BG_CARD).borderRadius(R_CARD_SM)
        .border({ width: 1, color: CARD_STROKE })
            .margin({ top: 8 })
            .alignItems(HorizontalAlign.Start)
            .onClick(() => { this.openDoc(d); })
          }, (d: MemoirDoc) => d.id)
        }
        .width('100%')
        .padding({ left: 16, right: 16, top: 10 })
      }
    }
    .width('100%').alignItems(HorizontalAlign.Start)
  }

  private lastDocText(): string {
    const d = this.docStatus;
    if (!d || !d.last_doc_at) {
      return '最后一次成文：…';
    }
    const title = d.last_doc_title && d.last_doc_title.length > 0 ? d.last_doc_title : '回忆录';
    return `最后一次成文：${this.fmtTime(d.last_doc_at)}（《${title}》 第 ${d.last_doc_version ?? 0} 版，${d.last_doc_word_count ?? 0} 字）`;
  }

  private docsHint(): string {
    if (this.loading) {
      return '正在翻…';
    }
    if (this.docs.length === 0) {
      return '写好之后会出现在这里';
    }
    return `共 ${this.docs.length} 篇`;
  }

  private docPeek(d: MemoirDoc): string {
    const c = (d.content || '').replace(/[#\n\r]/g, ' ').trim();
    if (c.length === 0) {
      return '（这一版还没有正文）';
    }
    return c.length > 30 ? `「${c.substring(0, 30)}……」` : `「${c}」`;
  }
}
