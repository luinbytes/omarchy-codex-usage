# Codex and Claude usage for Omarchy

A Quickshell bar widget for the current Omarchy Shell. The bar shows Codex and Claude usage remaining, each prefixed with its app icon. Hover for session usage, weekly pace, reset time, and a burn chart.

Each provider can fail independently.

## Requirements

- Omarchy Shell with plugin support
- Python 3.11 or newer
- Codex CLI signed in with ChatGPT
- Claude Code signed in for the Claude section

## Install

```sh
omarchy plugin add https://github.com/luinbytes/omarchy-codex-usage.git --enable
```

The plugin ID is `lu.codex-usage`. Its entry point is `Panel.qml`; `usage.py` fetches usage data.

## Install from a downloaded folder

Copy the complete folder, including `assets/`, to `~/.config/omarchy/plugins/lu.codex-usage/`. Then run:

```sh
omarchy shell shell rescanPlugins
omarchy plugin enable lu.codex-usage --section right
```

If replacing an already loaded copy, restart Omarchy Shell to clear cached QML:

```sh
omarchy restart shell
```

The widget requires the current Omarchy Shell APIs (`qs.Ui` and `qs.Commons`). Older Quattro versions are not supported. Claude is optional; its section shows unavailable when Claude Code is absent or signed out.

## Use

- Hover to open the card and refresh.
- Right-click to refresh immediately.
- Left-click to open Codex in the browser.
- Usage refreshes every three minutes; Claude requests are cached for five minutes by default.

`--` beside an app icon means its usage is unavailable. The other provider continues to work.

## Configuration

The helper inherits these environment variables from the shell:

| Variable | Default | Purpose |
| --- | --- | --- |
| `CODEX_BIN` | auto | Codex CLI executable; checks PATH, then the Linux desktop app bundle |
| `CODEX_QUICKSHELL_TIMEOUT` | `12` | Codex request timeout in seconds |
| `CLAUDE_CONFIG_DIR` | `~/.claude` | Directory containing Claude Code's `.credentials.json` |
| `CLAUDE_USAGE_TIMEOUT` | `12` | Claude request timeout in seconds |
| `CLAUDE_USAGE_INTERVAL` | `300` | Claude usage cache interval in seconds |
| `XDG_CACHE_HOME` | `~/.cache` | Base directory for the Claude usage cache |

## Verify

```sh
python3 usage.py --self-test
python3 usage.py --quickshell
omarchy plugin validate .
```

The helper prints one JSON object with Codex fields at the top level and Claude fields under `claude`. Each provider includes `available` and `remaining`; available usage also includes session, reset, pace, and chart fields.

## Privacy

Codex usage comes from the local app server through `account/rateLimits/read`. Claude usage uses the OAuth credentials in `$CLAUDE_CONFIG_DIR/.credentials.json`, or `~/.claude/.credentials.json` by default. The helper may refresh the OAuth token and write it back under a lock. Credentials are never included in the output.

## Attribution

The pace calculation and seven-slot burn chart are adapted from [CodexBar](https://github.com/steipete/CodexBar), Copyright © 2026 Peter Steinberger, under the MIT License.

The Codex and Claude app icons are from [Lobe Icons](https://github.com/lobehub/lobe-icons), under the [MIT License](assets/LICENSE.lobe-icons).

MIT. See [LICENSE](LICENSE).
