import { router } from '@kit.ArkUI';
import { GEAR_BG, GEAR_STROKE } from '../common/Theme';

/**
 * 右上角设置齿轮（深褐实底 + 铜金描边）。
 *
 * 🔴 为什么做成组件、由每个页面自己的头部行来放，而不是在 Index 里绝对定位
 *    （2026-12-06 owner：「根页面右上角的图标和齿轮还一高一低」）：
 *      .position({x:'100%', y:14}) 和 Stack + margin 两种写法都试过，
 *      uitest dumpLayout 实测齿轮圆心比头像圆心低 13~19vp，怎么调都对不齐 ——
 *      Stack 里的对齐参考系不是「内容区顶」，多出来的偏移量跟着安全区变。
 *    放进页面头部的 Row 里，靠 alignItems(VerticalAlign.Center) 居中，
 *    40 高齿轮与 38 高头像在同一个行盒里，圆心必然重合，跟设备/安全区无关。
 *
 * 🔴 属性名不能叫 size：CustomComponent 自带 size，会报
 *    「Property 'size' ... is not assignable to the same property in base type」。
 */
@Component
export struct GearButton {
  @Prop diameter: number = 40;
  @Prop iconSize: number = 19;

  build() {
    Stack() {
      Text('⚙')
        .fontSize(this.iconSize)
        .fontColor('#FFF3D6')
    }
    .width(this.diameter)
    .height(this.diameter)
    .backgroundColor(GEAR_BG)
    .borderRadius(this.diameter / 2)
    .border({ width: 1.5, color: GEAR_STROKE })
    .shadow({ radius: 6, color: '#265C3D18', offsetX: 0, offsetY: 2 })
    .onClick(() => {
      router.pushUrl({ url: 'pages/SettingsEntry' });
    })
  }
}
