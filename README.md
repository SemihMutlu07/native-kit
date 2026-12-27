# Dormer

Dormer lets Mac apps, scripts and AI agents open web pages, click buttons, inspect layouts and take screenshots. It can also turn a local HTML animation into an MP4.

**Early alpha.** APIs may change. The full SDK runs on Apple Silicon Macs with macOS 14 or later. Linux has an experimental WebKitGTK and media backend.

## Check a site

On macOS, from a project with a trusted local build, run this with Dormer on your PATH. You can also use `build/dormer` from this repo or `bin/dormer` from the SDK.

```sh
dormer check
```

Dormer finds your built pages, checks every width from 320 to 1440 px and tries controls in fresh WebKit documents. It reports which element broke and how to reproduce it. You can also give it a file or directory, like `dormer check ./dist`.

Add `--deep` for more paths and longer labels. Add `--save proof` to [save screenshots and replay failures](sdk/README.md#check-a-site) after a fix. Agents can read `--json` or call `preview_check` over MCP.

Compare two built versions with `dormer compare ./before ./after`. Use `--save differences` to capture the changed layouts.

## Debug an interaction

Open a local page with `dormer debug ./index.html` or start from a finding you saved with `check --save proof`.

```sh
dormer debug ./dist --replay proof/report.json
```

Type `timeline` to see what happened, `back` to rewind one step, or `fork test` to try a change on a copy. Use `save session.html` to share a [layout recording](sdk/README.md#share-a-recording). [See the debugger commands and limits](sdk/README.md#time-travel).

## Which engine should I use?

```mermaid
flowchart TD
    A["What are you opening?"] --> B["A website or sign-in page"]
    A --> C["Trusted local HTML"]
    B --> W["WebKit"]
    C --> D{"Need a manual clock or a fork?"}
    D -->|Yes| S["Scene"]
    D -->|No| W
```

- **WebKit** is the default. Use it for live websites, sign-in flows or a web view inside your app. You can click and scroll in the background without moving your cursor. WebKit needs a logged-in Mac desktop.
- **Scene** is an experimental Rust engine for trusted local HTML. You control the clock, so you can pause an animation, inspect the layout or try a change on a copy of the page. It supports a subset of browser APIs and CSS.

## Try it locally

From the repository root, run `make` to build the CLI. You’ll need Apple’s Command Line Tools, [Blood](https://github.com/anomalyco/blood) 0.0.19, Rust and Cargo. If you already have the SDK, use `bin/dormer` in the extracted folder instead of `build/dormer`.

Run this example to see how Scene handles a timer. You can leave the clock paused for a minute and the page will still say `Waiting`.

| Scene time | What happens | Page title |
| --- | --- | --- |
| 0 ms | You set a timer | **Waiting** |
| 50 ms | You advance the clock and the timer fires | **Ready** |

```sh
build/dormer session <<'JSONL'
{"name":"preview_open","arguments":{"url":"about:blank","backend":"scene","clock":"manual"}}
{"name":"preview_evaluate","arguments":{"expression":"document.title = 'Waiting'; setTimeout(() => document.title = 'Ready', 50)"}}
{"name":"preview_evaluate","arguments":{"expression":"document.title"}}
{"name":"clock_step","arguments":{"mode":"manual","deltaMs":50}}
{"name":"preview_evaluate","arguments":{"expression":"document.title"}}
{"name":"preview_close"}
JSONL
```

Look for `{"value":"Waiting"}` before the clock step and `{"value":"Ready"}` after it. Run `build/dormer list` to see every tool and its arguments.

## Use Dormer in a project

- **Mac apps** · [Embed a view with Swift](sdk/README.md#desktop-in-swift) or [use C or Rust](sdk/README.md#c-and-rust).
- **Scripts** · Keep a session open from [Node.js or TypeScript](sdk/README.md#node-and-typescript) or [Python](sdk/README.md#terminal-ui-or-python-39).
- **AI agents** · [Connect an MCP client](sdk/README.md#agent-configuration) using `build/dormer mcp`.
- **Video** · [Render HTML to MP4](sdk/README.md#direct-video-export) with optional audio using `dormer render index.html demo.mp4 --audio voice.wav`.

The [SDK guide](sdk/README.md) covers setup, examples and limitations. The [benchmarks](BENCHMARKS.md) show where Dormer, Chromium and FFmpeg each perform best.

## Linux

Use `make` on Linux x86-64 with Blood 0.0.19, Clang, pkg-config, the WebKitGTK 4.1 and GTK 3 development packages, and FFmpeg 6.1+ development libraries. The sandbox needs bubblewrap and xdg-dbus-proxy. A Wayland or X11 display is required even for hidden tabs.

Linux offers 24 tools. The check, compare, debug and render commands, Scene, the worker and Swift embedding require macOS. Video encoding uses VAAPI when available, with a software fallback. The background-window test uses sway or Hyprland.

## Run the tests

On macOS, `make test-check` covers local builds and `make test-scene` covers the engine and embedding. `make test-audio` checks MP4 timing. Run `make verify` for the full browser, media and SDK suite, including temporary local HTTP fixtures. Full verification on macOS also needs Swift 5.9+, Python 3.9+, Node.js 24 and FFmpeg. On Linux it needs Python 3, Node.js 24 and rustc. Debian 13's own Node.js 20 cannot run the TypeScript example.

[Report a bug](https://github.com/danielwh2/dormer/issues) · [MIT license](LICENSE)
