import { router, promptAction } from '@kit.ArkUI';
import { Coverage, CoverageGroup, CoverageEvent, BlankYear } from '../common/Models';
import * as Api from '../common/Api';
import {
  BG_PAGE, BG_CARD, BG_TINT,
  TEXT_PRIMARY, TEXT_ON_PRIMARY,
  WARM_PRIMARY, WARM_ACCENT, DIVIDER,
} from '../common/Theme';

/**
 * 补录清单（2026-12-15 简化为只读盘点，对齐 Android BookActivity.kt）。
 *
 * 手机上只做两件事：
 *   ① 看「讲了什么 · 还缺什么」——已讲事件 / 没讲完 / 空白年代；
 *   ② 点「刷新盘点」整理；看完缺口点「去补录」回记录页开录。
 * 自传结构编辑、生成成书是低频操作，留在电脑上做。
 */
@Entry
@Component
struct BookPage {
  @State coverageData: Coverage | null = null;
  @State headline: string = '正在盘点…';
  @State promiseText: string = '';
  @State listText: string = '';
  @State refreshing: boolean = false;

  aboutToAppear(): void {
    const cached = Api.coverageCached();
    if (cached) {
      this.coverageData = cached;
      this.renderCoverage(cached);
      this.headline = (cached.headline && cached.headline.length > 0 ? cached.headline : '还没有可盘点的记录') +
        '（手机里存的那一份）';
    }
    this.refreshCoverage(false);
  }

  private toast(msg: string): void {
    promptAction.showToast({ message: msg, duration: 2000 });
  }

  private goRecordAndFinish(): void {
    AppStorage.setOrCreate('tabIndex', 0);
    router.back({ url: 'pages/Index' });
  }

  private async refreshCoverage(active: boolean): Promise<void> {
    if (this.refreshing) {
      return;
    }
    this.refreshing = true;
    this.headline = active ? '正在主动整理并盘点…' : '正在盘点…';
    try {
      const c = await Api.coverage(active);
      this.coverageData = c;
      this.renderCoverage(c);
      if (active) {
        this.toast(c.headline && c.headline.length > 0 ? c.headline : '盘好了');
      }
    } catch (err) {
      // 手机上有存过的盘点就不算失败：先让人看着，说清楚这是本机那一份
      const local = this.coverageData ?? Api.coverageCached();
      if (local) {
        this.coverageData = local;
        this.renderCoverage(local);
        this.headline = (local.headline && local.headline.length > 0 ? local.headline : '还没有可盘点的记录') +
          '（手机里存的那一份）';
        if (active) {
          this.toast('没连上服务器，先看手机上存的那份');
        }
      } else {
        const msg = (err as Error).message || '未知原因';
        this.headline = `盘点失败：${msg}`;
        if (active) {
          this.toast('盘点失败，稍后再试');
        }
      }
    } finally {
      this.refreshing = false;
    }
  }

  private renderCoverage(c: Coverage): void {
    this.headline = (c.headline && c.headline.length > 0) ? c.headline : '还没有可盘点的记录';

    let promise = '';
    if (c.promise_words && c.promise_words.length > 0) {
      const pw = c.promise_words.length > 160 ? c.promise_words.substring(0, 160) : c.promise_words;
      promise = `【上次您说】\n“${pw}”`;
    }
    this.promiseText = promise;

    const sb: string[] = [];
    const threads = c.open_threads ?? [];
    if (threads.length > 0) {
      sb.push('【没说完的话】');
      threads.forEach((t: string) => sb.push(`• ${t}`));
      sb.push('');
    }
    const spoken = c.spoken ?? [];
    if (spoken.length > 0) {
      sb.push(`【已经讲过（${c.spoken_count ?? 0} 件）】`);
      spoken.forEach((g: CoverageGroup) => {
        sb.push(`▍${g.title}（${g.count} 件）`);
        g.events.slice(0, 20).forEach((e: CoverageEvent) => {
          const t = e.time_label || '';
          const sum = (e.summary && e.summary.length > 0) ? e.summary : '（未命名）';
          sb.push(`  · ${sum}${t.length > 0 ? ` [${t}]` : ''}`);
        });
        if (g.events.length > 20) {
          sb.push(`  …还有 ${g.events.length - 20} 件`);
        }
      });
      sb.push('');
    }
    const unfinished = c.unfinished ?? [];
    if (unfinished.length > 0) {
      sb.push(`【提到过、还没讲完（${c.unfinished_count ?? 0} 件）】`);
      unfinished.slice(0, 20).forEach((e: CoverageEvent) => {
        const sum = (e.summary && e.summary.length > 0) ? e.summary : '（未命名）';
        sb.push(`  · ${sum}`);
      });
      if (unfinished.length > 20) {
        sb.push(`  …还有 ${unfinished.length - 20} 件`);
      }
      sb.push('');
    }
    const blanks = c.blank_years ?? [];
    if (blanks.length > 0) {
      sb.push('【还空着的年代——该补录什么】');
      blanks.forEach((b: BlankYear) => sb.push(`  ○ ${b.hint}`));
    }
    if ((c.spoken_count ?? 0) === 0 && unfinished.length === 0 && blanks.length === 0) {
      sb.push('还没有整理出事件。录一段，再点「刷新盘点」。');
    }
    this.listText = sb.join('\n');
  }

  build() {
    Column() {
      Row() {
        Text('‹')
          .fontSize(26).width(48).height(48).textAlign(TextAlign.Center)
          .fontColor(TEXT_PRIMARY)
          .onClick(() => router.back())
        Text('补录清单')
          .fontSize(17).fontWeight(FontWeight.Medium).fontColor(TEXT_PRIMARY)
      }
      .width('100%').height(50).padding({ left: 4 }).backgroundColor(BG_TINT)

      Scroll() {
        Column() {
          Text(this.headline)
            .fontSize(19).fontWeight(FontWeight.Bold).fontColor(TEXT_PRIMARY)
            .width('100%').lineHeight(27)

          if (this.promiseText.length > 0) {
            Text(this.promiseText)
              .fontSize(17).fontColor(WARM_ACCENT).lineHeight(25)
              .width('100%').margin({ top: 10 })
          }

          if (this.listText.length > 0) {
            Text(this.listText)
              .fontSize(17).fontColor(TEXT_PRIMARY).lineHeight(25)
              .width('100%').margin({ top: 14 })
              .copyOption(CopyOptions.LocalDevice)
          }

          Button('🎙  去补录没讲的部分 ›')
            .width('100%').height(52).margin({ top: 22 })
            .fontSize(16).fontWeight(FontWeight.Bold)
            .fontColor(TEXT_ON_PRIMARY).backgroundColor(WARM_PRIMARY)
            .borderRadius(26)
            .onClick(() => this.goRecordAndFinish())
        }
        .width('100%').alignItems(HorizontalAlign.Start)
        .padding({ left: 20, top: 18, right: 20, bottom: 24 })
      }
      .layoutWeight(1)
      .edgeEffect(EdgeEffect.Spring)

      Column() {
        Button(this.refreshing ? '正在盘点…' : '刷新盘点')
          .width('100%').height(52)
          .fontSize(16).fontWeight(FontWeight.Bold)
          .fontColor(TEXT_ON_PRIMARY).backgroundColor(WARM_PRIMARY)
          .borderRadius(26)
          .enabled(!this.refreshing)
          .opacity(this.refreshing ? 0.6 : 1)
          .onClick(() => this.refreshCoverage(true))
      }
      .width('100%').padding(12).backgroundColor(BG_CARD)
      .border({ width: { top: 1 }, color: DIVIDER })
    }
    .width('100%').height('100%').backgroundColor(BG_PAGE)
  }
}
