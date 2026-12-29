# 更新日志 · 忆述 YISHU

本项目采用 [语义化版本](https://semver.org/lang/zh-CN/)（MAJOR.MINOR.PATCH）。版本号唯一事实源为 `app/version.json`。

## v1.0.0（2026-12-29）· 首发开源版

首个独立开源提交，只保留忆述内核，完成全量脱敏清洗，MIT 许可证。

发布由以下 **4 个部分**组成，均在同一仓库、同一版本 v1.0.0 下：

1. **后端服务（FastAPI）** — `main.py`、`core/`、`capabilities/`、`modules/ai/`、`modules/admin/router.py`
   - 录音上传（边录边传 / 断点续传 / 整段兜底）、后台转写队列、事件抽取与反幻觉校验、人物/时间线/图谱、分章成书、章节冻结、PDF 与 A4 双页 A5 印刷版导出、采访模式与记者语音。
2. **网页工作台** — `web/templates/memoir.html`、`web/static/favicon.svg`
   - 时间线 / 人物 / 事件 / 结构编排 / 排版导出 / 印刷版一键生成，含 PIPE_GUIDE 自检。
3. **Android App（Kotlin）** — `app/app/`
   - 包名 `com.yishu.memoir`，录音、上传、记忆浏览、图谱、阅读器、设置，默认服务地址为占位符。
4. **HarmonyOS App（ArkTS）** — `app/ohos/`
   - 包名 `com.yishu.memoir`，与 Android 端功能对等。

配套文档与配置：`README.md`、`OPEN_SOURCE_CLEANUP.md`、`app/README.md`、`.env.example`、`requirements*.txt`、`LICENSE`。

### 安全与隐私
- 仓库不含任何真实用户数据、录音、书稿、域名、账号、密钥或内部业务模块。
- 口述原文默认不发送云端模型（`MEMOIR_LLM_ENABLED=0`）。

详见 [OPEN_SOURCE_CLEANUP.md](OPEN_SOURCE_CLEANUP.md)。
