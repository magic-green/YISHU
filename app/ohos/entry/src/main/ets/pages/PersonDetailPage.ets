import { router, promptAction } from '@kit.ArkUI';
import { MemoirEvent, Person, isArchived, kindLabel, eventCategory } from '../common/Models';
import * as Api from '../common/Api';
import { EventDetailDialog } from '../components/EventDetailDialog';

@Entry
@Component
struct PersonDetailPage {
  @State personId: string = '';
  @State name: string = '';
  @State events: MemoirEvent[] = [];
  @State selectedEvent: MemoirEvent | null = null;
  @State loading: boolean = true;

  private detailController: CustomDialogController = new CustomDialogController({
    builder: EventDetailDialog({
      event: this.selectedEvent as MemoirEvent,
      onChanged: () => {},
    }),
    autoCancel: true,
    customStyle: true,
  });

  aboutToAppear(): void {
    const p = router.getParams() as Record<string, Object>;
    if (p) {
      this.personId = (p['personId'] as string) || '';
      this.name = (p['name'] as string) || '';
    }
    this.load();
  }

  private async load(): Promise<void> {
    try {
      const list = await Api.personEvents(this.personId);
      this.events = list.filter((e: MemoirEvent) => !isArchived(e));
    } catch (err) {
      promptAction.showToast({ message: '暂时读不到，联网后再试', duration: 2000 });
    } finally {
      this.loading = false;
    }
  }

  build() {
    Column() {
      Row() {
        Text('‹').fontSize(26).width(40).onClick(() => router.back()).fontColor('#3B2E1B');
        Text(this.name).fontSize(17).fontWeight(FontWeight.Medium).fontColor('#3B2E1B');
      }.width('100%').height(50).padding({ left: 12 }).backgroundColor('#F2E6CB')

      Scroll() {
        Column() {
          Text(`共 ${this.events.length} 件事`).fontSize(13).fontColor('#6E4A1E')
            .width('100%').padding({ left: 4, bottom: 10, top: 10 });
          if (this.loading) {
            Text('正在读…').fontSize(13).fontColor('#9A8663');
          } else if (this.events.length === 0) {
            Text('还没有和这个人相关的事件').fontSize(13).fontColor('#9A8663');
          } else {
            ForEach(this.events, (e: MemoirEvent) => {
              Column() {
                Text(eventCategory(e)).fontSize(11).fontColor('#B8873F');
                Text(e.summary).fontSize(14).fontColor('#3B2E1B').margin({ top: 4 }).lineHeight(20);
              }
              .width('100%').padding(12).backgroundColor('#F8F0DB').borderRadius(10)
              .margin({ bottom: 6 }).onClick(() => { this.selectedEvent = e; this.detailController.open(); });
            }, (e: MemoirEvent) => e.id);
          }
        }.width('100%').padding({ left: 16, right: 16, bottom: 24 })
      }.layoutWeight(1)
    }.width('100%').height('100%').backgroundColor('#EDE0C4')
  }
}
