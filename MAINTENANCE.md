# bili-srt 维护文档

> 用途：告诉未来的你 / 模型——这个仓库怎么跑、怎么改、怎么发布。发布 / 改代码时同步更新本文件。

## 项目概览与目标

bili-srt 是本地 B 站字幕批量下载工具：解析视频分集与字幕轨道，支持扫码登录和未登录兜底，把选中字幕导出为 SRT。**边界**：仅支持普通投稿视频（`/video/BV...` 或 `av`），不支持番剧、课程、直播等特殊页面；不下载 UP 主合集里的其他视频；不做语音识别，只下载 B 站当前向账号提供的字幕。

## 维护状态

个人维护项目，按需更新，PR 欢迎但不保证及时。单程序仓库：核心逻辑集中于 `bili.py`，改动前先看下方代码地图定位。

## 构建 / 运行 / 测试

- **运行**：Windows 双击 `run.bat`，或 `python -m pip install -r requirements.txt` 后 `python app.py`（参数见 README）。
- **测试**：`python -m unittest discover -s tests -v`（当前基线 37 项通过；2026-12-19 实测；未安装 Node.js 时 RSA-OAEP 测试自动跳过）。
- **构建**：无打包步骤，源码直接运行；发布走 GitHub Release 的源码归档或自行 `git archive`。

## 目录结构 / 代码地图

| 路径 | 职责 |
|---|---|
| `app.py` | 本地 HTTP 服务、任务管理、路由、CLI 参数解析入口 |
| `bili.py` | B 站客户端：视频解析、WBI 签名、扫码登录、Cookie 刷新、字幕发现/归属校验、Protobuf 解码、SRT 转换 |
| `web/index.html` | 浏览器界面 |
| `tests/test_bili.py` | unittest 测试（WBI、归属校验、Protobuf、SRT、登录与会话） |
| `run.bat` | Windows 启动脚本，首次运行自动安装 `segno` |
| `requirements.txt` | 运行依赖（仅 `segno`） |
| `THIRD_PARTY_NOTICES.md` | 第三方许可与协议参考声明 |
| `data/`、`downloads/` | 运行时数据与输出（gitignore，不入库） |

## 发布流程（对齐 improve skill）

1. 改版本号：当前版本出现在 `README.md`、`README.zh-CN.md`（标题、version 徽章与变更日志）、本文件以及 `app.py` 的 `Handler.server_version`（HTTP `Server` 头，当前 `bili-srt/1.0.0`）；必须同时 `grep 'vX.Y.Z'` 与 `grep 'X.Y.Z'`（徽章与 `server_version` 无 v 前缀）全改并复查零残留。没有独立的版本文件。
2. 在 `README.md` / `README.zh-CN.md` 的变更日志顶部加新版本段，两版同轮同步。
3. 发布前检查：旧版本号零残留；本机个性化信息（用户名 / 绝对路径 / 代理端口 / token）零残留；`data/`、`downloads/` 不入库；`THIRD_PARTY_NOTICES.md` 与实际借用的代码保持一致。
4. 跑完整测试：`python -m unittest discover -s tests -v`。
5. 提交（Conventional Commits）→ 创建 annotated tag `v{版本号}` → push 分支与 tag → `gh release create v{版本号} --title v{版本号} --notes-file <notes>`。
6. 更新仓库 topics/description，并用 `gh release view` 回读核对。

## 提交规范

Conventional Commits 轻量 5 前缀：`feat` / `fix` / `docs` / `refactor` / `chore`。不重写已推送历史，不强推。

## 版本纪律

semver：破坏性→x+1、新功能→y+1、修 bug→z+1。当前版本 `v1.0.0`；已发布 tag：`v1.0.0`。标签订阅必须与 README 标题/徽章版本一致，禁止滞后。发布产物为源码分支与 tag；如需分发压缩包，用 `git archive` 并核对清单。

## 本仓库特有坑 / 注意

- `data/session.json` 保存 B 站登录 Cookie 与 `refresh_token`，绝不能提交；`.gitignore` 已排除 `data/`、`downloads/`、`.env`、`.commandcode/`。
- 字幕 URL 必须做归属校验（aid + cid），不要为了“多拿字幕”放宽校验；损坏的轨道应跳过而非崩溃。
- `segno` 只用于渲染登录二维码；核心逻辑保持 Python 标准库依赖，避免引入新依赖。
- 测试依赖 Node.js 的 RSA-OAEP 项在缺少 Node 时跳过，属于预期行为，不要把它当失败或改成强制失败。
- 两份 README 必须同轮改、章节数一致（`grep -c '^## '` 相等）；语言切换条保持当前语言加粗无链接。
- `.gitattributes` 固定 LF；避免 CRLF 警告和跨机 diff 噪音。
