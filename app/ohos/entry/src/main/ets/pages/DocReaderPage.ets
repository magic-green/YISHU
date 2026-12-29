import { router, promptAction } from '@kit.ArkUI';
import { webview } from '@kit.ArkWeb';
import { MemoirDoc } from '../common/Models';
import { AppConfig } from '../common/Config';
import * as Api from '../common/Api';

/**
 * 回忆录阅读窗（2026-12-06 重构）。
 *
 * owner 定调：「回忆录就是一个 HTML 文件，手机 APP 只是给这个文件加一个阅读窗」。
 * 所以这一页不再自己排版 —— 段落、目录、锚点跳转、A± 字号、深色模式全在那一份 HTML 里，
 * 鸿蒙 / 安卓 / 电脑浏览器看到的是同一份，改版式只改服务端一处。
 *
 * 换掉的原生能力（owner 明确同意的取舍）：
 *   ✗ 字体探测（改成网页 CSS 指定，双端一致）
 *   ✗ 选段 → 生成长图（owner：「可以不要，只要能自由选择就行」）
 *   ✓ 长按选字 + 复制：ArkWeb 自带系统选择菜单，保留
 *
 * 离线：整页 HTML 存成 filesDir/books/<docId>.html，进来先开本机那份，
 * 再后台拉最新一版覆盖（隧道慢也不白屏）。file:// 打开，页面内 localStorage 才生效。
 */
@Entry
@Component
struct DocReaderPage {
  @State docId: string = '';
  @State title: string = '回忆录';
  @State hint: string = '';
  /** 用状态驱动 src，而不是 aboutToAppear 里 controller.loadUrl：
   *  那会儿 Web 组件还没建出来，loadUrl 会抛错，页面上就是空白 */
  @State src: string = 'about:blank';
  private controller: webview.WebviewController = new webview.WebviewController();

  aboutToAppear(): void {
    const p = router.getParams() as Record<string, Object>;
    if (p && p['docId']) {
      this.docId = p['docId'] as string;
    }
    this.boot();
  }

  private toast(msg: string): void {
    promptAction.showToast({ message: msg, duration: 2500 });
  }

  private async boot(): Promise<void> {
    if (this.docId.length === 0) {
      this.hint = '这一章没找到，退回去再点一次';
      return;
    }
    // ① 先开本机那份：断网、隧道抽风都不该给人一个空白页
    const cached = Api.docHtmlCached(this.docId);
    if (cached.length > 0) {
      this.openFile();
    } else {
      this.hint = '正在翻开…';
    }
    // ② 标题：缓存里有就直接用，别为了一个标题把整页卡住
    Api.docDetail(this.docId).then((d: MemoirDoc) => {
      if (d && d.title) {
        this.title = d.title;
      }
    }).catch(() => {
      // 拿不到标题不影响读书
    });
    // ③ 再拉最新一版（后台替换）
    Api.docHtml(this.docId).then(() => {
      this.openFile();
      this.hint = '';
    }).catch(() => {
      if (cached.length === 0) {
        this.hint = '暂时读不到这一章，联网后再来';
      } else {
        this.toast('没连上服务器，先看手机上存的那份');
      }
    });
  }

  private openFile(): void {
    const path = `${AppConfig.getFilesDir()}/books/${this.docId.replace(/[^A-Za-z0-9_-]/g, '_').slice(0, 64)}.html`;
    this.src = `file://${path}`;
  }

  build() {
    Column() {
      // 标题行：‹ 返回 + 书名（网页自己也有标题，这行是给返回用的）
      Row() {
        Text('‹')
          .fontSize(26)
          .width(30)
          .fontColor('#3B2E1B')
          .onClick(() => router.back());
        Text(this.title)
          .fontSize(16)
          .fontWeight(FontWeight.Medium)
          .fontColor('#3B2E1B')
          .maxLines(1)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
          .layoutWeight(1);
      }
      .width('100%')
      .padding({ left: 16, right: 16, top: 10, bottom: 8 })
      .backgroundColor('#EDE0C4')

      if (this.hint.length > 0) {
        Text(this.hint)
          .fontSize(13)
          .fontColor('#9A8663')
          .width('100%')
          .padding({ left: 18, right: 18, top: 4, bottom: 4 });
      }

      // 阅读窗：整页排版都来自那一份 HTML
      Web({ src: this.src, controller: this.controller })
        .javaScriptAccess(true)
        .domStorageAccess(true)
        .fileAccess(true)
        .zoomAccess(false)
        .backgroundColor('#EDE0C4')
        .width('100%')
        .layoutWeight(1)
        .onPageEnd(() => {
          this.hint = '';
        });
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#EDE0C4')
  }
}
