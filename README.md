# B 站字幕批量下载

一个轻量的本地 Python 工具：粘贴一个 B 站视频链接，自动解析该视频下的所有分集，勾选需要的分集和语言，批量下载字幕并保存为 SRT 文件。

## 功能

- **自动解析全部分集**：支持 `https://www.bilibili.com/video/BV.../?p=2` 这类多 P 视频链接，也支持直接输入 BV 号、`av` 号、`b23.tv` 短链。
- **批量选择**：列出所有分集及可用的字幕语言，支持全选、清空、只选当前集、逐集勾选。
- **语言筛选**：中文字幕（推荐）、中文字幕 + 英文、全部语言。
- **扫码登录**：使用 B 站手机 App 扫码，登录状态持久化到本机 `data/session.json`；按需自动刷新 Cookie；右上角可随时退出登录。
- **免登录兜底**：未登录时通过 B 站 `dm/view` 匿名通道获取已生成的 AI 字幕（例如示例视频的 21 个分集都有 `ai-zh`）。
- **多策略容错**：登录态优先走 WBI 签名的 `player/wbi/v2`，失败或为空时降级到 `dm-view`、`web-view`，并对字幕 URL 做归属校验，避免拿到其他分 P / 其他视频的字幕。
- **本地 Web 界面**：浏览器里操作，任务进度实时更新，完成后可一键打开输出文件夹。

## 快速开始

要求：Python 3.10+（Windows / macOS / Linux）。

### Windows（推荐）

双击运行：

```bat
run.bat
```

脚本会在首次运行时自动安装唯一的依赖 `segno`，然后启动服务并自动打开浏览器。

### 手动启动

```bash
python -m pip install -r requirements.txt
python app.py
```

默认地址：<http://127.0.0.1:8765>（仅本机可访问；端口被占用时会自动尝试后续端口）。

可选参数：

```bash
python app.py --port 9000 --no-browser
python app.py --download-dir D:/subtitles --data-dir D:/bili-session
```

## 使用步骤

1. 打开页面，粘贴视频链接，例如：
   `https://www.bilibili.com/video/BV1CBfiYfEnN/?p=2`
2. 点击 **解析分集**，页面会列出这个视频下的所有分 P 和每个分集检测到的字幕语言。
3. 勾选需要的分集（默认全选），选择语言筛选。
4. 点击 **下载选中（N）**，等待任务完成。
5. 字幕保存在 `downloads/<视频标题>_<BV>/` 目录下，文件名形如：
   `P02_02 半导体二极管_ai-zh.srt`
   点击任务底部的 **打开输出文件夹** 可以直接打开该目录。

## 登录与退出

- 点击右上角 **扫码登录**，用哔哩哔哩 App 扫描弹窗中的二维码并在手机上确认。
- 登录成功后 Cookie 与 `refresh_token` 会写入 `data/session.json`，下次启动自动复用；程序会按需调用 B 站刷新接口续期（失败时保留当前会话）。
- 点击右上角 **退出登录**：会调用 B 站 `passport.bilibili.com/login/exit/v2` 注销服务端会话，并删除本机会话文件。
- 未登录时部分视频仍可下载 AI 字幕；登录后能获取人工 CC、更多语言以及登录用户可见的字幕，成功率更高。

## 输出说明

- 格式：SRT（UTF-8，无 BOM）。
- 每个分集、每条命中的字幕轨道各保存一个文件；时间会排序并去除连续重复项。
- 同一分集存在多条同语言字幕时会自动追加 `_2`、`_3` 后缀。
- 文件名会过滤 Windows 不允许的字符并限制长度。
- 重复下载会覆盖同名文件。

## 工作方式

```
视频链接 / BV 号
    ↓  x/web-interface/view（解析 aid、所有 pages[].cid）
字幕轨道发现（每个选中的分集）
    ├─ 1. signed-wbi   /x/player/wbi/v2    需要登录；WBI 签名，遇 -352/-403/412 刷新密钥重试一次
    ├─ 2. dm-view      /x/v2/dm/view         匿名可用；对 ai-zh 字幕 URL 校验 aid+cid 归属
    └─ 3. web-view     /x/v2/subtitle/web/view  登录后兜底；最小 Protobuf 解码
    ↓
按语言筛选 → 下载字幕 JSON → 排序 / 去重 → 写入 SRT
```

核心代码在 `bili.py`，本地服务与路由在 `app.py`，界面在 `web/index.html`。核心逻辑只依赖 Python 标准库；`segno` 仅用于把扫码登录 URL 渲染成 SVG 二维码。

## 复用与致谢

本项目的协议实现参考并移植了以下开源项目（详见 [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)）：

- [ymt200120/bili-subtitle](https://github.com/ymt200120/bili-subtitle)（MIT）：`dm-view` 匿名通道、字幕归属校验、Protobuf 解码、WBI 重试策略。
- [lululu811/bilibili-subtitle-downloader](https://github.com/lululu811/bilibili-subtitle-downloader)：WBI 签名、SRT 转换、API fallback 思路。
- [WittF/bilibili-qr-login](https://github.com/WittF/bilibili-qr-login) / [Tsuk1ko/bilibili-qr-login](https://github.com/Tsuk1ko/bilibili-qr-login)（MIT）：扫码登录流程与 buvid 获取。
- bilibili-API-collect 镜像与协议笔记：WBI、Cookie 刷新、退出登录、字幕接口字段说明。

## 局限

- 仅支持普通投稿视频（`/video/BV...` 或 `av`），不支持番剧、课程、直播等特殊页面。
- “所有分集”指当前视频投稿下的所有分 P；不会把所属 UP 主合集（`ugc_season`）里的其他视频混进来。
- 只下载 B 站当前向该账号提供的字幕；如果视频本身没有 CC / AI 字幕，工具不会进行语音识别。
- B 站接口可能随时调整；如遇风控（HTTP 412 / code -352），请稍后重试或扫码登录后再试。
- 仅用于个人下载自己有权访问的字幕，请遵守 B 站用户协议并尊重 UP 主权益。

## 测试

```bash
python -m unittest discover -s tests -v
```

测试覆盖 WBI 签名向量、字幕 URL 归属校验、Protobuf 解码、SRT 转换、Cookie 解析与持久化、语言筛选、文件名清洗，以及使用 Node.js 私钥验证 RSA-OAEP 加密实现（未安装 Node 时自动跳过该项）。
