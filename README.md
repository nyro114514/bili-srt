# bili-srt v1.0.0

**English** | [**简体中文**](./README.zh-CN.md)

![Version](https://img.shields.io/badge/version-1.0.0-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)

## Project Positioning

bili-srt is a lightweight local Python tool that takes a Bilibili video link, resolves all pages of the video, lists available subtitle languages, and batch-downloads the selected subtitles as SRT files. It is built for users who want to archive subtitles for personal use without manually checking each page. A local browser UI drives the workflow, and multiple discovery strategies provide a fallback when you are not logged in.

| Pain point | Solution |
|---|---|
| Multi-part videos have subtitles spread across pages | Resolves every page and lists subtitle tracks per page |
| Logged-out users still want AI subtitles | Anonymous `dm/view` fallback plus login-aware strategies |
| Subtitle files need consistent formatting | Sorts, deduplicates, and writes UTF-8 SRT files |

## Features

- **Automatic page resolution** — supports multi-part URLs such as `https://www.bilibili.com/video/BV.../?p=2`, plus BV IDs, `av` IDs, and `b23.tv` short links.
- **Batch selection** — lists all pages and their subtitle languages; select all, clear, current page only, or toggle pages individually.
- **Language filtering** — Chinese (recommended), Chinese + English, or all languages.
- **QR login** — scan with the Bilibili mobile app; the session is persisted to `data/session.json`, cookies refresh as needed, and logout is available in the UI.
- **Anonymous fallback** — uses the anonymous `dm/view` channel for available AI subtitles (for example `ai-zh`) when not logged in.
- **Multi-strategy fallback** — tries the WBI-signed `player/wbi/v2` endpoint when logged in, then falls back to `dm-view` and `web-view`; subtitle URLs from the `dm-view` path are checked for ownership so subtitles from another page or video are not accepted.
- **Local web UI** — real-time task progress, language and page selection, and one-click open output folder.

## How It Works

```text
Video URL / BV ID
    -> x/web-interface/view (resolve aid and pages[].cid)
Subtitle track discovery (for each selected page)
    ├─ 1. signed-wbi  /x/player/wbi/v2       requires login; WBI-signed; refreshes key and retries once on -352/-403/412
    ├─ 2. dm-view     /x/v2/dm/view          anonymous; validates ai-zh subtitle URL ownership by aid+cid
    └─ 3. web-view    /x/v2/subtitle/web/view  logged-in fallback; minimal Protobuf decoder
    -> filter by language -> download subtitle JSON -> sort / dedupe -> write SRT
```

Core protocol logic lives in `bili.py`, the local server and routes in `app.py`, and the interface in `web/index.html`. The core depends only on the Python standard library; `segno` is used only to render the QR login URL as an SVG QR code.

## Quick Start

Requires Python 3.10+ (Windows, macOS, or Linux).

Windows: double-click `run.bat` (on first run it installs the single dependency `segno`). Or run manually:

```bash
python -m pip install -r requirements.txt
python app.py
```

Default address: `http://127.0.0.1:8765` (localhost only; if the port is busy, the next ports are tried automatically).

Verify the installation:

```bash
python -m unittest discover -s tests -v
```

Expected: all tests pass (the Node.js RSA-OAEP test is skipped automatically when Node.js is not installed).

## Usage

1. Open the page and paste a video link, for example `https://www.bilibili.com/video/BV1CBfiYfEnN/?p=2`.
2. Click **解析分集** to list every page and the subtitle languages detected for each.
3. Select the pages you want (all selected by default) and choose a language filter.
4. Click **下载选中（N）** and wait for the task to finish.
5. Subtitles are saved under `downloads/<video title>_<BV>/` with names like `P02_02 半导体二极管_ai-zh.srt`. The **打开输出文件夹** button opens that folder.

**Output details**: SRT in UTF-8 without BOM; each matched subtitle track per page is saved as its own file; timestamps are sorted and consecutive duplicates are removed; duplicate same-language tracks on the same page get `_2`/`_3` suffixes; filenames are sanitized for Windows and length-limited; re-downloading overwrites same-named files.

**Login and logout**: click **扫码登录** in the top-right corner and scan with the Bilibili app. On success, cookies and `refresh_token` are written to `data/session.json` and reused on the next launch; the app refreshes the session as needed and keeps the current session if refresh fails. **退出登录** calls the Bilibili logout endpoint and removes the local session file. Without login, some videos still provide AI subtitles; logging in enables manual CC, more languages, and subtitles visible to the logged-in account.

## Configuration & CLI Options

| Option | Default | Description |
|---|---|---|
| `--host` | `127.0.0.1` | Listen address (localhost by default) |
| `--port` | `8765` | Listen port; automatically tries subsequent ports if busy |
| `--no-browser` | off | Do not open the browser on startup |
| `--data-dir` | `data/` | Session data directory |
| `--download-dir` | `downloads/` | Subtitle output directory |
| `--download-delay` | `0.25` | Delay in seconds between pages |

`data/` and `downloads/` are ignored by Git. Runtime state is limited to the session file and downloaded subtitles.

## File Structure

```text
bili-srt/
├── app.py                  # local HTTP server, task manager, routes, CLI entry point
├── bili.py                 # Bilibili client, protocol and SRT conversion logic
├── web/index.html          # browser UI
├── tests/test_bili.py      # unittest suite
├── run.bat                 # Windows launcher (installs segno on first run)
├── requirements.txt
├── THIRD_PARTY_NOTICES.md  # third-party licenses and references
├── README.md               # English (canonical)
├── README.zh-CN.md         # Simplified Chinese
├── MAINTENANCE.md          # maintainer and agent guide
├── LICENSE                 # MIT
└── .gitattributes
```

## Changelog

### v1.0.0

- **Added**: Initial public release with batch subtitle download, QR login, anonymous and logged-in fallback strategies, SRT export, and local web UI.

## License

MIT — see [LICENSE](./LICENSE). Third-party components and protocol references are listed in [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md).

## Acknowledgements

This project ports ideas and algorithms from the following open-source projects; see [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md) for details and licenses:

- [ymt200120/bili-subtitle](https://github.com/ymt200120/bili-subtitle) (MIT) — `dm-view` anonymous channel, subtitle URL ownership checks, Protobuf decoding, WBI retry behavior, SRT rounding.
- [lululu811/bilibili-subtitle-downloader](https://github.com/lululu811/bilibili-subtitle-downloader) — WBI signing, SRT conversion shape, API fallback approach.
- [WittF/bilibili-qr-login](https://github.com/WittF/bilibili-qr-login) and [Tsuk1ko/bilibili-qr-login](https://github.com/Tsuk1ko/bilibili-qr-login) (MIT; the original Tsuk1ko repository is no longer available) — QR login flow and `buvid` acquisition.
- `bilibili-API-collect` mirrors/protocol notes — WBI, cookie refresh, logout, and subtitle API details.

## Disclaimer

This project is not affiliated with or endorsed by Bilibili. It only downloads subtitles that the current user is able to access; it performs no speech recognition. Use it only for personal downloads of content you have the right to access, respect Bilibili's terms and the rights of content authors, and note that Bilibili APIs may change at any time. The software is provided as-is without warranty.
