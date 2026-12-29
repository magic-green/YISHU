import { promptAction, router } from '@kit.ArkUI';
import { bundleManager } from '@kit.AbilityKit';
import { AppConfig, DEFAULT_BASE_URL } from '../common/Config';
import { login, register, profile, ApiError, AccountInfo, ProfileResult } from '../common/Api';
import { LogDialog } from '../components/LogDialog';
import {
  BG_TINT, BG_CARD, TEXT_PRIMARY, TEXT_SECONDARY, TEXT_HINT, TEXT_ON_PRIMARY,
  WARM_PRIMARY, WARM_RED, SUCCESS, DIVIDER, CARD_STROKE, CARD_SHADOW, R_CARD_SM, R_CARD_LG, R_PILL,
} from '../common/Theme';

/** 登录态变了，首页三个 tab 都要重新拉数据。
 *  🔴 Tabs 里的页面是常驻的，aboutToAppear 一辈子只跑一次：
 *     从设置页登录完返回，「未登录」那条提示还挂在那儿，得杀掉进程才更新
 *     （2026-12-06 owner：「我登录完了，但是现在还是显示未登录」）。
 *     这里发一个时间戳，三个页面 @StorageLink + @Watch 跟着刷新。 */
function notifyLoginChanged(): void {
  AppStorage.setOrCreate('loginEpoch', Date.now());
}

@Component
export struct SettingsPage {
  @State username: string = '';
  @State password: string = '';
  @State displayName: string = '';
  @State baseUrl: string = DEFAULT_BASE_URL;
  @State loggedIn: boolean = false;
  @State showName: string = '';
  @State pairText: string = '';
  @State usageText: string = '';
  @State statusText: string = '';
  @State busy: boolean = false;
  @State bundleVersion: string = '';
  @State advancedOpen: boolean = false;

  private logController: CustomDialogController = new CustomDialogController({
    builder: LogDialog(),
    autoCancel: true,
    alignment: DialogAlignment.Center,
    customStyle: true,
  });

  aboutToAppear(): void {
    // 版本号直接读安装包，避免和 app.json5 对不上
    try {
      const info = bundleManager.getBundleInfoForSelfSync(
        bundleManager.BundleFlag.GET_BUNDLE_INFO_DEFAULT);
      this.bundleVersion = info.versionName;
    } catch (err) {
      this.bundleVersion = '';
    }
    this.baseUrl = AppConfig.getBaseUrl();
    this.username = AppConfig.getUsername();
    this.showName = AppConfig.getDisplayName();
    this.loggedIn = AppConfig.isLoggedIn();
    this.advancedOpen = !this.loggedIn;
    if (this.loggedIn) {
      this.refreshProfile();
    }
  }

  private toast(msg: string): void {
    promptAction.showToast({ message: msg, duration: 2500 });
  }

  private errText(err: Error): string {
    return err instanceof ApiError ? err.message : '操作失败，请重试';
  }

  private async refreshProfile(): Promise<void> {
    try {
      const p: ProfileResult = await profile();
      this.showName = p.app.user_name || AppConfig.getDisplayName();
      this.pairText = `账号 ${p.app.app_name} · 编号 ${p.app.pair_id}`;
      this.usageText = `已录 ${p.usage.recordings} 段 · ${p.usage.events} 件事 · ${p.usage.people} 个人`;
      this.statusText = p.llm_enabled ? '整理服务：在线' : '整理服务：未开启';
    } catch (err) {
      const e = err as Error;
      this.statusText = this.errText(e);
    }
  }

  private async doLogin(): Promise<void> {
    if (this.username.trim().length === 0 || this.password.length === 0) {
      this.toast('请输入账号和密码');
      return;
    }
    this.busy = true;
    try {
      await AppConfig.setBaseUrl(this.baseUrl);
      const acc: AccountInfo = await login(this.username.trim(), this.password);
      await AppConfig.saveSession(acc.token, acc.username, acc.display_name, acc.pair_id);
      this.loggedIn = true;
      this.showName = acc.display_name || acc.username;
      this.password = '';
      notifyLoginChanged();
      this.toast('登录成功');
      await this.refreshProfile();
    } catch (err) {
      const e = err as Error;
      this.toast(this.errText(e));
    } finally {
      this.busy = false;
    }
  }

  private async doRegister(): Promise<void> {
    if (this.username.trim().length === 0 || this.password.length === 0) {
      this.toast('请输入账号和密码');
      return;
    }
    this.busy = true;
    try {
      await AppConfig.setBaseUrl(this.baseUrl);
      const name = this.displayName.trim().length > 0 ? this.displayName.trim() : this.username.trim();
      const acc: AccountInfo = await register(this.username.trim(), this.password, name);
      await AppConfig.saveSession(acc.token, acc.username, acc.display_name, acc.pair_id);
      this.loggedIn = true;
      this.showName = acc.display_name || acc.username;
      this.password = '';
      notifyLoginChanged();
      this.toast('注册成功');
      await this.refreshProfile();
    } catch (err) {
      const e = err as Error;
      this.toast(this.errText(e));
    } finally {
      this.busy = false;
    }
  }

  private async doLogout(): Promise<void> {
    await AppConfig.clearSession();
    this.loggedIn = false;
    this.showName = '';
    this.pairText = '';
    this.usageText = '';
    this.statusText = '';
    notifyLoginChanged();
    this.toast('已退出');
  }

  build() {
    Scroll() {
      Column() {
        // ── 品牌区：印鉴 + 字标 + 副标题/slogan ──────────────────────
        Row() {
          Text('述')
            .fontSize(24).fontWeight(FontWeight.Bold).fontColor(TEXT_ON_PRIMARY)
            .width(48).height(48).textAlign(TextAlign.Center)
            .backgroundColor(WARM_PRIMARY).borderRadius(14)
          Column() {
            Text('忆述 YISHU')
              .fontSize(21).fontWeight(FontWeight.Bold).fontColor(TEXT_PRIMARY)
              .width('100%').textAlign(TextAlign.Start)
            Text('口述回忆录 · Spoken Memoirs')
              .fontSize(12).fontColor(TEXT_SECONDARY)
              .width('100%').textAlign(TextAlign.Start).margin({ top: 2 })
            Text('把一生，说出来。')
              .fontSize(12).fontColor(TEXT_HINT)
              .width('100%').textAlign(TextAlign.Start).margin({ top: 2 })
          }
          .layoutWeight(1).alignItems(HorizontalAlign.Start).margin({ left: 12 })
        }
        .width('100%').alignItems(VerticalAlign.Center)
        .margin({ top: 4, bottom: 16 })

        // ── 用户卡：88dp · 圆角 20 · bg_tint ────────────────────────
        Row() {
          Text(this.loggedIn ? this.showName.substring(0, 1) : '述')
            .fontSize(20).fontWeight(FontWeight.Bold).fontColor(TEXT_ON_PRIMARY)
            .width(52).height(52).textAlign(TextAlign.Center)
            .backgroundColor(WARM_PRIMARY).borderRadius(26)

          Column() {
            Text(this.loggedIn ? (this.showName || '我的回忆录') : '未登录')
              .fontSize(17).fontWeight(FontWeight.Bold).fontColor(TEXT_PRIMARY)
              .width('100%').textAlign(TextAlign.Start)
            Text(this.loggedIn ? (this.pairText || '已登录，录音会自动上传')
                : '仅本地录音；登录后才能上传和查看回忆')
              .fontSize(13).fontColor(TEXT_SECONDARY)
              .maxLines(2).textOverflow({ overflow: TextOverflow.Ellipsis })
              .width('100%').textAlign(TextAlign.Start).margin({ top: 4 })
            if (this.loggedIn && this.usageText.length > 0) {
              Text(this.usageText)
                .fontSize(12).fontColor(TEXT_HINT)
                .width('100%').textAlign(TextAlign.Start).margin({ top: 3 })
            }
          }
          .layoutWeight(1).alignItems(HorizontalAlign.Start).margin({ left: 14 })
        }
        .width('100%').padding({ left: 18, right: 18, top: 12, bottom: 12 })
        .constraintSize({ minHeight: 88 })
        .backgroundColor(BG_TINT).borderRadius(20)
        .alignItems(VerticalAlign.Center)

        // ── 未登录：登录 / 注册表单（登录后这块整体不出现）───────────
        if (!this.loggedIn) {
          this.loginView()
        }

        // ── 连接状态条：48dp · 圆角 14 ──────────────────────────────
        Row() {
          Text('●').fontSize(10).fontColor(this.statusColor())
          Text(this.statusLabel())
            .fontSize(14).fontColor(TEXT_PRIMARY).margin({ left: 8 })
          Blank()
          if (this.loggedIn) {
            Text('测试连接')
              .fontSize(13).fontColor(WARM_PRIMARY)
              .height(48).padding({ left: 10, right: 2 })
              .onClick(() => { this.refreshProfile(); })
          }
        }
        .width('100%').padding({ left: 16, right: 16 })
        .constraintSize({ minHeight: 48 })
        .backgroundColor(BG_CARD).borderRadius(14)
        .margin({ top: 14 })
        .alignItems(VerticalAlign.Center)

        // ── 数据与维护 ──────────────────────────────────────────────
        Text('数据与维护')
          .fontSize(13).fontWeight(FontWeight.Bold).fontColor(WARM_PRIMARY)
          .width('100%').textAlign(TextAlign.Start)
          .margin({ left: 2, top: 22, bottom: 8 })

        Row() {
          Text('数据同步 · 查看手机和电脑的差异')
            .fontSize(15).fontColor(TEXT_PRIMARY).layoutWeight(1)
          Text('›').fontSize(18).fontColor(TEXT_SECONDARY)
        }
        .width('100%').padding({ left: 16, right: 16 })
        .constraintSize({ minHeight: 52 })
        .backgroundColor(BG_CARD).borderRadius(14)
        .alignItems(VerticalAlign.Center)
        .onClick(() => { router.pushUrl({ url: 'pages/SyncPage' }); })

        Row() {
          Text('查看 / 导出运行日志')
            .fontSize(15).fontColor(TEXT_PRIMARY).layoutWeight(1)
          Text('›').fontSize(18).fontColor(TEXT_SECONDARY)
        }
        .width('100%').padding({ left: 16, right: 16 })
        .constraintSize({ minHeight: 52 })
        .backgroundColor(BG_CARD).borderRadius(14)
        .margin({ top: 8 })
        .alignItems(VerticalAlign.Center)
        .onClick(() => { this.logController.open(); })

        if (this.loggedIn) {
          Text('退出登录，换账号')
            .fontSize(15).fontColor(WARM_RED)
            .width('100%').textAlign(TextAlign.Center)
            .constraintSize({ minHeight: 48 })
            .margin({ top: 10 })
            .onClick(() => { this.doLogout(); })
        }

        // ── 高级设置：默认收起，避免普通用户误改服务器地址 ───────────
        Text(this.advancedOpen ? '高级设置 · 服务器与凭证  ▴' : '高级设置 · 服务器与凭证  ▾')
          .fontSize(14).fontColor(TEXT_SECONDARY)
          .width('100%').textAlign(TextAlign.Start)
          .padding({ left: 16, right: 16, top: 12, bottom: 12 })
          .constraintSize({ minHeight: 48 })
          .backgroundColor(BG_CARD).borderRadius(14)
          .margin({ top: 18 })
          .onClick(() => { this.advancedOpen = !this.advancedOpen; })

        if (this.advancedOpen) {
          Text('只有家里人需要改这里')
            .fontSize(12).fontColor(TEXT_HINT)
            .width('100%').textAlign(TextAlign.Start)
            .margin({ left: 2, top: 12, bottom: 6 })

          Column() {
            Text('服务器地址').fontSize(12).fontColor(TEXT_SECONDARY)
              .width('100%').textAlign(TextAlign.Start)
            TextInput({ text: this.baseUrl })
              .fontSize(15).fontColor(TEXT_PRIMARY)
              .placeholderColor(TEXT_HINT)
              .caretColor(WARM_PRIMARY)
              .backgroundColor(Color.Transparent)
              .borderRadius(0).padding({ left: 0, right: 0 })
              .height(32)
              .onChange((v: string) => { this.baseUrl = v; })
          }
          .width('100%').padding({ left: 16, right: 16, top: 10, bottom: 10 })
          .constraintSize({ minHeight: 58 })
          .backgroundColor(BG_CARD).borderRadius(14)
          .alignItems(HorizontalAlign.Start).justifyContent(FlexAlign.Center)

          Button('保存设置')
            .width('100%').height(52)
            .fontSize(16).fontWeight(FontWeight.Bold)
            .fontColor(TEXT_ON_PRIMARY).backgroundColor(WARM_PRIMARY)
            .borderRadius(26)
            .margin({ top: 14 })
            .enabled(!this.busy)
            .onClick(async () => {
              try {
                await AppConfig.setBaseUrl(this.baseUrl.trim());
                this.toast('已保存');
              } catch (err) {
                this.toast('保存失败，稍后再试');
              }
            })
        }

        // ── 版本号（12sp 元信息，直接读安装包，跟 app.json5 不会对不上）──
        Text(this.versionLine())
          .fontSize(12).fontColor(TEXT_HINT)
          .width('100%').textAlign(TextAlign.Center)
          .margin({ top: 26, bottom: 8 })
      }
      .width('100%')
      .alignItems(HorizontalAlign.Start)
      .padding({ left: 20, top: 16, right: 20, bottom: 36 })
    }
    .width('100%')
    .height('100%')
    .align(Alignment.Top)
    .scrollBar(BarState.Off)
    .edgeEffect(EdgeEffect.Spring)
    .backgroundColor(Color.Transparent)
  }

  @Builder
  loginView() {
    Column() {
      Text('忆述 Yishu')
        .fontSize(24).fontWeight(FontWeight.Bold).fontColor(WARM_PRIMARY)
        .width('100%').textAlign(TextAlign.Start)
      Text('口述回忆录 · Spoken Memoirs')
        .fontSize(13).fontColor(TEXT_SECONDARY)
        .width('100%').textAlign(TextAlign.Start)
        .margin({ top: 4 })
      Text('把一生，说出来。 · Your life, spoken.')
        .fontSize(12).fontColor(TEXT_HINT)
        .width('100%').textAlign(TextAlign.Start)
        .margin({ top: 4, bottom: 14 })
      Text('登录忆述')
        .fontSize(16).fontWeight(FontWeight.Bold).fontColor(TEXT_PRIMARY)
        .width('100%').textAlign(TextAlign.Start)

      // 🔴 每个输入框都要显式给 fontColor / placeholderColor：
      //    ArkUI 的输入框默认色跟着系统主题走，深色模式下是白字，
      //    压在本页 #F2E6CB 浅米底上直接看不见（owner：「登录界面还是浅底白字」）。
      TextInput({ placeholder: '账号' })
        .fontSize(15).height(46).margin({ top: 14 })
        .fontColor(TEXT_PRIMARY)
        .placeholderColor(TEXT_HINT)
        .caretColor(WARM_PRIMARY)
        .backgroundColor(BG_TINT)
        .borderRadius(R_CARD_SM)
        .padding({ left: 14, right: 14 })
        .onChange((v: string) => { this.username = v; })

      TextInput({ placeholder: '密码' })
        .fontSize(15).height(46).margin({ top: 10 })
        .type(InputType.Password)
        .fontColor(TEXT_PRIMARY)
        .placeholderColor(TEXT_HINT)
        .caretColor(WARM_PRIMARY)
        .backgroundColor(BG_TINT)
        .borderRadius(R_CARD_SM)
        .padding({ left: 14, right: 14 })
        .onChange((v: string) => { this.password = v; })

      TextInput({ placeholder: '昵称（注册时用，可留空）' })
        .fontSize(15).height(46).margin({ top: 10 })
        .fontColor(TEXT_PRIMARY)
        .placeholderColor(TEXT_HINT)
        .caretColor(WARM_PRIMARY)
        .backgroundColor(BG_TINT)
        .borderRadius(R_CARD_SM)
        .padding({ left: 14, right: 14 })
        .onChange((v: string) => { this.displayName = v; })

      Row() {
        Button('登录')
          .layoutWeight(1).height(46).fontSize(16)
          .fontColor(TEXT_ON_PRIMARY).backgroundColor(WARM_PRIMARY)
          .borderRadius(R_PILL + 11)
          .enabled(!this.busy)
          .onClick(() => { this.doLogin(); })
        Blank().width(12)
        Button('注册')
          .layoutWeight(1).height(46).fontSize(16)
          .fontColor(WARM_PRIMARY).backgroundColor(BG_TINT)
          .borderRadius(R_PILL + 11)
          .border({ width: 1, color: DIVIDER })
          .enabled(!this.busy)
          .onClick(() => { this.doRegister(); })
      }
      .width('100%').margin({ top: 16 })
    }
    .width('100%')
    .padding(18)
    .backgroundColor(BG_CARD)
    .borderRadius(R_CARD_LG)
    .border({ width: 1, color: CARD_STROKE })
    .shadow({ radius: 8, color: CARD_SHADOW, offsetX: 0, offsetY: 2 })
    .margin({ top: 14 })
    .alignItems(HorizontalAlign.Start)
  }

  private statusColor(): string {
    if (!this.loggedIn) {
      return TEXT_HINT;
    }
    return this.statusText.indexOf('失败') >= 0 ? WARM_RED : SUCCESS;
  }

  private statusLabel(): string {
    if (!this.loggedIn) {
      return '未登录 · 只能本机录音';
    }
    const s = this.statusText;
    if (s.length === 0) {
      return '服务已连接  ·  上传正常';
    }
    return s;
  }

  private versionLine(): string {
    const v = this.bundleVersion.length > 0 ? this.bundleVersion : '—';
    return `忆述 YISHU v${v} · 鸿蒙版`;
  }
}
