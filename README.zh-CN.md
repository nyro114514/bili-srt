# bili-srt v1.0.0

[**English**](./README.md) | **简体中文**

![Version](https://img.shields.io/badge/version-1.0.0-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)

## 项目定位

bili-srt 是一个轻量的本地 Python 工具：粘贴 B 站视频链接，自动解析该视频下的全部分集并列出可用字幕语言，勾选后批量下载字幕并保存为 SRT 文件。它面向想个人归档字幕、又不想逐集手动查看的用户。本地浏览器界面负责操作，多种字幕发现策略在未登录时也能兜底。

| 痛点 | 解决方案 |
|---|---|
| 多 P 视频字幕分散在各分集 | 解析全部分集并列出每集字幕轨道 |
| 未登录也想拿 AI 字幕 | `dm/view` 匿名通道兜底 + 登录态策略 |
| 字幕文件格式不统一 | 排序、去重后输出 UTF-8 SRT |

## 功能

- **自动解析全部分集** — 支持 `https://www.bilibili.com/video/BV.../?p=2` 这类多 P 链接，也支持 BV 号、`av` 号、`b23.tv` 短链。
- **批量选择** — 列出所有分集及可用字幕语言；支持全选、清空、只选当前集、逐集勾选。
- **语言筛选** — 中文字幕（推荐）、中文字幕 + 英文、全部语言。
- **扫码登录** — 用 B 站手机 App 扫码；登录态持久化到 `data/session.json`，按需刷新 Cookie，右上角可随时退出登录。
- **免登录兜底** — 未登录时通过 `dm/view` 匿名通道获取已生成的 AI 字幕（如 `ai-zh`）。
- **多策略容错** — 登录态优先走 WBI 签名的 `player/wbi/v2`，失败或为空时降级到 `dm-view`、`web-view`；对 `dm-view` 返回的字幕 URL 做归属校验，避免拿到其他分集或视频的字幕。
- **本地 Web 界面** — 任务进度实时更新，可勾选分集和语言，一键打开输出文件夹。

## 运作原理

```text
视频链接 / BV 号
    -> x/web-interface/view（解析 aid 与 pages[].cid）
字幕轨道发现（每个选中的分集）
    ├─ 1. signed-wbi  /x/player/wbi/v2       需要登录；WBI 签名，遇 -352/-403/412 刷新密钥重试一次
    ├─ 2. dm-view     /x/v2/dm/view          匿名可用；对 ai-zh 字幕 URL 校验 aid+cid 归属
    └─ 3. web-view    /x/v2/subtitle/web/view  登录后兜底；最小 Protobuf 解码
    -> 按语言筛选 -> 下载字幕 JSON -> 排序 / 去重 -> 写入 SRT
```

核心协议逻辑在 `bili.py`，本地服务与路由在 `app.py`，界面在 `web/index.html`。核心逻辑只依赖 Python 标准库；`segno` 仅用于把扫码登录 URL 渲染成 SVG 二维码。

## 快速安装

要求 Python 3.10+（Windows / macOS / Linux）。

Windows 双击 `run.bat`（首次运行会自动安装唯一依赖 `segno`）。或手动运行：

```bash
python -m pip install -r requirements.txt
python app.py
```

默认地址：`http://127.0.0.1:8765`（仅本机；端口被占用会自动尝试后续端口）。

验证安装：

```bash
python -m unittest discover -s tests -v
```

期望输出：全部测试通过（未安装 Node.js 时，RSA-OAEP 测试会自动跳过）。

## 使用说明

1. 打开页面，粘贴视频链接，例如 `https://www.bilibili.com/video/BV1CBfiYfEnN/?p=2`。
2. 点击 **解析分集**，页面会列出全部分集及每集检测到的字幕语言。
3. 勾选需要的分集（默认全选），选择语言筛选。
4. 点击 **下载选中（N）**，等待任务完成。
5. 字幕保存在 `downloads/<视频标题>_<BV>/` 下，文件名形如 `P02_02 半导体二极管_ai-zh.srt`；点击 **打开输出文件夹** 可直接打开该目录。

**输出说明**：SRT（UTF-8，无 BOM）；每个分集每条命中的字幕轨道各保存一个文件；时间会排序并去除连续重复项；同分集多条同语言字幕自动追加 `_2`、`_3` 后缀；文件名会过滤 Windows 不允许的字符并限制长度；重复下载会覆盖同名文件。

**登录与退出**：点击右上角 **扫码登录**，用哔哩哔哩 App 扫描二维码并确认。登录成功后 Cookie 与 `refresh_token` 写入 `data/session.json`，下次启动自动复用；程序按需刷新，失败时保留当前会话。点击 **退出登录** 会调用 B 站注销接口并删除本机会话文件。未登录时部分视频仍可下载 AI 字幕；登录后能获取人工 CC、更多语言以及登录用户可见的字幕。

## 配置与命令行参数

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--host` | `127.0.0.1` | 监听地址（默认仅本机） |
| `--port` | `8765` | 监听端口，被占用时自动尝试后续端口 |
| `--no-browser` | 关闭 | 启动后不自动打开浏览器 |
| `--data-dir` | `data/` | 登录态数据目录 |
| `--download-dir` | `downloads/` | 字幕输出目录 |
| `--download-delay` | `0.25` | 每个分集之间的间隔秒数 |

`data/` 与 `downloads/` 已被 Git 忽略；运行时数据只有会话文件和下载的字幕。

## 文件结构

```text
bili-srt/
├── app.py                  # 本地 HTTP 服务、任务管理、路由、CLI 入口
├── bili.py                 # B 站客户端、协议与 SRT 转换逻辑
├── web/index.html          # 浏览器界面
├── tests/test_bili.py      # unittest 测试
├── run.bat                 # Windows 启动脚本（首次运行安装 segno）
├── requirements.txt
├── THIRD_PARTY_NOTICES.md  # 第三方许可与参考来源
├── README.md               # 英文（主文档）
├── README.zh-CN.md         # 简体中文
├── MAINTENANCE.md          # 维护与代码地图文档
├── LICENSE                 # MIT
└── .gitattributes
```

## 变更日志

### v1.0.0

- **新增**：首次公开发布，包含批量字幕下载、扫码登录、匿名/登录态多策略兜底、SRT 导出与本地 Web 界面。

## 许可证

MIT，见 [LICENSE](./LICENSE)。第三方组件与协议参考见 [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)。

## 致谢

本项目参考并移植了以下开源项目的思路与算法，详见 [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)：

- [ymt200120/bili-subtitle](https://github.com/ymt200120/bili-subtitle)（MIT）— `dm-view` 匿名通道、字幕 URL 归属校验、Protobuf 解码、WBI 重试策略、SRT 取整。
- [lululu811/bilibili-subtitle-downloader](https://github.com/lululu811/bilibili-subtitle-downloader) — WBI 签名、SRT 转换形状、API fallback 思路。
- [WittF/bilibili-qr-login](https://github.com/WittF/bilibili-qr-login) 与 [Tsuk1ko/bilibili-qr-login](https://github.com/Tsuk1ko/bilibili-qr-login)（MIT；Tsuk1ko 原仓库已不可访问）— 扫码登录流程与 `buvid` 获取。
- `bilibili-API-collect` 镜像与协议笔记 — WBI、Cookie 刷新、退出登录、字幕接口字段说明。

## 免责声明

本项目与 B 站无关联，也未获其认可。它只下载当前用户有权访问的字幕，不做语音识别。请仅用于个人下载自己有权访问的内容，遵守 B 站用户协议并尊重 UP 主权益；B 站接口可能随时调整。本软件按“现状”提供，不附带任何担保。
