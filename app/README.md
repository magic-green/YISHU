# 忆述 YISHU · 手机端 App

Android（Kotlin）与 HarmonyOS（ArkTS）双端应用，功能对等：录音、上传、记忆浏览、图谱、人物、时间线、回忆录阅读、结构设计、设置。

## 目录

```
app/
├── app/                Android 工程（Gradle）
│   ├── build.gradle
│   └── src/main/java/com/yishu/memoir/
├── ohos/               HarmonyOS 工程（DevEco Studio / hvigor）
│   ├── AppScope/
│   └── entry/src/main/ets/
├── version.json        双端版本号事实源
└── gradlew.bat
```

## 配置服务器地址

默认地址是占位符 `https://your-server.example.com`。

- 方式一：修改 `app/app/build.gradle` 里的
  `buildConfigField "String", "MEMOIR_BASE_URL", "\"https://your-server.example.com\""`
- 方式二：编译后在 APP 登录页 / 设置页直接填写服务器地址（如 `http://your-server:8001` 或你自己的 HTTPS 域名）。

`MEMOIR_PAIR_ID` 默认 `1`，与后端 `MEMOIR_OWNER_PAIR` 对应；使用多账号时以登录后服务端下发的凭证为准。

## 构建 Android

环境：JDK 17、Android SDK（compileSdk 34）。

```bash
cd app
./gradlew assembleDebug        # Windows: gradlew.bat assembleDebug
```

产物：`app/build/outputs/apk/debug/`。

正式签名通过环境变量 `MEMOIR_KEYSTORE_PROPS` 指向一个 properties 文件（包含 `storeFile`、`storePassword`、`keyAlias`、`keyPassword`）。仓库不包含任何签名密钥；未提供时 release 会退回 debug 签名，仅供本地调试。

## 构建 HarmonyOS

1. 用 DevEco Studio 打开 `app/ohos`。
2. 在 `AppScope/app.json5` 中确认 `bundleName` 为 `com.yishu.memoir`。
3. 配置你自己的签名证书后执行 `hvigorw assembleHap`，或直接在 DevEco Studio 中运行到真机/模拟器。

鸿蒙 `versionCode` 约定为 Android 版本的 10000 倍（`versionCode * 10000`）。

## 版本号

双端版本号以 `version.json` 为准：`versionName` 三段式 `MAJOR.MINOR.PATCH`，`versionCode` 每次发版 +1。修改后同步 `app/app/build.gradle` 与 `app/ohos/AppScope/app.json5`。

## 隐私

录音文件先保存在手机本地，登录后上传到你自己的服务器；APP 不内置任何第三方统计或广告 SDK。
