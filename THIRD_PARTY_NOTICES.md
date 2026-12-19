# Third-party notices

This project is an independent implementation in Python. It ports ideas and
algorithms from the following open-source projects and uses the following
dependencies. Original licenses are reproduced below or referenced by link.

## Algorithm / protocol references

### ymt200120/bili-subtitle (MIT)

https://github.com/ymt200120/bili-subtitle

Ported / adapted:

- `dm-view` anonymous subtitle channel (`/x/v2/dm/view`) and its trust model
- subtitle URL ownership verification (`verified` / `foreign` / `query`)
- minimal Protobuf decoder for `/x/v2/subtitle/web/view`
- WBI key caching and signature-rejection retry behavior
- SRT timestamp rounding semantics

License: MIT, Copyright (c) 2026 ymt200120

```text
MIT License

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### lululu811/bilibili-subtitle-downloader

https://github.com/lululu811/bilibili-subtitle-downloader

Referenced / adapted:

- WBI signing implementation and test vectors
- SRT conversion shape and API fallback approach
- multi-strategy subtitle discovery flow

### WittF/bilibili-qr-login and Tsuk1ko/bilibili-qr-login (MIT)

https://github.com/WittF/bilibili-qr-login
https://github.com/Tsuk1ko/bilibili-qr-login (upstream repository no longer available)

Referenced / adapted:

- QR login flow (`qrcode/generate` + `qrcode/poll`)
- `buvid3` acquisition via `/x/frontend/finger/spi`
- Set-Cookie handling after scan confirmation

License: MIT, Copyright (c) 2024 kirinhuang (fork); original work by Tsuk1ko.

### bilibili-API-collect mirror documentation

- https://sessionhu.github.io/bilibili-API-collect/
- https://github.com/ymt200120/bili-subtitle/blob/main/docs/PROTOCOL.md

Referenced for WBI protocol, Web cookie refresh flow, logout endpoint and
subtitle API details. The original bilibili-API-collect repository has been
taken offline; mirrors and the protocol notes above were used.

## Runtime dependency

### segno

https://pypi.org/project/segno/

Used only to render the Bilibili login URL as an SVG QR code. License:
BSD-3-Clause (see package metadata / distribution LICENSE).

## Bilibili

This project is not affiliated with or endorsed by Bilibili. It only downloads
subtitles that the current user is able to access. Please respect the platform
terms and the rights of content authors.
