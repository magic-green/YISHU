import { promptAction } from '@kit.ArkUI';
import { pasteboard } from '@kit.BasicServicesKit';
import { AppLog } from '../common/AppLog';
import { AppConfig } from '../common/Config';

/**
 * 运行日志弹窗：手上这几百行日志不连电脑也能复制出来发人。
 * 对齐 Android 设置页「查看运行日志」。
 */
@CustomDialog
export struct LogDialog {
  controller: CustomDialogController;
  @State lines: string[] = [];
  @State copyHint: string = '';

  aboutToAppear(): void {
    this.lines = AppLog.tail(200);
    if (this.lines.length === 0) {
      this.lines = ['（还没有日志。用过一段时间再来看看。）'];
    }
  }

  private async copyAll(): Promise<void> {
    const header = `忆述 YISHU · Spoken Memoirs · 鸿蒙版 1.1.20\n服务器 ${AppConfig.getBaseUrl()}\n账号 ${AppConfig.getUsername() || '未登录'}\n—— 以下是运行日志 ——\n`;
    try {
      const data = pasteboard.createData(pasteboard.MIMETYPE_TEXT_PLAIN, header + AppLog.all());
      await pasteboard.getSystemPasteboard().setData(data);
      this.copyHint = '已复制到剪贴板';
      promptAction.showToast({ message: '日志已复制，去微信发出去', duration: 2500 });
    } catch (err) {
      this.copyHint = '复制失败，只能看着抄了';
      promptAction.showToast({ message: '复制失败', duration: 2000 });
    }
  }

  build() {
    Column() {
      Row() {
        Text('运行日志').fontSize(18).fontWeight(FontWeight.Bold).layoutWeight(1).fontColor('#3B2E1B')
        Text(`${AppLog.count()} 行`).fontSize(12).fontColor('#9A8663')
      }
      .width('100%')

      Text('最近 200 行。出问题时把这段发给我，比你口述现象准得多。')
        .fontSize(12).fontColor('#9A8663').margin({ top: 4, bottom: 10 })

      Scroll() {
        Column() {
          ForEach(this.lines, (line: string) => {
            Text(line)
              .fontSize(11)
              .lineHeight(16)
              .fontColor(line.indexOf('[E]') >= 0 ? '#B04A44' : '#444444')
              .width('100%')
              .margin({ bottom: 3 })
          }, (line: string, idx: number) => `${idx}_${line}`)
        }
        .width('100%')
        .alignItems(HorizontalAlign.Start)
      }
      .layoutWeight(1)
      .width('100%')
      .padding(10)
      .backgroundColor('#F2E6CB')
      .borderRadius(8)
      .scrollBar(BarState.Auto)

      if (this.copyHint.length > 0) {
        Text(this.copyHint).fontSize(12).fontColor('#4A8062').margin({ top: 8 })
      }

      Row() {
        Button('复制全部')
          .layoutWeight(1).height(40).fontSize(14)
          .backgroundColor('#9A6B2F').fontColor('#FFF8E8')
          .onClick(() => { this.copyAll(); })
        Button('关闭')
          .layoutWeight(1).height(40).fontSize(14).margin({ left: 10 })
          .fontColor('#6E5B3E')
          .backgroundColor('#F2E6CB')
          .onClick(() => { this.controller.close(); })
      }
      .width('100%')
      .margin({ top: 12 })
    }
    .padding(18)
    .width('100%')
    .height('78%')
    .backgroundColor('#F8F0DB')
    .borderRadius(16)
  }
}
