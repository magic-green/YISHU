import { promptAction } from '@kit.ArkUI';
import { MemoirEvent, EventDetail, StorySibling, isPending, isArchived } from '../common/Models';
import * as Api from '../common/Api';
import {
  BG_CARD, BG_TINT, DIVIDER, CARD_STROKE,
  TEXT_PRIMARY, TEXT_SECONDARY, TEXT_HINT, TEXT_ON_PRIMARY,
  WARM_PRIMARY, WARM_ACCENT, WARM_RED, SUCCESS, WARNING,
  R_CARD_SM, R_QUOTE,
} from '../common/Theme';

/** 事件详情弹窗（2026-12-15 改版：结构化阅读 + 清楚的三步动作）。对齐 Android EventDetailDialog.kt */
@CustomDialog
export struct EventDetailDialog {
  controller: CustomDialogController;
  event: EventDetail | MemoirEvent = {} as EventDetail;
  onChanged?: () => void;
  @State detail: EventDetail | null = null;
  @State showEditor: boolean = false;
  @State loading: boolean = true;
  @State fromCache: boolean = false;
  @State busy: boolean = false;

  aboutToAppear(): void {
    this.loadDetail();
  }

  private async loadDetail(): Promise<void> {
    try {
      this.detail = await Api.eventDetail(this.event.id);
      this.fromCache = false;
    } catch (err) {
      const cached = Api.eventDetailCached(this.event.id);
      if (cached) {
        this.detail = cached;
        this.fromCache = true;
      } else {
        this.detail = this.event as EventDetail; // 断网用列表里那份
      }
    } finally {
      this.loading = false;
    }
  }

  private titleOf(): string {
    const s = (this.detail?.summary || this.event.summary || '这件事').trim();
    let cut = s.search(/[，。！？、；,!?;]/);
    if (cut < 0) {
      cut = 18;
    }
    cut = Math.min(cut, 18);
    return s.length > cut ? s.substring(0, cut) + '…' : s;
  }

  private statusLabel(): string {
    const d = this.detail;
    if (!d) {
      return '待确认';
    }
    if (isPending(d)) {
      return '待确认';
    }
    if (isArchived(d)) {
      return '已作废';
    }
    if (d.status === 'conflict') {
      return '有冲突';
    }
    return '已确认';
  }

  private statusColor(): string {
    const d = this.detail;
    if (!d) {
      return WARNING;
    }
    if (isPending(d)) {
      return WARNING;
    }
    if (isArchived(d)) {
      return TEXT_HINT;
    }
    if (d.status === 'conflict') {
      return WARM_RED;
    }
    return SUCCESS;
  }

  private timeText(): string {
    const d = this.detail;
    if (!d) {
      return '';
    }
    const parts: string[] = [];
    const story = d.time_display || d.time_label || (d.year_start ? `${d.year_start}年` : '');
    if (story.length > 0) {
      parts.push(`时间：${story}`);
    }
    if (d.chapter) {
      parts.push(`人生阶段：${d.chapter}`);
    }
    if (d.topic) {
      parts.push(`主题：${d.topic}`);
    }
    if (d.emotion) {
      parts.push(`当时心情：${d.emotion}`);
    }
    return parts.join('  ·  ');
  }

  private contentText(): string {
    const d = this.detail;
    if (!d) {
      return '';
    }
    return (d.content || '').trim().length > 0 ? (d.content as string) :
      ((d.summary || '').trim().length > 0 ? d.summary : '（这条还没有内容）');
  }

  private extraText(): string {
    const d = this.detail;
    if (!d) {
      return '';
    }
    const lines: string[] = [];
    if (d.story_title) {
      lines.push(`这段往事：${d.story_title}`);
    }
    const sibs = d.story_siblings || [];
    if (sibs.length > 0) {
      lines.push(`这段往事还有 ${sibs.length} 条：`);
      sibs.forEach((s: StorySibling) => {
        lines.push(`· ${(s.summary || '').substring(0, 40)}`);
      });
    }
    return lines.join('\n');
  }

  private noteText(): string {
    const d = this.detail;
    const notes: string[] = [];
    if (d) {
      if (isPending(d)) {
        notes.push('这条是电脑刚整理出来的，还没确认。看着对就点「对，就是这样」；哪里不对点「改一下」。');
      } else if (isArchived(d)) {
        notes.push('这条已作废，不进回忆录素材，以后可以点「恢复这条」找回。');
      } else if (d.status === 'conflict') {
        notes.push('这条和别处记录有冲突，请核对下面内容。');
      }
    }
    if (this.fromCache) {
      notes.push('（这是手机上存的内容，联网后会自动更新）');
    }
    return notes.join('\n');
  }

  private toast(msg: string): void {
    promptAction.showToast({ message: msg, duration: 2000 });
  }

  private async setStatus(statusValue: string): Promise<void> {
    if (this.busy) {
      return;
    }
    this.busy = true;
    try {
      await Api.setEventStatus(this.event.id, statusValue);
      this.toast(statusValue === 'archived' ? '已记下作废' : (statusValue === 'confirmed' && this.detail && isArchived(this.detail) ? '已记下恢复' : '已记下'));
      this.controller.close();
      if (this.onChanged) {
        this.onChanged();
      }
    } catch (err) {
      this.toast('没改成，稍后再试');
    } finally {
      this.busy = false;
    }
  }

  private askArchive(): void {
    const restore = this.detail !== null && isArchived(this.detail);
    AlertDialog.show({
      title: restore ? '把这条恢复回来？' : '这条不算数？',
      message: restore ? '恢复后会重新作为回忆录素材。' : '作废后这条不再进回忆录素材，但不会删掉——以后还能恢复。',
      autoCancel: true,
      secondaryButton: {
        value: '算了',
        fontColor: TEXT_SECONDARY,
        action: () => {
        },
      },
      primaryButton: {
        value: restore ? '恢复' : '作废',
        fontColor: restore ? SUCCESS : WARM_RED,
        action: () => {
          this.setStatus(restore ? 'confirmed' : 'archived');
        },
      },
    });
  }

  private editColor(): string {
    return this.detail && isArchived(this.detail) ? SUCCESS : WARM_RED;
  }

  build() {
    Column() {
      if (this.showEditor && this.detail) {
        // 纠错视图内嵌（ArkTS 不允许 CustomDialog 直接嵌套 CustomDialog）
        EventEditorView({
          event: this.detail,
          onSaved: () => {
            this.showEditor = false;
            this.loadDetail();
            if (this.onChanged) {
              this.onChanged();
            }
          },
          onCancel: () => {
            this.showEditor = false;
          },
        })
      } else {
        Text(this.titleOf())
          .fontSize(19)
          .fontWeight(FontWeight.Bold)
          .fontColor(TEXT_PRIMARY)
          .width('100%')
          .padding({ bottom: 10 })

        Scroll() {
          Column() {
            if (this.loading) {
              Text('正在读这条…')
                .fontSize(15).fontColor(TEXT_HINT)
                .width('100%').padding({ top: 20, bottom: 20 }).textAlign(TextAlign.Center)
            } else if (this.detail) {
              Text(this.statusLabel())
                .fontSize(13).fontWeight(FontWeight.Bold).fontColor(this.statusColor())
                .backgroundColor(BG_TINT).borderRadius(6)
                .padding({ left: 10, top: 4, right: 10, bottom: 4 })
                .alignSelf(ItemAlign.Start)

              if (this.timeText().length > 0) {
                Text(this.timeText())
                  .fontSize(14).fontColor(TEXT_SECONDARY).lineHeight(21)
                  .width('100%').margin({ top: 10 })
              }
              if (this.detail.people && this.detail.people.length > 0) {
                Text(`人物：${this.detail.people.join('、')}`)
                  .fontSize(14).fontColor(TEXT_SECONDARY).lineHeight(21)
                  .width('100%').margin({ top: 4 })
              }
              if (this.detail.place) {
                Text(`地点：${this.detail.place}`)
                  .fontSize(14).fontColor(TEXT_SECONDARY).lineHeight(21)
                  .width('100%').margin({ top: 4 })
              }
              Text(this.contentText())
                .fontSize(17).fontColor(TEXT_PRIMARY).lineHeight(25)
                .width('100%').margin({ top: 12 })
                .copyOption(CopyOptions.LocalDevice)

              if (this.detail.original_quote) {
                Text('当时的原话')
                  .fontSize(13).fontWeight(FontWeight.Bold).fontColor(TEXT_HINT)
                  .width('100%').margin({ top: 14 })
                Text(`“${this.detail.original_quote}”`)
                  .fontSize(16).fontStyle(FontStyle.Italic).fontColor(WARM_ACCENT).lineHeight(24)
                  .width('100%').margin({ top: 6 }).padding(12)
                  .backgroundColor(BG_TINT).borderRadius(R_QUOTE)
              }
              if (this.extraText().length > 0) {
                Text(this.extraText())
                  .fontSize(14).fontColor(TEXT_SECONDARY).lineHeight(20)
                  .width('100%').margin({ top: 12 })
              }
              if (this.noteText().length > 0) {
                Text(this.noteText())
                  .fontSize(14).fontColor(TEXT_HINT).lineHeight(20)
                  .width('100%').margin({ top: 12 })
              }
            }
          }
          .width('100%').alignItems(HorizontalAlign.Start)
        }
        .layoutWeight(1)
        .margin({ top: 2, bottom: 10 })

        Divider().color(DIVIDER).strokeWidth(1).margin({ top: 4, bottom: 12 })

        if (this.detail && isPending(this.detail)) {
          Button('✓ 对，就是这样')
            .width('100%').height(52)
            .fontSize(16).fontWeight(FontWeight.Bold)
            .fontColor(TEXT_ON_PRIMARY).backgroundColor(WARM_PRIMARY)
            .borderRadius(26)
            .enabled(!this.busy)
            .onClick(() => { this.setStatus('confirmed'); })
        }

        Row() {
          Button('✎ 改一下')
            .layoutWeight(1).height(48)
            .fontSize(15).fontWeight(FontWeight.Bold)
            .fontColor(WARM_PRIMARY).backgroundColor(BG_TINT)
            .borderRadius(R_CARD_SM)
            .border({ width: 1, color: CARD_STROKE })
            .onClick(() => { this.showEditor = true; })
          Blank().width(10)
          Button(this.detail && isArchived(this.detail) ? '恢复这条' : '这条不对')
            .layoutWeight(1).height(48)
            .fontSize(15).fontColor(this.editColor())
            .backgroundColor(BG_TINT).borderRadius(R_CARD_SM)
            .border({ width: 1, color: CARD_STROKE })
            .enabled(!this.busy)
            .onClick(() => { this.askArchive(); })
        }
        .width('100%').margin({ top: 10 })

        Button('关闭')
          .width('100%').height(48).margin({ top: 6 })
          .fontSize(15).fontColor(TEXT_SECONDARY)
          .backgroundColor(Color.Transparent)
          .onClick(() => this.controller.close())
      }
    }
    .padding(20)
    .width('100%')
    .constraintSize({ maxHeight: '84%' })
    .backgroundColor(BG_CARD)
    .borderRadius(16)
  }
}

/** 纠错视图：8 个字段（含正文），只提交改动过的。对齐 Android EventEditor.kt */
@Component
export struct EventEditorView {
  event: EventDetail = {} as EventDetail;
  onSaved?: () => void;
  onCancel?: () => void;
  @State fSummary: string = '';
  @State fContent: string = '';
  @State fTime: string = '';
  @State fPeople: string = '';
  @State fPlace: string = '';
  @State fQuote: string = '';
  @State fEmotion: string = '';
  @State fChapter: string = '';
  @State busy: boolean = false;
  @State errorText: string = '';

  aboutToAppear(): void {
    this.fSummary = this.event.summary || '';
    this.fContent = this.event.content || '';
    this.fTime = this.event.time_label || '';
    this.fPeople = (this.event.people || []).join('、');
    this.fPlace = this.event.place || '';
    this.fQuote = this.event.original_quote || '';
    this.fEmotion = this.event.emotion || '';
    this.fChapter = this.event.chapter || '';
  }

  private async save(): Promise<void> {
    if (this.busy) {
      return;
    }
    const patch: Api.EventPatchBody = {};
    let changed: boolean = false;
    const sum = this.fSummary.trim();
    if (sum.length > 0 && sum !== (this.event.summary || '').trim()) {
      patch.summary = sum;
      changed = true;
    }
    const content = this.fContent.trim();
    if (content.length > 0 && content !== (this.event.content || '').trim()) {
      patch.content = content;
      changed = true;
    }
    const time = this.fTime.trim();
    if (time.length > 0 && time !== (this.event.time_label || '').trim()) {
      patch.time_label = time;
      changed = true;
    }
    const peopleNew = this.fPeople.split(/[、,，]/).map((s: string) => s.trim()).filter((s: string) => s.length > 0);
    const peopleOld = this.event.people || [];
    if (this.fPeople.trim().length > 0 && peopleNew.join('|') !== peopleOld.join('|')) {
      patch.people = peopleNew;
      changed = true;
    }
    const place = this.fPlace.trim();
    if (place.length > 0 && place !== (this.event.place || '').trim()) {
      patch.place_name = (place === '无' || place === '没有') ? '' : place;
      changed = true;
    }
    const quote = this.fQuote.trim();
    if (quote.length > 0 && quote !== (this.event.original_quote || '').trim()) {
      patch.original_quote = quote;
      changed = true;
    }
    const emotion = this.fEmotion.trim();
    if (emotion.length > 0 && emotion !== (this.event.emotion || '').trim()) {
      patch.emotion = emotion;
      changed = true;
    }
    const chapter = this.fChapter.trim();
    if (chapter.length > 0 && chapter !== (this.event.chapter || '').trim()) {
      patch.chapter = chapter;
      changed = true;
    }
    if (!changed) {
      promptAction.showToast({ message: '没有改动', duration: 1500 });
      return;
    }
    this.busy = true;
    this.errorText = '';
    try {
      await Api.patchEvent(this.event.id, patch);
      let confirmed = false;
      if (isPending(this.event)) {
        // 他既然逐字核对过，就是认下了这条
        try {
          await Api.setEventStatus(this.event.id, 'confirmed');
          confirmed = true;
        } catch (err) {
          // 改好了但确认状态没提交上，不拦着关闭
        }
      }
      promptAction.showToast({
        message: confirmed ? '改好了，也已确认' : (isPending(this.event) ? '改好了，但还没标为已确认，稍后再点一次确认' : '改好了'),
        duration: 2000,
      });
      if (this.onSaved) {
        this.onSaved();
      }
    } catch (err) {
      // 失败不关窗：已经打的字都还在，改一下就能再存
      const msg = (err as Error).message || '未知原因';
      this.errorText = `没改成：${msg}`;
    } finally {
      this.busy = false;
    }
  }

  @Builder
  field(label: string, value: string, onChange: (v: string) => void, multiline: boolean, hint: string) {
    Column() {
      Text(label)
        .fontSize(14).fontWeight(FontWeight.Bold).fontColor(TEXT_SECONDARY)
        .width('100%').margin({ top: 12, bottom: 4 })
      if (multiline) {
        TextArea({ text: value, placeholder: hint })
          .fontSize(16).fontColor(TEXT_PRIMARY)
          .placeholderColor(TEXT_HINT)
          .backgroundColor(BG_TINT)
          .borderRadius(R_CARD_SM)
          .height(110)
          .padding(12)
          .onChange(onChange)
      } else {
        TextInput({ text: value, placeholder: hint })
          .fontSize(16).fontColor(TEXT_PRIMARY)
          .placeholderColor(TEXT_HINT)
          .backgroundColor(BG_TINT)
          .borderRadius(R_CARD_SM)
          .height(52)
          .padding({ left: 12, right: 12 })
          .onChange(onChange)
      }
    }
    .width('100%')
  }

  build() {
    Column() {
      Text('改一下这条')
        .fontSize(19).fontWeight(FontWeight.Bold).fontColor(TEXT_PRIMARY)
        .width('100%')
      Text('只改不对的地方，没改的不用动。')
        .fontSize(14).fontColor(TEXT_SECONDARY)
        .width('100%').margin({ top: 4 })

      Scroll() {
        Column() {
          this.field('这件事是什么（一句话）', this.fSummary, (v: string) => { this.fSummary = v; }, false, '留空表示这一项不动');
          this.field('这件事的经过（正文）', this.fContent, (v: string) => { this.fContent = v; }, true, '留空表示这一项不动');
          this.field('时间（比如「1978 年春天」）', this.fTime, (v: string) => { this.fTime = v; }, false, '留空表示这一项不动');
          this.field('涉及人物（多个人用顿号隔开，如「父亲、老王」）', this.fPeople, (v: string) => { this.fPeople = v; }, false, '留空表示这一项不动');
          this.field('地点（想清掉地点，填「无」）', this.fPlace, (v: string) => { this.fPlace = v; }, false, '留空不动；填「无」清空');
          this.field('您当时是怎么说的（原话）', this.fQuote, (v: string) => { this.fQuote = v; }, true, '留空表示这一项不动');
          this.field('当时的心情', this.fEmotion, (v: string) => { this.fEmotion = v; }, false, '比如：高兴 / 难过 / 记不清');
          this.field('属于哪一段人生', this.fChapter, (v: string) => { this.fChapter = v; }, false, '比如：童年 / 上学读书');
        }
        .width('100%')
      }
      .layoutWeight(1)
      .margin({ top: 2 })

      if (this.errorText.length > 0) {
        Text(this.errorText)
          .fontSize(14).fontColor(WARM_RED).lineHeight(20)
          .width('100%').margin({ top: 10 })
      }

      Row() {
        Button('取消')
          .layoutWeight(1).height(48)
          .fontSize(15).fontColor(TEXT_SECONDARY).backgroundColor(BG_TINT)
          .borderRadius(R_CARD_SM)
          .enabled(!this.busy)
          .onClick(() => {
            if (this.onCancel) {
              this.onCancel();
            }
          });
        Blank().width(10)
        Button(this.busy ? '正在保存…' : '保存修改')
          .layoutWeight(1).height(52)
          .fontSize(16).fontWeight(FontWeight.Bold)
          .fontColor(TEXT_ON_PRIMARY).backgroundColor(WARM_PRIMARY)
          .borderRadius(26)
          .enabled(!this.busy)
          .opacity(this.busy ? 0.6 : 1)
          .onClick(() => this.save());
      }
      .width('100%')
      .margin({ top: 10 })
    }
    .width('100%')
    .constraintSize({ maxHeight: '100%' })
  }
}
