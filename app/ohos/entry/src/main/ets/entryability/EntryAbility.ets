import { AbilityConstant, ConfigurationConstant, UIAbility, Want } from '@kit.AbilityKit';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { window } from '@kit.ArkUI';
import { connection } from '@kit.NetworkKit';
import { AppConfig } from '../common/Config';
import { DraftStore, Draft } from '../common/DraftStore';
import { LocalCache } from '../common/LocalCache';
import { uploadDraft, UploadResult } from '../common/Uploader';

const DOMAIN = 0x0000;

export default class EntryAbility extends UIAbility {
  // 🔴 启动自检：`onCreate` 是**同步回调**，框架不会 await 它返回的 Promise。
  //    早先把它写成 `async onCreate` 直接 await AppConfig.init()，于是
  //    onWindowStageCreate → loadContent → 页面 aboutToAppear 先跑完，
  //    此时 token 还是空串、DraftStore 的 dir 还是空串 ——
  //    首页整页 0：本机录音 0 段（草稿明明在手机上）、电脑上的录音空、
  //    「已记录 0 段 · 0 件事」，而且不会自动重试（2026-12-08 owner 升级后反馈）。
  //    正确做法：把初始化做成一个 Promise 存起来，等它落地再 loadContent。
  private boot: Promise<void> | null = null;
  private netConn: connection.NetConnection | null = null;
  private flushingUploads: boolean = false;

  onCreate(want: Want, launchParam: AbilityConstant.LaunchParam): void {
    // 🔴 锁浅色（2026-12-06）：本 APP 只有一套「米黄羊皮纸」浅色皮肤，
    //    resources/dark 里只有 start_window_background 一项，等于没有深色主题。
    //    早先写 COLOR_MODE_NOT_SET（跟随系统），系统一开深色，ArkUI 的 TextInput /
    //    TextArea 默认字色和 placeholder 就变成白色，压在 #F2E6CB 浅米底上
    //    ——「登录界面浅底白字」就是这么来的（owner 反馈）。
    //    真要支持深色，得先补一套 dark/element/color.json，再把 Theme.ets 改成读资源；
    //    在那之前锁浅色，至少不会出现读不了的字。
    this.context.getApplicationContext().setColorMode(ConfigurationConstant.ColorMode.COLOR_MODE_LIGHT);
    // 先把初始化挂起来，等 onWindowStageCreate 再决定什么时候铺页面
    this.boot = this.bootstrap();
    this.registerNetworkAutoUpload();
    hilog.info(DOMAIN, 'testTag', '%{public}s', 'Ability onCreate');
  }

  /**
   * 真正的启动初始化：凭证 → 草稿目录 → 断网缓存。
   * 三件事都落地以后写一个 `cfgEpoch` 时间戳，页面收到就知道「配置可用了」可以重刷。
   */
  private async bootstrap(): Promise<void> {
    try {
      // 🔴 必须先加载配置（token/baseUrl），否则设置页和所有接口读到空凭证
      await AppConfig.init(this.context);
    } catch (err) {
      hilog.error(DOMAIN, 'testTag', 'AppConfig.init fail: %{public}s', JSON.stringify(err));
    }
    DraftStore.init(this.context.filesDir);
    LocalCache.init(this.context.filesDir);
    AppStorage.setOrCreate<number>('cfgEpoch', Date.now());
    // 启动时若有上次离线留下的待传草稿，自动补传一遍
    this.flushPendingUploads();
  }

  /**
   * 弱网/离线队列增强（2026-12-20）：网络恢复/回到前台时自动补传本机未上传草稿。
   * 每次只传一段，失败即停，等下一次网络事件或手动再试。
   */
  private registerNetworkAutoUpload(): void {
    try {
      const conn = connection.createNetConnection();
      this.netConn = conn;
      conn.register((err) => {
        if (err) {
          hilog.warn(DOMAIN, 'testTag', 'registerNetConnection fail %{public}s', JSON.stringify(err));
        }
      });
      conn.on('netAvailable', () => {
        this.flushPendingUploads();
      });
    } catch (err) {
      hilog.warn(DOMAIN, 'testTag', 'network listener init fail %{public}s', JSON.stringify(err));
    }
  }

  private async flushPendingUploads(): Promise<void> {
    if (this.flushingUploads || !AppConfig.isReady() || !AppConfig.isLoggedIn()) {
      return;
    }
    this.flushingUploads = true;
    try {
      const drafts: Draft[] = DraftStore.list();
      for (const d of drafts) {
        const uploaded = await DraftStore.isUploaded(d.id, this.context);
        if (uploaded) {
          continue;
        }
        try {
          const res: UploadResult = await uploadDraft(d.id, d.wavPath, d.recordedAt, d.durationMs);
          if (res.ok) {
            await DraftStore.markUploaded(d.id, this.context);
            hilog.info(DOMAIN, 'testTag', 'auto upload ok %{public}s', d.id);
          } else {
            break;   // 网络不好先停，等下次网络/前台恢复
          }
        } catch (err) {
          break;
        }
      }
    } catch (err) {
      hilog.warn(DOMAIN, 'testTag', 'auto upload fail %{public}s', JSON.stringify(err));
    } finally {
      this.flushingUploads = false;
    }
  }

  onDestroy(): void {
    hilog.info(DOMAIN, 'testTag', '%{public}s', 'Ability onDestroy');
  }

  onWindowStageCreate(windowStage: window.WindowStage): void {
    // Main window is created, set main page for this ability
    hilog.info(DOMAIN, 'testTag', '%{public}s', 'Ability onWindowStageCreate');

    const load = (): void => {
      windowStage.loadContent('pages/Index', (err) => {
        if (err.code) {
          hilog.error(DOMAIN, 'testTag', 'Failed to load the content. Cause: %{public}s', JSON.stringify(err));
          return;
        }
        hilog.info(DOMAIN, 'testTag', 'Succeeded in loading the content.');
      });
    };
    // 🔴 页面必须等初始化落地再铺：抢在前面铺出来就是整页 0，且没有第二次机会。
    //    失败也要铺：宁可让用户看到「连不上」，也不能白屏卡在启动页。
    const p = this.boot;
    if (p !== null) {
      p.then(load).catch(load);
    } else {
      load();
    }
  }

  onWindowStageDestroy(): void {
    // Main window is destroyed, release UI related resources
    hilog.info(DOMAIN, 'testTag', '%{public}s', 'Ability onWindowStageDestroy');
  }

  onForeground(): void {
    // Ability has brought to foreground
    hilog.info(DOMAIN, 'testTag', '%{public}s', 'Ability onForeground');
    this.flushPendingUploads();
  }

  onBackground(): void {
    // Ability has back to background
    hilog.info(DOMAIN, 'testTag', '%{public}s', 'Ability onBackground');
  }
}