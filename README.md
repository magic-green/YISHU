# 忆述 YISHU · Spoken Memoirs

把长辈的口述录音，整理成一本可以打印、可以留下来的人生回忆录。

**忆述**是一个本地优先的个人口述史工具：手机录音 → 电脑转写 → 事实抽取 → 时间线 / 人物图谱 → 分章成书 → A4 双页 A5 印刷版 PDF。

本仓库是忆述的独立开源版本（MIT），包含完整后端、网页工作台与 Android / HarmonyOS 双端 App，**不含任何个人数据、真实账号、域名或密钥**。

---

## 能做什么

- **录音**：Android / HarmonyOS APP 录音，停顿自动分段、边录边传、断点续传、弱网重试；锁屏/切后台持续录音。
- **转写**：服务端后台队列串行转写（本地 Whisper / 云端 ASR 可配），上传秒回。
- **抽取**：从口述稿中抽取事件、人物、地点、时间，做反幻觉校验，人工确认后才入库。
- **整理**：时间线、人物关系图谱、主题分类、事件合并、术语纠错、名词统一。
- **成书**：按章 → 话题 → 节三层结构组织，逐节成文，可手工编辑、章节冻结。
- **排版导出**：网页工作台实时调版式，导出 PDF；支持 **A4 双页 A5 印刷版**（双面短边翻转、中线裁切、奇偶页镜像装订边、自定义拼版页序）。
- **阅读**：手机端离线缓存、书稿阅读、字号/字体设置、段落大纲跳转。

---

## 目录结构

```
yishu/
├── main.py                 FastAPI 入口（/memoir、/api/ai/memoir/*、/static）
├── core/                   配置、数据库、日志、ORM 模型
├── capabilities/           LLM 路由（多平台故障转移）与 ASR 适配
├── modules/
│   ├── ai/memoir/          忆述内核：上传/转写/抽取/图谱/成书/排版
│   ├── ai/router_memoir*.py  HTTP 接口
│   └── admin/router.py     管理端 JWT
├── web/
│   ├── templates/memoir.html  网页工作台
│   └── static/             静态资源
├── scripts/                自检与辅助脚本
└── app/                    手机端
    ├── app/                Android（Kotlin）
    └── ohos/               HarmonyOS（ArkTS）
```

---

## 快速开始（后端 + 网页工作台）

环境要求：Python 3.11+。

```bash
cd yishu
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env        # 按需填写模型 API Key 与服务密钥
uvicorn main:app --host 127.0.0.1 --port 8001
```

打开 <http://127.0.0.1:8001/memoir> 进入网页工作台。

首次启动会自动在 `data/yishu.db` 创建数据库。默认只有主用户（`MEMOIR_OWNER_PAIR=1`）可以通过网页直接访问；其他账号需通过 APP 登录取得凭证后访问自己的数据。

### 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DATABASE_URL` | `sqlite+aiosqlite:///data/yishu.db` | 数据库连接（默认 SQLite） |
| `SECRET_KEY` | 占位值 | 管理端 JWT 签名密钥，**部署时务必修改** |
| `LLM_API_BASE` | `https://api.deepseek.com/v1` | OpenAI 兼容模型端点 |
| `LLM_API_KEY` | 空 | 模型 API Key |
| `LLM_MODEL` | `deepseek-chat` | 默认模型 |
| `MEMOIR_LLM_API_BASE` / `_KEY` / `_MODEL` | 空（复用上面的配置） | 忆述成文/抽取专用模型 |
| `MEMOIR_LLM_ENABLED` | `0` | 设为 `1` 才允许把口述原文送模型 |
| `MEMOIR_LLM_PLATFORM` | `deepseek` | 主平台 id |
| `MEMOIR_OWNER_PAIR` | `1` | 网页工作台默认归属的用户 pair |
| `MEMOIR_BIRTH_YEAR` | `1980` | 时间推断的出生年锚点 |
| `DASHSCOPE_API_KEY` | 空 | 可选，阿里百炼 ASR / 兜底 LLM |
| `ZHIPU_API_KEY` | 空 | 可选，智谱兜底 LLM |

> 口述原文默认**不发送给云端模型**（`MEMOIR_LLM_ENABLED=0`）。开启前请自行确认隐私与合规要求。

### 本地 ASR（可选）

默认使用云端 ASR（需配置 `DASHSCOPE_API_KEY`）；也可以安装本地 Whisper：

```bash
pip install -r requirements-asr.txt
```

---

## 手机端 App

见 [app/README.md](app/README.md)。

- 包名：`com.yishu.memoir`（Android）/ `bundleName: com.yishu.memoir`（HarmonyOS）
- 默认服务地址是占位符 `https://your-server.example.com`，可在 `app/app/build.gradle` 的 `MEMOIR_BASE_URL` 修改，或直接在 APP 登录页 / 设置页填写。
- 需要先在后端注册账号，APP 用同一服务器地址登录后即可录音、同步。

---

## 数据与隐私

- 所有业务数据保存在你自己的服务器上（默认 `data/yishu.db` 与 `data/agent_workspace/`）。
- 本仓库**不包含**任何真实用户数据、录音、书稿、头像、声纹、域名、账号、密钥。
- 详见 [OPEN_SOURCE_CLEANUP.md](OPEN_SOURCE_CLEANUP.md)。

---

## 许可证

[MIT](LICENSE)
