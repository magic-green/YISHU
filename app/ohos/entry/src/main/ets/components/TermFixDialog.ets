import { promptAction } from '@kit.ArkUI';
import { TermHit, TermResult } from '../common/Models';
import * as Api from '../common/Api';
import {
  BG_CARD, BG_TINT, DIVIDER,
  TEXT_PRIMARY, TEXT_SECONDARY, TEXT_HINT, TEXT_ON_PRIMARY,
  WARM_PRIMARY_DARK, WARM_RED,
  R_CARD_SM, R_QUOTE,
} from '../common/Theme';

/**
 * 名词纠错（2026-12-15 改版，对齐 Android TermFixDialog.kt）。
 *
 * 一个词在所有地方一次改全。流程：先看影响面 → 同一个窗口里出现警告、
 * 按钮变成「确定改」→ 再点才真改；改了输入就作废旧预览。
 */
@CustomDialog
export struct TermFixDialog {
  controller: CustomDialogController;
  onDone?: () => void;
  @State old: string = '';
  @State newValue: string = '';
  @State hit: TermHit | null = null;
  @State previewedOld: string = '';
  @State confirming: boolean = false;
  @State previewing: boolean = false;
  @State busy: boolean = false;
  @State previewText: string = '';
  @State warningText: string = '';
  @State errorText: string = '';

  private toast(msg: string): void {
    promptAction.showToast({ message: msg, duration: 2000 });
  }

  private nothingToDo(h: TermHit): boolean {
    const events = h.events ?? 0;
    const people = h.people ?? [];
    const places = h.places ?? [];
    return events === 0 && people.length === 0 && places.length === 0;
  }

  private describe(h: TermHit): string {
    const old = (h.old && h.old.length > 0) ? h.old : this.old.trim();
    if (this.nothingToDo(h)) {
      return `没有事件里出现「${old}」。换个写法再试，或者这个词本来就没写错。`;
    }
    let s = `「${old}」`;
    const people = h.people ?? [];
    const places = h.places ?? [];
    if (people.length > 0) {
      s += `是人物档案：${people.join('、')}；`;
    }
    if (places.length > 0) {
      s += `是地点：${places.join('、')}；`;
    }
    s += `出现在 ${h.events ?? 0} 条事件里`;
    const samples = h.samples ?? [];
    if (samples.length > 0) {
      s += '\n' + samples.map((x: string) => `· ${x}`).join('\n');
    }
    return s;
  }

  private resetPreview(): void {
    if (this.busy || this.previewing) {
      return;
    }
    this.hit = null;
    this.previewedOld = '';
    this.confirming = false;
    this.previewText = '';
    this.warningText = '';
    this.errorText = '';
  }

  private onOldChanged(v: string): void {
    this.old = v;
    this.resetPreview();
  }

  private onNewChanged(v: string): void {
    this.newValue = v;
    this.resetPreview();
  }

  private summaryOf(r: TermResult): string {
    if (r.summary && r.summary.length > 0) {
      return r.summary;
    }
    const parts: string[] = [];
    if (r.events) {
      parts.push(`改了 ${r.events} 条事件`);
    }
    if (r.people_renamed) {
      parts.push(`改了 ${r.people_renamed} 个人名`);
    }
    if (r.people_merged) {
      parts.push(`合并 ${r.people_merged} 个重名人物`);
    }
    if (r.places_renamed) {
      parts.push(`改了 ${r.places_renamed} 个地名`);
    }
    if (r.places_merged) {
      parts.push(`合并 ${r.places_merged} 个重名地点`);
    }
    return parts.join('；') || '改好了';
  }

  private async previewOnly(): Promise<void> {
    const old = this.old.trim();
    if (old.length === 0) {
      this.toast('先填「原来叫错的」那个词');
      return;
    }
    if (this.previewing || this.busy) {
      return;
    }
    this.previewing = true;
    this.previewText = '正在数…';
    this.warningText = '';
    this.errorText = '';
    try {
      const hit = await Api.termPreview(old);
      this.hit = hit;
      this.previewedOld = old;
      this.confirming = false;
      this.previewText = this.describe(hit);
    } catch (err) {
      this.hit = null;
      this.previewedOld = '';
      this.confirming = false;
      const msg = (err as Error).message || '网络不通';
      this.previewText = `没查成：${msg}`;
    } finally {
      this.previewing = false;
    }
  }

  private async applyReplace(old: string, newVal: string): Promise<void> {
    this.busy = true;
    this.errorText = '';
    try {
      const r: TermResult = await Api.termReplace(old, newVal);
      this.toast(`改好了：${this.summaryOf(r)}`);
      this.controller.close();
      if (this.onDone) {
        this.onDone();
      }
    } catch (err) {
      const msg = (err as Error).message || '网络不通';
      this.errorText = `没改成：${msg}`;
    } finally {
      this.busy = false;
    }
  }

  private async onPrimary(): Promise<void> {
    if (this.busy || this.previewing) {
      return;
    }
    const old = this.old.trim();
    const newVal = this.newValue.trim();
    if (old.length === 0) {
      this.toast('先填「原来叫错的」那个词');
      return;
    }
    if (newVal.length === 0) {
      this.toast('再填「应该叫什么」');
      return;
    }
    if (old === newVal) {
      this.toast('前后是同一个词，没得改');
      return;
    }

    const hit = this.hit;
    if (this.confirming && this.previewedOld === old && hit) {
      if (this.nothingToDo(hit)) {
        this.toast(`没有事件里出现「${(hit.old && hit.old.length > 0) ? hit.old : old}」，不用改`);
        return;
      }
      await this.applyReplace(old, newVal);
      return;
    }

    // 还没预览过（或词改过了）：先数清楚影响面，不直接改
    this.previewing = true;
    this.warningText = '';
    this.errorText = '';
    this.previewText = '正在看会影响哪些地方…';
    try {
      const h = await Api.termPreview(old);
      this.previewing = false;
      this.hit = h;
      this.previewedOld = old;
      this.previewText = this.describe(h);
      if (this.nothingToDo(h)) {
        this.confirming = false;
        return;
      }
      this.confirming = true;
      const lines: string[] = [`确认要把「${old}」全部改成「${newVal}」吗？`];
      const people = h.people ?? [];
      const places = h.places ?? [];
      if (people.length > 0) {
        lines.push(`人物档案「${people.join('、')}」会改名；`);
      }
      if (places.length > 0) {
        lines.push(`地点「${places.join('、')}」会改名；`);
      }
      lines.push('这是批量修改，改完不能一键撤销。');
      this.warningText = lines.join('\n');
    } catch (err) {
      this.previewing = false;
      const msg = (err as Error).message || '网络不通';
      this.errorText = `没查成：${msg}`;
    }
  }

  private primaryLabel(): string {
    if (this.busy) {
      return '正在改…';
    }
    if (this.previewing) {
      return '正在看会影响哪些地方…';
    }
    return this.confirming ? '确定改' : '改这些地方';
  }

  private primaryDisabled(): boolean {
    if (this.busy || this.previewing) {
      return true;
    }
    if (this.confirming && this.hit && this.nothingToDo(this.hit)) {
      return true;
    }
    if (!this.confirming && this.hit && this.previewedOld === this.old.trim() && this.nothingToDo(this.hit)) {
      return true;
    }
    return false;
  }

  build() {
    Column() {
      Text('名词纠错')
        .fontSize(19).fontWeight(FontWeight.Bold).fontColor(TEXT_PRIMARY)
        .width('100%')
      Text('把说错的那个词填在下面，所有事件里都会一起改。人名叫错、地名叫错、小名记错都在这改。')
        .fontSize(14).fontColor(TEXT_SECONDARY).lineHeight(20)
        .width('100%').margin({ top: 4 })

      Scroll() {
        Column() {
          Text('原来叫错的')
            .fontSize(14).fontWeight(FontWeight.Bold).fontColor(TEXT_SECONDARY)
            .width('100%').margin({ top: 12, bottom: 4 })
          TextInput({ text: this.old, placeholder: '比如：旧称呼' })
            .fontSize(16).fontColor(TEXT_PRIMARY).placeholderColor(TEXT_HINT)
            .backgroundColor(BG_TINT).borderRadius(R_CARD_SM)
            .height(52).padding({ left: 12, right: 12 })
            .enabled(!this.busy && !this.previewing)
            .onChange((v: string) => this.onOldChanged(v))

          Text('应该叫什么')
            .fontSize(14).fontWeight(FontWeight.Bold).fontColor(TEXT_SECONDARY)
            .width('100%').margin({ top: 12, bottom: 4 })
          TextInput({ text: this.newValue, placeholder: '比如：规范称呼' })
            .fontSize(16).fontColor(TEXT_PRIMARY).placeholderColor(TEXT_HINT)
            .backgroundColor(BG_TINT).borderRadius(R_CARD_SM)
            .height(52).padding({ left: 12, right: 12 })
            .enabled(!this.busy && !this.previewing)
            .onChange((v: string) => this.onNewChanged(v))

          Button(this.previewing ? '正在数…' : '先看会影响多少条')
            .width('100%').height(48).margin({ top: 12 })
            .fontSize(15).fontWeight(FontWeight.Bold)
            .fontColor(WARM_PRIMARY_DARK).backgroundColor(BG_TINT)
            .borderRadius(R_CARD_SM)
            .border({ width: 1, color: DIVIDER })
            .enabled(!this.previewing && !this.busy)
            .onClick(() => this.previewOnly())

          if (this.previewText.length > 0) {
            Text(this.previewText)
              .fontSize(14).fontColor(TEXT_PRIMARY)
              .lineHeight(21).width('100%')
              .margin({ top: 10 }).padding(12)
              .backgroundColor(BG_TINT).borderRadius(R_QUOTE)
          }

          if (this.warningText.length > 0) {
            Text(this.warningText)
              .fontSize(14).fontWeight(FontWeight.Bold).fontColor(WARM_RED)
              .lineHeight(21).width('100%')
              .margin({ top: 10 }).padding(12)
              .backgroundColor(BG_TINT).borderRadius(R_QUOTE)
              .border({ width: 1, color: DIVIDER })
          }

          if (this.errorText.length > 0) {
            Text(this.errorText)
              .fontSize(14).fontColor(WARM_RED).lineHeight(20)
              .width('100%').margin({ top: 10 })
          }
        }
        .width('100%')
      }
      .layoutWeight(1)
      .margin({ top: 2 })

      Row() {
        Button('取消')
          .layoutWeight(1).height(48)
          .fontSize(15).fontColor(TEXT_SECONDARY).backgroundColor(BG_TINT)
          .borderRadius(R_CARD_SM)
          .enabled(!this.busy)
          .onClick(() => this.controller.close())
        Blank().width(10)
        Button(this.primaryLabel())
          .layoutWeight(1).height(48)
          .fontSize(15).fontWeight(FontWeight.Bold)
          .fontColor(this.confirming ? TEXT_ON_PRIMARY : WARM_PRIMARY_DARK)
          .backgroundColor(this.confirming ? WARM_RED : BG_TINT)
          .borderRadius(R_CARD_SM)
          .enabled(!this.primaryDisabled())
          .opacity(this.primaryDisabled() ? 0.5 : 1)
          .onClick(() => this.onPrimary())
      }
      .width('100%')
      .margin({ top: 12 })
    }
    .padding(18).width('100%').constraintSize({ maxHeight: '85%' })
    .backgroundColor(BG_CARD).borderRadius(16)
  }
}
