import { router } from '@kit.ArkUI'
import { SettingsPage } from './SettingsPage'
import { BG_PAGE, PARCHMENT_LIGHT, PARCHMENT_DARK, BG_TINT, DIVIDER, TEXT_PRIMARY } from '../common/Theme'

/** 设置页入口：从右上角齿轮进来，带返回箭头（对齐 Android Theme.Memoir.WithActionBar） */
@Entry
@Component
struct SettingsEntry {
  build() {
    Column() {
      Row() {
        Text('‹')
          .fontSize(26)
          .fontColor(TEXT_PRIMARY)
          .width(44)
          .height(48)
          .textAlign(TextAlign.Center)
          .onClick(() => {
            router.back();
          });
        Text('设置')
          .fontSize(17)
          .fontWeight(FontWeight.Medium)
          .fontColor(TEXT_PRIMARY)
          .layoutWeight(1);
        Text('').width(44)
      }
      .width('100%')
      .height(48)
      .backgroundColor(BG_TINT)
      .border({ width: { bottom: 1 }, color: DIVIDER })

      Column() {
        SettingsPage()
      }
      .layoutWeight(1)
      .width('100%')
    }
    .width('100%')
    .height('100%')
    .backgroundColor(BG_PAGE)
    .linearGradient({
      angle: 155,
      colors: [[PARCHMENT_LIGHT, 0], [BG_PAGE, 0.42], [PARCHMENT_DARK, 1]],
    })
  }
}
