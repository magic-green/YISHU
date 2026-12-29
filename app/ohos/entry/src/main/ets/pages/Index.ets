import { RecordPage } from './RecordPage'
import { bundleManager } from '@kit.AbilityKit'
import { AppConfig } from '../common/Config'
import { appVersion, AppVersionInfo } from '../common/Api'
import { GraphPage } from './GraphPage'
import { MemoirPage } from './MemoirPage'
import {
  BG_PAGE, BG_TINT, DIVIDER, WARM_PRIMARY, TEXT_HINT, FS_NAV,
  PARCHMENT_LIGHT, PARCHMENT_DARK, CARD_SHADOW,
} from '../common/Theme'

/**
 * 主界面：三屏 + 悬浮胶囊导航。
 * 严格对齐 Android activity_main.xml：记录 / 记忆 / 回忆录，导航浮在内容之上。
 * 右上设置齿轮由各页头部自己摆（components/GearButton），不在这里绝对定位。
 */
@Entry
@Component
struct Index {
  @StorageLink('tabIndex') currentTab: number = 0

  aboutToAppear(): void {
    this.checkUpdate();
  }

  /** 自动版本提示（对齐安卓 A14）：发现后端声明的更新版本时提示一次 */
  private async checkUpdate(): Promise<void> {
    if (!AppConfig.isLoggedIn()) {
      return;
    }
    try {
      const remote: AppVersionInfo = await appVersion();
      const info = bundleManager.getBundleInfoForSelfSync(
        bundleManager.BundleFlag.GET_BUNDLE_INFO_DEFAULT);
      const curCode = info.versionCode;
      if (remote.versionCode > curCode && remote.versionCode > AppConfig.getUpdateSeenCode()) {
        AppConfig.setUpdateSeenCode(remote.versionCode);
        AlertDialog.show({
          title: `发现新版本 v${remote.versionName}`,
          message: (remote.notes.length > 0 ? remote.notes + '\n\n' : '') +
            `当前版本 v${info.versionName}。请让家人帮您安装新版本。`,
          autoCancel: true,
          confirm: {
            value: '知道了',
            fontColor: WARM_PRIMARY,
            action: () => {},
          },
        });
      }
    } catch (err) {
      // 版本检查失败不影响使用
    }
  }

  // 对齐 Android color/nav_item_color.xml：选中 warm_primary、未选 text_hint，
  // 🔴 安卓**没有**选中底色块（BottomNavigationView 未设 itemBackground），
  //    只换图标与文字颜色 —— 早先做的"琥珀药丸底"是多余的，视觉上差一截。
  private navColor(idx: number): string {
    return this.currentTab === idx ? WARM_PRIMARY : TEXT_HINT;
  }

  @Builder
  navItem(idx: number, label: string, icon: Resource) {
    Column() {
      // 🔴 图标走 SVG 资源 + fillColor，不用 Shape + Path().commands。
      //    实测 ArkUI 解析这套 pathData 时弧线命令（小写 a）画不出来，
      //    Shape 布局盒是 24vp，实际只渲染出 8vp 一个小点（2026-12-06 uitest 实测）。
      //    SVG 文件里的 d 与安卓 drawable 完全一致，两端真正同源。
      Image(icon)
        .width(24)
        .height(24)
        .fillColor(this.navColor(idx))
        .objectFit(ImageFit.Contain)
      Text(label)
        .fontSize(FS_NAV)
        .fontWeight(FontWeight.Bold)
        .fontColor(this.navColor(idx))
        .margin({ top: 3 })
    }
    .layoutWeight(1)
    .height(52)
    .justifyContent(FlexAlign.Center)
    .onClick(() => {
      this.currentTab = idx;
    })
  }

  build() {
    Stack({ alignContent: Alignment.Bottom }) {
      Tabs({ barPosition: BarPosition.End, index: this.currentTab }) {
        TabContent() {
          RecordPage()
        }
        .tabBar('')

        TabContent() {
          GraphPage()
        }
        .tabBar('')

        TabContent() {
          MemoirPage()
        }
        .tabBar('')
      }
      .barHeight(0)
      .scrollable(false)
      .animationDuration(0)
      .width('100%')
      .height('100%')
      .padding({ bottom: 84 })
      .onChange((index: number) => {
        this.currentTab = index;
      })

      // 🔴 设置齿轮不在这里画了：改成 components/GearButton，由三个页面各自的头部行摆放。
      //    Index 里无论用 .position() 还是 Stack + margin，齿轮圆心都比头像低十几 vp
      //    （2026-12-06 uitest dumpLayout 实测），参考系跟着安全区漂，调不准。

      // 悬浮胶囊导航
      // 🔴 不要写成 Row().width('100%').margin({left:16,right:16})：
      //    百分比宽度按父容器算、margin 再往外推，实测整体比屏幕宽 32vp 直接被裁。
      //    正确做法是外层只负责留白（padding），胶囊自己撑满剩余宽度。
      Row() {
        Row() {
          this.navItem(0, '采访', $r('app.media.ic_record'))
          this.navItem(1, '记忆', $r('app.media.ic_memory'))
          this.navItem(2, '回忆录', $r('app.media.ic_doc'))
        }
        .layoutWeight(1)
        .height(62)
        .padding({ left: 6, right: 6, top: 5, bottom: 5 })
        .backgroundColor(BG_TINT)
        .borderRadius(36)
        .border({ width: 1, color: DIVIDER })
        .shadow({ radius: 12, color: CARD_SHADOW, offsetX: 0, offsetY: 4 })
      }
      .width('100%')
      .padding({ left: 16, right: 16, bottom: 16 })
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
