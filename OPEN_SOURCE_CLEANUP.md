# 开源清洗报告

本文档记录「忆述 YISHU」独立开源版相对内部版本的清洗口径与结果。本仓库从零建立为**单一初始提交**，不含任何内部仓库历史。

## 1. 保留范围（只留忆述内核）

| 部分 | 内容 |
| --- | --- |
| 后端服务 | `main.py`、`core/`、`capabilities/`、`modules/ai/memoir/`、`modules/ai/router_memoir*.py`、`modules/admin/router.py` |
| 网页工作台 | `web/templates/memoir.html`、`web/static/favicon.svg` |
| 手机端 App | `app/app/`（Android Kotlin）、`app/ohos/`（HarmonyOS ArkTS） |
| 文档与配置 | `README.md`、`LICENSE`、`app/README.md`、`.env.example`、`.gitignore`、`requirements*.txt`、本文件 |

剥离的个人/内部业务：Jarvis、小智、二郎神、德语学习、月英财务、生图、公网控制中心、服务总览与台账等。依赖闭包由后端与路由入口经 AST 导入分析得出，仅保留实际被引用的内核模块。

## 2. 删除的内容

- 个人一次性脚本（`_apply_assign.py`、`_fill_dropped.py`、`_flow_test.py`、`_ingest_md.py`、`_repair_terms.py`、`_settle_env.py`、`env.py` 等）。
- 个人 ASR 适配（Vosk 德语模型相关）与硬编码模型/密钥配置。
- 所有运行数据、数据库、录音、书稿、缓存、日志、签名密钥、构建产物（由 `.gitignore` 排除，仓库仅保留 `data/.gitkeep`）。

## 3. 替换规则

| 类别 | 处理方式 |
| --- | --- |
| 真实姓名 / 昵称 / 称呼样例 | 统一泛化为「佚名」「您」「长辈」「示例」等中性表述 |
| 出生年 / 年代锚点 | 改为可配置 `MEMOIR_BIRTH_YEAR=1980`，文案去年代 |
| 个人域名 / 内网 IP / 本机路径 | 服务地址改占位 `https://your-server.example.com`，路径改相对路径 |
| 邮箱 / 手机号 / 上传凭证 | 全部清除，凭证由运行时生成 |
| 硬编码 API Key / 密钥 | 全部改为环境变量，`.env.example` 仅给占位值 |
| 默认书名 / 作者 | `我的回忆录` / `佚名` |
| 默认主用户 | `MEMOIR_OWNER_PAIR=1`、`pair_id` 默认 `1` |
| App 包名 | `com.jsaiworld.memoir` → `com.yishu.memoir`（鸿蒙 `bundleName` 同步） |
| 产品名 | 内部别名统一为「忆述 YISHU」 |

## 4. 扫描口径与结果

对仓库全部文本源码（排除构建产物、二进制、字体、图片与 `.git`）做关键词全量扫描，覆盖：真实姓名、地名、个人域名、内网 IP、本机路径、旧包名、旧产品别名、个人年份等。

- 最终结果：**0 命中（CLEAN）**。
- 语法自检：`py_compile` 通过；`scripts/memoir_guide_check.py` 通过（PIPE_GUIDE 与网页按钮说明同步）。
- 后端启动自检：`/health`、`/memoir`、`/static/favicon.svg`、`/api/ai/memoir/timeline`、`/api/ai/memoir/book/structure`、`/api/ai/memoir/print/options` 均正常；未授权访问返回 401。
- Android 构建自检：`YISHU-v1.0.0-debug.apk` 构建成功（debug 包名 `com.yishu.memoir.debug`）。

## 5. 隐私说明

- 口述原文默认不发送云端模型（`MEMOIR_LLM_ENABLED=0`），所有业务数据保存在部署者自己的服务器。
- 本仓库不含任何真实用户数据、录音、书稿、头像、声纹、域名、账号或密钥。
