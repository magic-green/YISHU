import { promptAction, router } from '@kit.ArkUI';
import {
  MemoirEvent, EventDetail, StorySibling,
  isPending, kindLabel, eventCategory,
} from '../common/Models';
import * as Api from '../common/Api';
import {
  BG_PAGE, BG_CARD, BG_TINT, DIVIDER, CARD_STROKE,
  TEXT_PRIMARY, TEXT_SECONDARY, TEXT_HINT, TEXT_ON_PRIMARY,
  WARM_PRIMARY, WARM_ACCENT, WARM_RED, WARNING,
  R_CARD, R_CARD_SM, R_CARD_LG, R_CHIP, R_QUOTE,
} from '../common/Theme';
import { EventEditorView } from '../components/EventDetailDialog';
import { TermFixDialog } from '../components/TermFixDialog';

/**
 * 逐条确认（2026-12-15 新增，对齐 Android ReviewActivity.kt）。
 *
 * 老人一次只看一件事：上面写清进度，中间看全文和原话，
 * 下面四个动作——对、改一下、先看下一条、这条不对。
 */
@Entry
@Component
struct ReviewPage {
  @State phase: string = 'loading'; // loading / error / review / done
  @State errorText: string = '';
  @State remaining: MemoirEvent[] = [];
  @State originalTotal: number = 0;
  @State current: MemoirEvent | null = null;
  @State timelineFromCache: boolean = false;
  @State currentFromCache: boolean = false;
  @State detailPending: boolean = false;
  @State fetchNote: string = '';
  @State fetchRetry: boolean = false;
  @State confirmBusy: boolean = false;
  @State showEditor: boolean = false;
  @State editEvent: EventDetail | null = null;

  private termController: CustomDialogController = new CustomDialogController({
    builder: TermFixDialog({ onDone: () => { this.bumpEpoch(); this.load(); } }),
    autoCancel: true,
    customStyle: true,
  });

  aboutToAppear(): void {
    this.load();
  }

  private toast(msg: string): void {
    promptAction.showToast({ message: msg, duration: 2000 });
  }

  /** 通知常驻的记忆页刷新（GraphPage 监听 reviewEpoch） */
  private bumpEpoch(): void {
    AppStorage.setOrCreate('reviewEpoch', Date.now());
  }

  private async load(): Promise<void> {
    this.phase = 'loading';
    this.errorText = '';
    this.current = null;
    this.remaining = [];
    this.originalTotal = 0;
    this.timelineFromCache = false;
    try {
      const list = await Api.timeline('recent', true, 300);
      this.timelineFromCache = false;
      this.startWith(list.filter((e: MemoirEvent) => isPending(e)));
    } catch (err) {
      const cached = Api.timelineRecentCached() ?? Api.timelineCached();
      if (cached) {
        this.timelineFromCache = true;
        this.startWith(cached.filter((e: MemoirEvent) => isPending(e)));
      } else {
        const msg = (err as Error).message || '网络不通';
        this.errorText = `没加载出来：${msg}\n\n点这里再试一次`;
        this.phase = 'error';
      }
    }
  }

  private startWith(pending: MemoirEvent[]): void {
    this.remaining = pending.slice();
    this.originalTotal = pending.length;
    if (this.remaining.length === 0) {
      this.showDone();
    } else {
      this.showNext();
    }
  }

  /** 显示队首这一条；正文/原话再从详情接口拉，拉不到就用手机里存的 */
  private showNext(): void {
    if (this.remaining.length === 0) {
      this.showDone();
      return;
    }
    const e = this.remaining[0];
    this.phase = 'review';
    this.current = e;
    this.currentFromCache = this.timelineFromCache;
    this.detailPending = true;
    this.fetchNote = '';
    this.fetchRetry = false;
    this.fetchDetail(e);
  }

  private async fetchDetail(e: MemoirEvent): Promise<void> {
    try {
      const fresh = await Api.eventDetail(e.id);
      const updated = this.remaining.map((x: MemoirEvent) => x.id === fresh.id ? fresh as MemoirEvent : x);
      this.remaining = updated;
      if (this.current && this.current.id === fresh.id) {
        this.current = fresh;
        this.currentFromCache = false;
        this.detailPending = false;
        this.fetchNote = '';
        this.fetchRetry = false;
      }
    } catch (err) {
      if (!this.current || this.current.id !== e.id) {
        return;
      }
      const cached = Api.eventDetailCached(e.id);
      if (cached) {
        this.current = cached;
        this.currentFromCache = true;
        this.detailPending = false;
        this.fetchNote = '';
        this.fetchRetry = false;
      } else {
        const msg = (err as Error).message || '网络不通';
        this.detailPending = false;
        this.fetchNote = `没连上电脑，正文没拉全：${msg}（点这里重试）`;
        this.fetchRetry = true;
      }
    }
  }

  private categoryText(): string {
    const e = this.current;
    if (!e) {
      return '';
    }
    return `${eventCategory(e)} · ${kindLabel(e.kind)}`;
  }

  private timeText(): string {
    const e = this.current;
    if (!e) {
      return '';
    }
    const story = (e.time_display && e.time_display.length > 0) ? e.time_display :
      ((e.time_label && e.time_label.length > 0) ? e.time_label :
        (e.year_start ? `${e.year_start}年` : ''));
    const parts: string[] = [];
    if (story.length > 0) {
      parts.push(`时间：${story}`);
    }
    if (e.chapter) {
      parts.push(`人生阶段：${e.chapter}`);
    }
    if (e.topic) {
      parts.push(`主题：${e.topic}`);
    }
    if (e.emotion) {
      parts.push(`当时心情：${e.emotion}`);
    }
    return parts.join('  ·  ');
  }

  private contentText(): string {
    const e = this.current;
    if (!e) {
      return '';
    }
    const c = (e.content || '').trim();
    if (c.length > 0) {
      return c;
    }
    const s = (e.summary || '').trim();
    return s.length > 0 ? s : '（这条还没有内容）';
  }

  private extraText(): string {
    const e = this.current;
    if (!e) {
      return '';
    }
    const lines: string[] = [];
    if (e.story_title) {
      lines.push(`这段往事：${e.story_title}`);
    }
    const sibs = e.story_siblings || [];
    if (sibs.length > 0) {
      lines.push(`这段往事还有 ${sibs.length} 条：`);
      sibs.forEach((s: StorySibling) => {
        lines.push(`· ${(s.summary || '').substring(0, 40)}`);
      });
    }
    return lines.join('\n');
  }

  private noteText(): string {
    const notes: string[] = [];
    if (this.fetchNote.length > 0) {
      notes.push(this.fetchNote);
    }
    if (this.detailPending) {
      notes.push('正在把这条的正文取回来…');
    }
    if (this.currentFromCache && !this.detailPending) {
      notes.push('（这是手机上存的内容，联网后会自动更新）');
    }
    return notes.join('\n');
  }

  private progressText(): string {
    const left = this.remaining.length;
    const done = Math.max(this.originalTotal - left, 0);
    if (this.phase === 'done') {
      return this.originalTotal > 0 ? `共 ${this.originalTotal} 件，已核对 ${done} 件` : '现在没有待确认的事';
    }
    return this.originalTotal > 0
      ? `还有 ${left} 件等您确认（已核对 ${done} / ${this.originalTotal}）`
      : `还有 ${left} 件等您确认`;
  }

  private progressValue(): number {
    if (this.phase === 'done') {
      return 100;
    }
    if (this.originalTotal <= 0) {
      return 0;
    }
    const done = Math.max(this.originalTotal - this.remaining.length, 0);
    return done * 100 / this.originalTotal;
  }

  private doneTitle(): string {
    return this.originalTotal > 0 ? '都确认完了' : '现在没有待确认的事';
  }

  private doneSub(): string {
    return this.originalTotal > 0 ? '这些事都核对过了，可以回记忆页看看。' : '电脑整理出新的事后，会出现在这里等您看一眼。';
  }

  private confirmCurrent(): void {
    const e = this.current;
    if (!e || this.confirmBusy) {
      return;
    }
    this.confirmBusy = true;
    Api.setEventStatus(e.id, 'confirmed').then(() => {
      this.confirmBusy = false;
      this.toast('已确认');
      this.bumpEpoch();
      this.advance(e);
    }).catch(() => {
      this.confirmBusy = false;
      this.toast('没确认上，联网后再试');
    });
  }

  private askArchive(): void {
    const e = this.current;
    if (!e || this.confirmBusy) {
      return;
    }
    AlertDialog.show({
      title: '这条不算数？',
      message: '作废后这条不再进回忆录素材，但不会删掉——以后还能恢复。',
      autoCancel: true,
      secondaryButton: {
        value: '算了',
        fontColor: TEXT_SECONDARY,
        action: () => {
        },
      },
      primaryButton: {
        value: '作废',
        fontColor: WARM_RED,
        action: () => {
          this.doArchive(e);
        },
      },
    });
  }

  private doArchive(e: MemoirEvent): void {
    if (this.confirmBusy) {
      return;
    }
    this.confirmBusy = true;
    Api.setEventStatus(e.id, 'archived').then(() => {
      this.confirmBusy = false;
      this.toast('已记下作废');
      this.bumpEpoch();
      this.advance(e);
    }).catch(() => {
      this.confirmBusy = false;
      this.toast('没作废成，联网后再试');
    });
  }

  private advance(e: MemoirEvent): void {
    this.current = null;
    this.remaining = this.remaining.filter((x: MemoirEvent) => x.id !== e.id);
    if (this.remaining.length === 0) {
      this.showDone();
    } else {
      this.showNext();
    }
  }

  private skipCurrent(): void {
    if (this.remaining.length > 1) {
      const first = this.remaining[0];
      this.remaining = this.remaining.slice(1).concat([first]);
    }
    this.showNext();
  }

  private async openEditor(): Promise<void> {
    const e = this.current;
    if (!e) {
      return;
    }
    try {
      const d = await Api.eventDetail(e.id);
      this.editEvent = d;
      this.showEditor = true;
    } catch (err) {
      const cached = Api.eventDetailCached(e.id);
      this.editEvent = cached ? cached : (e as EventDetail);
      this.showEditor = true;
    }
  }

  private showDone(): void {
    this.current = null;
    this.phase = 'done';
  }

  build() {
    Column() {
      Row() {
        Text('‹')
          .fontSize(26).width(48).height(48).textAlign(TextAlign.Center)
          .fontColor(TEXT_PRIMARY)
          .onClick(() => {
            if (this.showEditor) {
              this.showEditor = false;
              this.editEvent = null;
            } else {
              router.back();
            }
          })
        Text('逐条确认')
          .fontSize(17).fontWeight(FontWeight.Medium).fontColor(TEXT_PRIMARY)
      }
      .width('100%').height(50).padding({ left: 4 }).backgroundColor(BG_TINT)

      if (this.showEditor && this.editEvent) {
        Column() {
          EventEditorView({
            event: this.editEvent,
            onSaved: () => {
              const id = this.editEvent ? this.editEvent.id : '';
              this.showEditor = false;
              this.editEvent = null;
              this.bumpEpoch();
              this.current = null;
              this.remaining = this.remaining.filter((x: MemoirEvent) => x.id !== id);
              if (this.remaining.length === 0) {
                this.showDone();
              } else {
                this.showNext();
              }
            },
            onCancel: () => {
              this.showEditor = false;
              this.editEvent = null;
            },
          })
        }
        .layoutWeight(1)
        .padding({ left: 18, right: 18, top: 14, bottom: 14 })
      } else {
        Scroll() {
          Column() {
            // 进度卡
            Column() {
              Text(this.phase === 'loading' ? '正在翻待确认的事…' : this.progressText())
                .fontSize(15).fontWeight(FontWeight.Bold).fontColor(TEXT_PRIMARY)
                .width('100%')
              Text('一条一条看：对的点「对，就是这样」；哪里不对就点「改一下」。')
                .fontSize(14).fontColor(TEXT_SECONDARY).lineHeight(19)
                .width('100%').margin({ top: 4 })
              Progress({ value: this.progressValue(), total: 100, type: ProgressType.Linear })
                .width('100%').height(8).margin({ top: 10 })
                .color(WARM_PRIMARY).backgroundColor(DIVIDER)
            }
            .width('100%').padding(14)
            .backgroundColor(BG_CARD).borderRadius(R_CARD_SM)
            .border({ width: 1, color: CARD_STROKE })

            Button('🔤  人名 / 地名纠错 · 一次改全')
              .width('100%').height(48).margin({ top: 12 })
              .fontSize(14).fontWeight(FontWeight.Bold)
              .fontColor(WARM_PRIMARY).backgroundColor(BG_CARD)
              .borderRadius(R_CARD_SM)
              .border({ width: 1, color: CARD_STROKE })
              .onClick(() => this.termController.open())

            if (this.phase === 'loading') {
              Text('正在翻…')
                .fontSize(15).fontColor(TEXT_HINT)
                .width('100%').margin({ top: 28 }).textAlign(TextAlign.Center)
            } else if (this.phase === 'error') {
              Text(this.errorText)
                .fontSize(15).fontColor(WARM_RED).lineHeight(22)
                .width('100%').margin({ top: 28 }).textAlign(TextAlign.Center)
                .onClick(() => this.load())
            } else if (this.phase === 'review' && this.current) {
              Column() {
                Row() {
                  Text('待确认')
                    .fontSize(13).fontWeight(FontWeight.Bold).fontColor(WARNING)
                    .backgroundColor(BG_TINT).borderRadius(R_CHIP)
                    .padding({ left: 10, top: 4, right: 10, bottom: 4 })
                  Blank()
                  Text(this.categoryText())
                    .fontSize(13).fontColor(TEXT_SECONDARY)
                }
                .width('100%')

                if (this.timeText().length > 0) {
                  Text(this.timeText())
                    .fontSize(14).fontColor(TEXT_SECONDARY).lineHeight(19)
                    .width('100%').margin({ top: 10 })
                }
                if (this.current.people && this.current.people.length > 0) {
                  Text(`人物：${this.current.people.join('、')}`)
                    .fontSize(14).fontColor(TEXT_SECONDARY).lineHeight(19)
                    .width('100%').margin({ top: 4 })
                }
                if (this.current.place) {
                  Text(`地点：${this.current.place}`)
                    .fontSize(14).fontColor(TEXT_SECONDARY).lineHeight(19)
                    .width('100%').margin({ top: 4 })
                }

                Text(this.contentText())
                  .fontSize(17).fontColor(TEXT_PRIMARY).lineHeight(25)
                  .width('100%').margin({ top: 12 })
                  .copyOption(CopyOptions.LocalDevice)

                if (this.current.original_quote) {
                  Text('当时的原话')
                    .fontSize(13).fontWeight(FontWeight.Bold).fontColor(TEXT_HINT)
                    .width('100%').margin({ top: 14 })
                  Text(`“${this.current.original_quote}”`)
                    .fontSize(16).fontStyle(FontStyle.Italic).fontColor(WARM_ACCENT).lineHeight(23)
                    .width('100%').margin({ top: 6 }).padding(12)
                    .backgroundColor(BG_TINT).borderRadius(R_QUOTE)
                }

                if (this.extraText().length > 0) {
                  Text(this.extraText())
                    .fontSize(14).fontColor(TEXT_SECONDARY).lineHeight(19)
                    .width('100%').margin({ top: 12 })
                }

                if (this.noteText().length > 0) {
                  Text(this.noteText())
                    .fontSize(13).fontColor(TEXT_HINT).lineHeight(18)
                    .width('100%').margin({ top: 10 })
                    .onClick(() => {
                      if (this.fetchRetry && this.current) {
                        this.detailPending = true;
                        this.fetchNote = '';
                        this.fetchRetry = false;
                        this.fetchDetail(this.current);
                      }
                    })
                }
              }
              .width('100%').padding(16).margin({ top: 12 })
              .backgroundColor(BG_CARD).borderRadius(R_CARD_LG)
              .border({ width: 1, color: CARD_STROKE })
              .alignItems(HorizontalAlign.Start)
            } else if (this.phase === 'done') {
              Column() {
                Text(this.doneTitle())
                  .fontSize(19).fontWeight(FontWeight.Bold).fontColor(TEXT_PRIMARY)
                  .width('100%').textAlign(TextAlign.Center)
                Text(this.doneSub())
                  .fontSize(15).fontColor(TEXT_SECONDARY).lineHeight(22)
                  .width('100%').margin({ top: 8 }).textAlign(TextAlign.Center)
              }
              .width('100%').margin({ top: 32 })
            }
          }
          .width('100%').padding({ left: 18, right: 18, top: 16, bottom: 20 })
        }
        .layoutWeight(1)

        if (this.phase === 'review' && this.current) {
          Column() {
            Button(this.confirmBusy ? '正在记下…' : '✓ 对，就是这样')
              .width('100%').height(52)
              .fontSize(16).fontWeight(FontWeight.Bold)
              .fontColor(TEXT_ON_PRIMARY).backgroundColor(WARM_PRIMARY)
              .borderRadius(26)
              .enabled(!this.confirmBusy)
              .opacity(this.confirmBusy ? 0.6 : 1)
              .onClick(() => this.confirmCurrent())

            Row() {
              Button('✎ 改一下')
                .layoutWeight(1).height(48)
                .fontSize(15).fontWeight(FontWeight.Bold)
                .fontColor(WARM_PRIMARY).backgroundColor(BG_TINT)
                .borderRadius(R_CARD_SM)
                .border({ width: 1, color: CARD_STROKE })
                .enabled(!this.confirmBusy)
                .onClick(() => this.openEditor())
              Blank().width(8)
              Button('先看下一条 ›')
                .layoutWeight(1).height(48)
                .fontSize(15).fontColor(TEXT_SECONDARY).backgroundColor(BG_TINT)
                .borderRadius(R_CARD_SM)
                .border({ width: 1, color: CARD_STROKE })
                .enabled(!this.confirmBusy)
                .onClick(() => this.skipCurrent())
            }
            .width('100%').margin({ top: 8 })

            Button('这条不对，作废')
              .width('100%').height(48).margin({ top: 2 })
              .fontSize(14).fontColor(WARM_RED)
              .backgroundColor(Color.Transparent)
              .enabled(!this.confirmBusy)
              .onClick(() => this.askArchive())
          }
          .width('100%').padding(12).backgroundColor(BG_CARD)
        } else if (this.phase === 'done') {
          Column() {
            Button('回到记忆页')
              .width('100%').height(52)
              .fontSize(16).fontWeight(FontWeight.Bold)
              .fontColor(TEXT_ON_PRIMARY).backgroundColor(WARM_PRIMARY)
              .borderRadius(26)
              .onClick(() => router.back())
          }
          .width('100%').padding(12).backgroundColor(BG_CARD)
        }
      }
    }
    .width('100%').height('100%').backgroundColor(BG_PAGE)
  }
}
