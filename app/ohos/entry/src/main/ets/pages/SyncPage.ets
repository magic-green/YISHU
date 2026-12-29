import { router, promptAction } from '@kit.ArkUI';
import { SyncSummary, SyncDocBrief } from '../common/Models';
import * as Api from '../common/Api';

/** 数据同步中心：对齐 Android SyncActivity.kt */
@Entry
@Component
struct SyncPage {
  @State summary: SyncSummary | null = null;
  @State loading: boolean = true;
  @State syncing: boolean = false;
  @State tip: string = '';

  aboutToAppear(): void {
    this.load();
  }

  private async load(): Promise<void> {
    try {
      this.summary = await Api.syncSummary();
    } catch (err) {
      this.tip = '暂时读不到电脑那边的清单，联网后再来看看';
    } finally {
      this.loading = false;
    }
  }

  private fmt(s: string | null | undefined): string {
    if (!s) {
      return '';
    }
    const d = new Date(s);
    if (isNaN(d.getTime())) {
      return s;
    }
    return `${d.getMonth() + 1}月${d.getDate()}日 ${d.getHours().toString().padStart(2, '0')}:${d.getMinutes().toString().padStart(2, '0')}`;
  }

  private async syncNow(): Promise<void> {
    this.syncing = true;
    this.tip = '正在同步…';
    try {
      // 同步 = 主动拉一遍各接口，让本地缓存更新；后端读数本身不写
      await Promise.all([
        Api.timeline('recent', true, 300),
        Api.docs('all'),
        Api.graph(true),
        Api.people(),
        Api.stats(),
      ]);
      this.tip = '两边一样，是最新的';
      await this.load();
      promptAction.showToast({ message: '已经跟电脑对好了', duration: 2000 });
    } catch (err) {
      this.tip = '只对上了一部分，网络好一点再试';
    } finally {
      this.syncing = false;
    }
  }

  build() {
    Column() {
      Row() {
        Text('‹').fontSize(26).width(40).onClick(() => router.back()).fontColor('#3B2E1B');
        Text('数据同步').fontSize(17).fontWeight(FontWeight.Medium).fontColor('#3B2E1B');
      }.width('100%').height(50).padding({ left: 12 }).backgroundColor('#F2E6CB')

      Scroll() {
        Column() {
          Text('手机上留的都是文本，不大。工作都在电脑上做，手机只显示结果。')
            .fontSize(12).fontColor('#6E5B3E').lineHeight(19).margin({ bottom: 10 });
          Text('更新 APP 不会丢数据：缓存、草稿、设置都存在手机里。只别点「卸载」或「清除数据」。')
            .fontSize(12).fontColor('#6E4A1E').lineHeight(19).padding(10)
            .backgroundColor('#F2E6CB').borderRadius(8).margin({ bottom: 18 });

          Text('① 电脑 → 手机').fontSize(14).fontWeight(FontWeight.Medium).margin({ bottom: 10 }).fontColor('#6E5B3E');

          if (this.loading) {
            Text('正在读电脑那边的清单…').fontSize(13).fontColor('#9A8663');
          } else if (this.summary) {
            Column() {
              Text(`最近讲过的事：手机存了 · 电脑 ${this.summary.events_total ?? 0} 件（已确认 ${this.summary.events_confirmed ?? 0}、待确认 ${this.summary.events_pending ?? 0}）`)
                .fontSize(13).lineHeight(20).fontColor('#3B2E1B').margin({ bottom: 6 });
              Text(`文学回忆录：电脑 ${this.summary.docs_total ?? 0} 篇`)
                .fontSize(13).lineHeight(20).fontColor('#3B2E1B').margin({ bottom: 6 });
              if (this.summary.docs) {
                ForEach(this.summary.docs.slice(0, 3), (d: SyncDocBrief) => {
                  Text(`· ${d.title}（第 ${d.version} 版）`).fontSize(12).fontColor('#9A8663').margin({ bottom: 2 });
                }, (d: SyncDocBrief) => d.id);
              }
              Text(`记忆图谱：电脑 ${this.summary.graph_people ?? 0} 个点 / ${this.summary.graph_edges ?? 0} 条线`)
                .fontSize(13).lineHeight(20).fontColor('#3B2E1B').margin({ bottom: 6 });
              Text(`人物 ${this.summary.people ?? 0} 人 · 录音 ${this.summary.recordings ?? 0} 段（电脑）`)
                .fontSize(13).lineHeight(20).fontColor('#3B2E1B').margin({ bottom: 6 });
            }.width('100%').padding(12).backgroundColor('#F8F0DB').borderRadius(10).margin({ bottom: 12 })
          }

          if (this.tip) {
            Text(this.tip).fontSize(12).fontColor('#B8873F').margin({ bottom: 10 });
          }

          Button(this.syncing ? '正在同步…' : '一键同步：把电脑的结果拿到手机')
            .width('100%').height(44).enabled(!this.syncing).margin({ bottom: 24 })
            .backgroundColor('#9A6B2F').fontColor('#FFF8E8')
            .onClick(() => this.syncNow());

          Text('② 手机 → 电脑').fontSize(14).fontWeight(FontWeight.Medium).margin({ bottom: 10 }).fontColor('#3B2E1B');
          Column() {
            Button('✓  事件确认 / 作废　›').width('100%').height(42).margin({ bottom: 8 })
              .backgroundColor('#F2E6CB').fontColor('#6E4A1E')
              .onClick(() => { router.back(); });
            Button('✎  事件纠错　›').width('100%').height(42).margin({ bottom: 8 })
              .backgroundColor('#F2E6CB').fontColor('#6E4A1E')
              .onClick(() => {
                router.back();
                promptAction.showToast({ message: '在「记录」页点一件事，就能纠错', duration: 2500 });
              });
            Button('📋  补录清单 · 看了什么还缺什么　›').width('100%').height(48).margin({ bottom: 8 })
              .backgroundColor('#F2E6CB').fontColor('#6E4A1E')
              .onClick(() => { router.pushUrl({ url: 'pages/BookPage' }); });
            Button('🎙  录音上传 / 更新记忆　›').width('100%').height(42)
              .backgroundColor('#F2E6CB').fontColor('#6E4A1E')
              .onClick(() => {
                router.back();
                promptAction.showToast({ message: '在「记录」页录音、上传、更新记忆', duration: 2500 });
              });
          }.width('100%')
        }.width('100%').padding({ left: 16, right: 16, top: 14, bottom: 30 })
      }.layoutWeight(1)
    }.width('100%').height('100%').backgroundColor('#EDE0C4')
  }
}
