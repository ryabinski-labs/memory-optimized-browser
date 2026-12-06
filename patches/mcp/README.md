# Native MCP server scaffold

Status: **experimental**. Transport, auth, the tab and navigation tools, the DOM
tools, `memory_stats`, downloads, bookmarks, history search, cookie metadata,
password autofill, tab freeze/discard, and the human-only incognito access
toggle all work against the compiled fork. `tabs_open` and `navigate` answer
only after the navigation reaches commit, so the returned tab id already has a
real URL and title. This is the full 24-tool contract; `scripts/run_fork_mcp.py`
remains available to drive the compiled fork through the proven CDP reference
server.

End-to-end check of this native server:

```bash
python3 scripts/native_mcp_smoke.py            # headed
python3 scripts/native_mcp_smoke.py --headless # no window
```


First native milestone for the fork's MCP layer. It compiles into
`//chrome/browser/mcp` and starts from `ChromeBrowserMainExtraParts` next to
the performance-manager extra parts.

The scaffold is deliberately small: no token rotation yet and no full WebUI MCP
panel. The one human-facing control is the incognito access toggle in the
Memory section of `chrome://settings/performance`.

## Install

```bash
python3 scripts/patch_chromium_native_mcp.py $HOME/chromium-memorybrowser/src
```

`scripts/build_chromium.sh` runs the same command before `autoninja`.

The script is idempotent. It preflights all upstream anchors before changing
anything, copies the files below into `chrome/browser/mcp/`, adds
`//chrome/browser/mcp` to the `//chrome/browser` deps, registers the extra-parts
object after `ChromeBrowserMainExtraPartsPerformanceManager`, registers the
local-state MCP preference in `chrome/browser/prefs/browser_prefs.cc`, adds the
small `//chrome/browser/mcp:mcp_prefs` dependency to the browser pref registry
and the settings-private allowlist, and adds the human-only incognito toggle and
its strings to the Memory settings page.

It fails loudly if `chrome/browser/BUILD.gn`, `chrome/browser/chrome_browser_main.cc`,
`chrome/browser/prefs/browser_prefs.cc`, `chrome/browser/prefs/BUILD.gn`,
`chrome/browser/extensions/api/settings_private/prefs_util.cc`,
`chrome/browser/extensions/api/settings_private/BUILD.gn`,
`chrome/app/settings_strings.grdp`,
`chrome/browser/ui/webui/settings/settings_localized_strings_provider.cc`, or
`chrome/browser/resources/settings/performance_page/memory_page.html.ts` no
longer contains the expected snippet.

Files copied into the checkout:

- `BUILD.gn`
- `chrome_browser_main_extra_parts_mcp.{h,cc}`
- `mcp_http_server.{h,cc}`
- `mcp_prefs.{h,cc}`
- `mcp_server.{h,cc}`
- `mcp_tools.{h,cc}`

## Runtime

- HTTP listener: `net::HttpServer` on a dedicated IO thread, bound to
  `127.0.0.1:0`; the OS assigns the port. No IPv6, no wildcard bind, no
  DevTools-style port fallback.
- Endpoint: `POST http://127.0.0.1:<port>/mcp`, JSON-RPC 2.0.
- Startup writes `mcp.json` under Chrome's `DIR_USER_DATA`:

  ```json
  {"url": "http://127.0.0.1:<port>/mcp", "token": "<64 lowercase hex chars>"}
  ```

  The file is created as a mode-0600 temporary file in the same directory and
  atomically renamed into place.
- Token: 256 bits from `base::RandBytesAsVector(32)`, hex encoded. The token is
  never logged and never appears in an MCP response.
- Auth: `Authorization: Bearer <token>`. Missing or wrong token returns
  `401` with an empty body.
- Limits: 60 requests/second fixed window per server instance
  (`429` above it), 128 in-flight asynchronous calls (`503` above it), 64 live
  HTTP connections, and a 256 KiB request-body cap (`413`).
- Shutdown: `PostMainMessageLoopRun` resets the server; the IO thread and its
  `net::HttpServer` are destroyed before the browser main loop returns.

## Human-only incognito access

`memory_browser.mcp.incognito_access` is a boolean Local State preference,
registered in `chrome/browser/mcp/mcp_prefs.{h,cc}` and defaulting to `false`.
Only the Settings UI writes it: **Settings > Performance > Memory > "Allow agent
access to incognito (MCP)"**. No MCP tool exposes or writes the preference:
`settings_set`, `incognito_access`, and every other unknown tool still return
`404`.

The MCP server reads the preference on every request, so a change applies to the
next call without restarting Chrome.

- **Off (default):** incognito tabs are absent from `tabs_list`; every tab
  targeting tool (`evaluate_script`, `screenshot`, `navigate`, `click`, `type`,
  `scroll`, `wait_for`, `snapshot`, `tabs_select`, `tabs_close`,
  `memory_freeze`, `memory_discard`) returns `403` for an incognito tab handle.
  `tabs_open` with `incognito: true` always returns `403`.
- **On:** incognito tabs that already exist become visible in `tabs_list` and
  the same targeting tools accept their ids. The toggle never opens incognito
  tabs: `tabs_open` with `incognito: true` still returns `403`.
- Profile-backed tools (`downloads_list`, `download`, `bookmarks_*`,
  `history_search`, `cookies_metadata`, `autofill_password`) always resolve the
  normal profile and never read or write an off-the-record profile. Normal-tab
  behavior is unchanged when the preference is off.

The preference lives in Local State, so it is per-install rather than
per-profile. It is deliberately absent from `tools/list`; an MCP client cannot
read it either, because there is no settings or preferences tool.

## Protocol behavior

| Condition | HTTP status | Body |
| --- | --- | --- |
| Missing/wrong bearer token | 401 | empty |
| Non-POST or non-`/mcp` path | 405 / 404 | empty |
| Invalid JSON, missing `jsonrpc`/`method`, bad id | 400 | empty |
| Unknown JSON-RPC method or unknown tool | 404 | empty |
| Rate limit exceeded | 429 | empty |
| Too many in-flight calls | 503 | empty |
| Body over 256 KiB | 413 | empty |
| Valid `initialize` / `tools/list` / successful tool call | 200 | JSON-RPC result |
| Tool policy error (bad URL, blocked tab, bad args) | 400/403/404/503 | JSON-RPC error envelope, no `content` |
| Navigation committed a browser network error page | 502 | JSON-RPC error envelope, no `content` |
| Navigation did not commit within 20 s / tab closed | 504 / 410 | JSON-RPC error envelope, no `content` |
| Tool timeout | 504 | JSON-RPC error envelope, no `content` |

`initialize` advertises protocol version `2025-06-18`, server name
`memory-browser`, version `0.1.0`, and a `tools` capability with
`listChanged: false`. `tools/call` results use the MCP shape
`{"content":[{"type":"text","text":...}],"structuredContent":...,"isError":false}`.

Manual smoke test (point `MCP_CONFIG` at the `mcp.json` written in Chrome's
user-data directory):

```bash
MCP_CONFIG="/path/to/user-data/mcp.json"
URL=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["url"])' "$MCP_CONFIG")
TOKEN=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["token"])' "$MCP_CONFIG")
curl -sS -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' "$URL"
```

## Tools in this milestone

All tools run on the UI thread through `McpServer::HandleToolCall`. Incognito
windows and tabs are filtered out unless the human incognito-access preference
is on; there is no tool named `incognito` and no tool that changes the pref.
Profile-backed tools always resolve the profile of a visible normal browser
window, so they never read an off-the-record profile.

| Tool | Arguments | Result |
| --- | --- | --- |
| `tabs_list` | none | `{"tabs":[{"id":1,"title":"...","url":"...","active":true}]}` |
| `tabs_open` | `url` | `{"tab_id":2,"url":"https://...","title":"...","committed":true}` in the existing normal window |
| `tabs_close` | `tab_id` | `{"closed":true,"tab_id":2}` |
| `tabs_select` | `tab_id` | `{"selected":true,"tab_id":2,"url":"...","title":"..."}` |
| `navigate` | `url`, `tab_id?` | `{"tab_id":2,"url":"...","title":"...","committed":true}`; existing targetable tab or active tab |
| `evaluate_script` | `script`, `tab_id?` | `{"value": <JSON>}`; 30 s timeout |
| `click` | `selector`, `tab_id?` | `{"clicked":true,"tag":"button","text":"..."}` |
| `type` | `selector`, `text`, `tab_id?` | `{"typed":true,"tag":"input","length":9}`; the text is not echoed |
| `scroll` | `dy`, `tab_id?` | `{"scroll_x":0,"scroll_y":600,"scroll_height":4200,"viewport_height":720}` |
| `wait_for` | `selector`, `timeout_ms?`, `tab_id?` | `{"found":true,"selector":"#id","tab_id":2,"waited_ms":0}`; 30 s cap |
| `snapshot` | `tab_id?` | `{"title":"...","url":"...","text":"...","truncated":false,"headings":["h1: ..."]}` |
| `screenshot` | `tab_id?` | `{"format":"png","width":1024,"height":640,"bytes":12345,"data_base64":"..."}` |
| `downloads_list` | none | `{"files":["report.pdf"]}` from the normal profile's `DownloadManager` |
| `download` | `url`, `filename?` | `{"path":"/.../Downloads/file","size":12345}`; default download directory, 500 MB cap |
| `bookmarks_list` | none | `{"bookmarks":[{"id":"5","name":"...","url":"...","folder":"Bookmarks Bar"}]}` |
| `bookmarks_create` | `name`, `url` | `{"id":"5"}` in the bookmarks bar |
| `bookmarks_update` | `id`, `name?`, `url?` | `{"updated":"5"}` |
| `bookmarks_delete` | `id` | `{"deleted":"5"}` |
| `history_search` | `query` | `{"rows":[{"url":"...","title":"...","visit_count":2,"last_visit_time":...}]}`; up to 50 rows, read-only |
| `cookies_metadata` | none | `{"cookies":[{"name":"...","domain":"...","path":"/","expiry":0,"size":42,"secure":true,"httpOnly":true}]}`; no values |
| `autofill_password` | `url` | `{"filled":true,"fields":2}`; fills a matched in-page form from the password store, never returns values |
| `memory_stats` | none | `{"renderer_count":3,"tab_count":20,"v8_cap_mb":1024}` |
| `memory_freeze` | `tab_id` | `{"frozen":4}` on a targetable tab |
| `memory_discard` | `tab_id` | `{"discarded":4}` on a targetable tab; keeps the tab and its URL |

The eleven new tools use browser services rather than the profile's SQLite
files: `content::DownloadManager` and `DownloadPrefs`, `BookmarkModel`,
`HistoryService`, the network-service `CookieManager`, and
`PasswordStoreInterface` plus an in-page form fill. `download` writes only
below the profile's default download directory, rejects absolute paths and
`..` components, and cancels a transfer above 500 MB. `cookies_metadata`
projects exactly the seven contract fields and never serializes a cookie value;
`autofill_password` never serializes a username or password. `memory_freeze`
uses `WebContents::SetPageFrozen`, and `memory_discard` goes through
`resource_coordinator::TabLifecycleUnitExternal` so the tab keeps its
navigation entry and URL. Both accept incognito tabs only while the human
incognito-access preference is on, and always refuse other non-normal tabs.

`tabs_open` adds the tab to the last active normal window with
`chrome::AddAndReturnTabAt`. `navigate` activates the target tab and calls
`NavigationController::LoadURLWithParams` with a typed, browser-initiated load,
the same entry point CDP's `Page.navigate` uses. Both then wait for the tab's
`NavigationController` to commit a new http(s) entry (50 ms poll, 20 s cap) and
report the final URL and title, including redirects. A network failure that
commits an error page returns `502`; a navigation that never commits returns
`504`. The earlier Actor/Glic one-shot path was removed: it returned
`actor navigation failed` and never drove a tab.

`tabs_open` and `navigate` accept only `http:`/`https:` URLs with a non-empty
host and no embedded credentials. `file:`, `chrome:`, `devtools:`, `about:`,
`data:`, `javascript:`, `blob:`, and every other scheme are rejected.

`evaluate_script` runs in the browser-owned isolated world
`content::ISOLATED_WORLD_ID_CONTENT_END + 1` on the primary main frame of an
http/https targetable tab. It accepts a JavaScript expression, or a single leading
`return ` for compatibility with the reference contract. It rejects scripts
containing obvious credential-store or exfiltration APIs
(`document.cookie`, `localStorage`, `sessionStorage`, `indexedDB`,
`credential`, `password`, `fetch(`, `XMLHttpRequest`, WebSocket,
`EventSource`, `sendBeacon`, `navigator.clipboard`, `window.open`, `eval(`,
`Function(`, dynamic `import(`, service workers). This is a best-effort guard,
not a sandbox; the full secret-blind policy is a follow-up.

`click`, `type`, `scroll`, `wait_for`, `snapshot`, and `screenshot` all run on
the same http/https normal tab as `evaluate_script` (explicit `tab_id`, or the
active normal tab). They execute their DOM work in the same browser-owned
isolated world through one small IIFE that returns `{ok, ...}`; the selector
and typed text are embedded only as JSON-escaped JavaScript string literals.

- `click` scrolls the first match into view and dispatches a DOM `click()`,
  returning the tag and a 120-character text label.
- `type` focuses the first match, sets the value through the prototype setter
  (so framework-controlled inputs and React see the change), and dispatches
  `input` and `change`. Password and file inputs are refused, and the typed
  text is never returned.
- `scroll` accepts a vertical pixel delta clamped to +/-100000 and reports the
  resulting offset, page height, and viewport height.
- `wait_for` polls `document.querySelector` every 200 ms, capped at 30 s
  (default 10 s). A missing element returns `504`; an invalid selector returns
  `400`.
- `snapshot` returns the title, URL, up to 16 KiB of `document.body.innerText`,
  a `truncated` flag, and up to 40 h1-h3 headings.
- `screenshot` copies the tab's compositor surface with
  `RenderWidgetHostView::CopyFromSurface`, scales it so the longest side is at
  most 1024 px, encodes PNG, and returns base64. Capture is capped at 15 s and
  the PNG at 2 MiB (`413` above it). A background or not-yet-composited tab can
  fail rather than return stale pixels.

`tabs_close` closes a targetable tab through `TabStripModel::CloseWebContentsAt`
with user-gesture and reopen-history flags; closing the last tab closes its
window. `tabs_select` activates a tab inside its window without raising the
window or stealing focus from other applications.

## Verified anchors and drift

The scaffold was written against `$HOME/chromium-memorybrowser/src`
(Chromium `161.0.8204.0`). Anchors used by the patch script:

- `chrome/browser/BUILD.gn`: `source_set("browser")` deps list, anchored on
  the unique `device_reauth:impl` / `devtools` / `diagnostics` run.
- `chrome/browser/chrome_browser_main.cc`: the include block before
  `chrome_browser_main_extra_parts_memory.h`, and the
  `AddParts(ChromeBrowserMainExtraPartsPerformanceManager)` /
  `AddParts(ChromeBrowserMainExtraPartsMemory)` pair.

The prior source-map anchor `chrome/browser/ui/browser_list.h` does **not**
exist in this checkout. Chrome 161 uses `BrowserWindowInterface` and
`GlobalBrowserCollection`; the scaffold uses
`chrome/browser/ui/browser_window/public/global_browser_collection.h`,
`browser_window_interface.h`, `BrowserCollection::ForEach()`, and
`FindBrowserWithTab()`. `BrowserList` is not used.

## Known follow-ups

- `tabs_open`/`navigate` are single-navigation: they do not wait for the full
  load event, only for commit plus a 3 s settle window. A page that never
  commits (for example a download response) returns `504` after 20 s.
- Drop the now-unused `//chrome/browser/actor` and optimization-guide proto
  deps from `BUILD.gn`.
- WebUI MCP settings panel (endpoint, token copy, rotation, audit counters).
  The human incognito-access toggle already lives in the Memory settings page.
- Native MCP idle gate: disable the listener after an idle period and require
  an explicit local action to resume.
- Screenshot of background tabs and of chrome:// pages; today capture uses the
  same http(s)-only target policy as the script tools.
- Token rotation and audit log (redacted tool/status/duration only).
- MCP Streamable HTTP details if a client requires `Accept` negotiation, SSE,
  or session headers. The scaffold currently accepts plain JSON-RPC POSTs.
- Per-client rate limiting. The current 60 req/s limit is per server instance,
  as specified for this milestone.
- Structured argument validation. The scaffold returns MCP errors for bad
  arguments but does not yet run a JSON-schema validator.
- Windows ACLs for `mcp.json`. POSIX builds get mode 0600.
