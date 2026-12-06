// Copyright 2026 The Chromium Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#include "chrome/browser/mcp/mcp_server.h"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <initializer_list>
#include <limits>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include "base/base64.h"
#include "base/containers/span.h"
#include "base/files/file.h"
#include "base/files/file_path.h"
#include "base/files/file_util.h"
#include "base/functional/bind.h"
#include "base/json/json_writer.h"
#include "base/logging.h"
#include "base/message_loop/message_pump_type.h"
#include "base/path_service.h"
#include "base/rand_util.h"
#include "base/strings/string_number_conversions.h"
#include "base/strings/string_util.h"
#include "base/strings/stringprintf.h"
#include "base/strings/utf_string_conversions.h"
#include "base/task/bind_post_task.h"
#include "base/task/sequenced_task_runner.h"
#include "base/task/thread_pool.h"
#include "base/threading/thread.h"
#include "base/time/time.h"
#include "build/build_config.h"
#include "chrome/browser/bookmarks/bookmark_model_factory.h"
#include "chrome/browser/browser_process.h"
#include "chrome/browser/download/download_prefs.h"
#include "chrome/browser/history/history_service_factory.h"
#include "chrome/browser/mcp/mcp_prefs.h"
#include "chrome/browser/password_manager/factories/profile_password_store_factory.h"
#include "chrome/browser/profiles/profile.h"
#include "chrome/browser/resource_coordinator/tab_lifecycle_unit_external.h"
#include "chrome/browser/ui/browser_commands.h"
#include "chrome/browser/ui/browser_tabstrip.h"
#include "chrome/browser/ui/browser_window/public/browser_collection.h"
#include "chrome/browser/ui/browser_window/public/browser_window_interface.h"
#include "chrome/browser/ui/browser_window/public/global_browser_collection.h"
#include "chrome/browser/ui/tabs/tab_enums.h"
#include "chrome/browser/ui/tabs/tab_strip_model.h"
#include "chrome/common/chrome_paths.h"
#include "components/bookmarks/browser/bookmark_model.h"
#include "components/bookmarks/browser/bookmark_model_load_waiter.h"
#include "components/bookmarks/browser/bookmark_node.h"
#include "components/bookmarks/common/bookmark_metrics.h"
#include "components/download/public/common/download_url_parameters.h"
#include "components/history/core/browser/history_service.h"
#include "components/keyed_service/core/service_access_type.h"
#include "components/password_manager/core/browser/password_form_digest.h"
#include "components/password_manager/core/browser/password_store/password_store_interface.h"
#include "components/password_manager/core/browser/password_store/stored_credential.h"
#include "components/prefs/pref_service.h"
#include "components/tabs/public/tab_interface.h"
#include "components/viz/common/frame_sinks/copy_output_result.h"
#include "content/public/browser/download_manager.h"
#include "content/public/browser/navigation_controller.h"
#include "content/public/browser/navigation_entry.h"
#include "content/public/browser/render_frame_host.h"
#include "content/public/browser/render_process_host.h"
#include "content/public/browser/render_widget_host_view.h"
#include "content/public/browser/storage_partition.h"
#include "content/public/browser/web_contents.h"
#include "content/public/common/page_type.h"
#include "content/public/common/referrer.h"
#include "net/traffic_annotation/network_traffic_annotation.h"
#include "services/network/public/mojom/cookie_manager.mojom.h"
#include "third_party/skia/include/core/SkBitmap.h"
#include "ui/base/page_transition_types.h"
#include "ui/base/base_window.h"
#include "ui/gfx/codec/png_codec.h"
#include "ui/gfx/geometry/rect.h"
#include "ui/gfx/geometry/size.h"
#include "url/gurl.h"

namespace mcp {
namespace {

constexpr int32_t kMcpIsolatedWorldId =
    content::ISOLATED_WORLD_ID_CONTENT_END + 1;
constexpr size_t kMaxScriptBytes = 64 * 1024;
const base::TimeDelta kEvalTimeout = base::Seconds(30);

// Browser-initiated navigations commit when the response starts. 20 s covers a
// cold DNS/TLS handshake; after commit we keep polling for a few seconds so the
// tool result can carry the real title instead of the URL-derived one.
const base::TimeDelta kNavigationTimeout = base::Seconds(20);
const base::TimeDelta kNavigationSettle = base::Seconds(3);
constexpr base::TimeDelta kNavigationPollInterval = base::Milliseconds(50);

// Bounds for the DOM tools. They keep a single tool call small enough that the
// page cannot make the browser build an unbounded response.
constexpr size_t kMaxSelectorBytes = 1024;
constexpr size_t kMaxTypeTextBytes = 4 * 1024;
constexpr int kDefaultWaitForTimeoutMs = 10000;
constexpr int kMaxWaitForTimeoutMs = 30000;
constexpr base::TimeDelta kWaitForPollInterval = base::Milliseconds(200);
constexpr double kMaxScrollDelta = 100000.0;

// CopyFromSurface captures the compositor surface. Cap the PNG so a noisy page
// cannot produce an arbitrarily large JSON-RPC body.
constexpr int kMaxScreenshotDimension = 1024;
constexpr size_t kMaxScreenshotPngBytes = 2 * 1024 * 1024;
constexpr base::TimeDelta kScreenshotCopyTimeout = base::Seconds(5);
constexpr base::TimeDelta kScreenshotWaitTimeout = base::Seconds(15);

// Download and password fills are bounded so a single tool call cannot stream
// unbounded data or hold a reply forever.
constexpr int64_t kMaxDownloadBytes = 500LL * 1024 * 1024;
constexpr base::TimeDelta kDownloadTimeout = base::Seconds(30);
constexpr base::TimeDelta kDownloadPollInterval = base::Milliseconds(100);
constexpr base::TimeDelta kPasswordFillTimeout = base::Seconds(20);
constexpr size_t kMaxHistoryRows = 50;
constexpr size_t kMaxCookieRows = 1000;
constexpr size_t kMaxBookmarkRows = 1000;
constexpr size_t kMaxDownloadRows = 1000;
constexpr size_t kMaxBookmarkTextBytes = 1024;

constexpr net::NetworkTrafficAnnotationTag kMcpDownloadTrafficAnnotation =
    net::DefineNetworkTrafficAnnotation("memory_browser_mcp_download", R"(
        semantics {
          sender: "Memory Browser MCP"
          description:
            "The native MCP server downloads a URL requested by a local MCP "
            "client into the profile's default download directory."
          trigger: "An MCP client calls the download tool."
          data: "The requested URL and normal HTTP request headers."
          destination: WEBSITE
        }
        policy {
          cookies_allowed: YES
          setting:
            "This download is only started by an authenticated local MCP "
            "client. The MCP listener can be disabled by the user."
          policy_exception_justification:
            "Not implemented; the MCP server is a local developer tool."
        })");

// JSON string escaping produces a valid JavaScript string literal, including
// U+2028/U+2029 escaping. Selectors and typed text are only ever embedded
// through this helper.
std::string JsStringLiteral(std::string_view text) {
  std::string json;
  if (!base::JSONWriter::Write(base::Value(std::string(text)), &json)) {
    return "\"\"";
  }
  return json;
}

// Replaces placeholders in `script` in one left-to-right pass. Inserted values
// are never rescanned, so a selector or text that contains another placeholder
// name cannot redirect the substitution.
std::string FormatScript(
    std::string_view script,
    std::initializer_list<std::pair<std::string_view, std::string>> values) {
  std::string out;
  out.reserve(script.size() + 64);
  size_t position = 0;
  while (position < script.size()) {
    size_t next = std::string_view::npos;
    std::string_view matched;
    const std::string* replacement = nullptr;
    for (const auto& [token, value] : values) {
      const size_t found = script.find(token, position);
      if (found != std::string_view::npos &&
          (next == std::string_view::npos || found < next)) {
        next = found;
        matched = token;
        replacement = &value;
      }
    }
    if (next == std::string_view::npos) {
      out.append(script.substr(position));
      break;
    }
    out.append(script.substr(position, next - position));
    out.append(*replacement);
    position = next + matched.size();
  }
  return out;
}

// Turns a DOM tool script's completion value into a tool result. The script
// contract is {ok: true, ...} or {ok: false, code, error}.
ToolResult ToolObjectResult(base::Value value) {
  if (!value.is_dict()) {
    return ToolResult::Error(500, "the page returned an unexpected result");
  }
  base::DictValue dict = std::move(value).TakeDict();
  if (!dict.FindBool("ok").value_or(false)) {
    int code = dict.FindInt("code").value_or(500);
    if (code < 400 || code > 599) {
      code = 500;
    }
    const std::string* message = dict.FindString("error");
    return ToolResult::Error(
        code, message && !message->empty() ? *message
                                           : "the page rejected the request");
  }
  dict.Remove("ok");
  return ToolResult::Ok(std::move(dict));
}

// Each DOM tool script is an IIFE that returns a JSON object: {ok: true, ...}
// on success or {ok: false, code, error} on failure. The completion value is
// the object itself; the renderer does not wait for promises, so these scripts
// are synchronous.
constexpr char kClickScript[] = R"JS((function () {
  try {
    var el = document.querySelector(__SELECTOR__);
    if (!el) {
      return {ok: false, code: 404, error: 'selector matched no element'};
    }
    el.scrollIntoView({block: 'center', inline: 'center'});
    el.click();
    var text = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
    if (text.length > 120) {
      text = text.slice(0, 120);
    }
    return {ok: true, clicked: true, tag: el.tagName.toLowerCase(), text: text};
  } catch (e) {
    return {ok: false, code: 400,
            error: 'click failed: ' + String((e && e.message) || e)};
  }
})())JS";

constexpr char kTypeScript[] = R"JS((function () {
  try {
    var el = document.querySelector(__SELECTOR__);
    if (!el) {
      return {ok: false, code: 404, error: 'selector matched no element'};
    }
    var tag = el.tagName;
    var text = __TEXT__;
    el.scrollIntoView({block: 'center', inline: 'center'});
    if (tag === 'INPUT' || tag === 'TEXTAREA') {
      if (tag === 'INPUT' && el.type === 'file') {
        return {ok: false, code: 409, error: 'file inputs are not supported'};
      }
      if (tag === 'INPUT' && el.type === 'password') {
        return {ok: false, code: 403, error: 'password inputs are not accessible'};
      }
      el.focus();
      var proto = tag === 'TEXTAREA' ? HTMLTextAreaElement.prototype
                                     : HTMLInputElement.prototype;
      var descriptor = Object.getOwnPropertyDescriptor(proto, 'value');
      if (descriptor && descriptor.set) {
        descriptor.set.call(el, text);
      } else {
        el.value = text;
      }
    } else if (el.isContentEditable) {
      el.focus();
      el.textContent = text;
    } else {
      return {ok: false, code: 409,
              error: 'element does not accept text input'};
    }
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
    var length = typeof el.value === 'string'
        ? el.value.length
        : (el.textContent || '').length;
    return {ok: true, typed: true, tag: tag.toLowerCase(), length: length};
  } catch (e) {
    return {ok: false, code: 400,
            error: 'type failed: ' + String((e && e.message) || e)};
  }
})())JS";

constexpr char kScrollScript[] = R"JS((function () {
  try {
    window.scrollBy(0, __DY__);
    var doc = document.scrollingElement || document.documentElement;
    return {
      ok: true,
      scroll_x: Math.round(window.scrollX),
      scroll_y: Math.round(window.scrollY),
      scroll_height: Math.round((doc && doc.scrollHeight) || 0),
      viewport_height: Math.round(window.innerHeight || 0)
    };
  } catch (e) {
    return {ok: false, code: 400,
            error: 'scroll failed: ' + String((e && e.message) || e)};
  }
})())JS";

constexpr char kWaitForPollScript[] = R"JS((function () {
  try {
    return document.querySelector(__SELECTOR__) ? 'found' : 'missing';
  } catch (e) {
    return 'invalid';
  }
})())JS";

constexpr char kSnapshotScript[] = R"JS((function () {
  try {
    var limit = 16384;
    var body = document.body;
    var text = body ? (body.innerText || '') : '';
    text = text.replace(/\r\n?/g, '\n');
    var truncated = text.length > limit;
    if (truncated) {
      text = text.slice(0, limit);
    }
    var headings = [];
    var nodes = document.querySelectorAll('h1, h2, h3');
    for (var i = 0; i < nodes.length && headings.length < 40; i++) {
      var heading = (nodes[i].innerText || '').replace(/\s+/g, ' ').trim();
      if (!heading) {
        continue;
      }
      if (heading.length > 120) {
        heading = heading.slice(0, 120);
      }
      headings.push(nodes[i].tagName.toLowerCase() + ': ' + heading);
    }
    return {
      ok: true,
      title: document.title,
      url: location.href,
      text: text,
      text_length: text.length,
      truncated: truncated,
      heading_count: nodes.length,
      headings: headings
    };
  } catch (e) {
    return {ok: false, code: 500,
            error: 'snapshot failed: ' + String((e && e.message) || e)};
  }
})())JS";

constexpr char kAutofillPasswordScript[] = R"JS((function () {
  try {
    function setValue(el, value) {
      el.focus();
      var proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype
                                            : HTMLInputElement.prototype;
      var descriptor = Object.getOwnPropertyDescriptor(proto, 'value');
      if (descriptor && descriptor.set) {
        descriptor.set.call(el, value);
      } else {
        el.value = value;
      }
      el.dispatchEvent(new Event('input', {bubbles: true}));
      el.dispatchEvent(new Event('change', {bubbles: true}));
    }
    var password = document.querySelector('input[type=password]');
    if (!password) {
      return {ok: true, filled: false, fields: 0};
    }
    var username = document.querySelector(
        'input[autocomplete=username], input[type=email], ' +
        'input[name*=user i], input[id*=user i], ' +
        'input[name*=email i], input[id*=email i], input[type=text]');
    var fields = 0;
    if (username && username !== password) {
      setValue(username, __USERNAME__);
      fields++;
    }
    setValue(password, __PASSWORD__);
    fields++;
    return {ok: true, filled: true, fields: fields};
  } catch (e) {
    // Never include the exception text: a page-controlled setter could echo
    // the credential value into an error message.
    return {ok: false, code: 500, error: 'autofill failed'};
  }
})())JS";

// The MCP contract in this repo uses "return expression" in examples, while
// Chromium's ExecuteJavaScript takes a script whose completion value is the
// result. Accept both forms: strip a single leading `return ` and evaluate the
// remaining expression.
std::string NormalizeScriptExpression(const std::string& script) {
  std::string expression = script;
  const std::string_view trimmed =
      base::TrimWhitespaceASCII(expression, base::TRIM_LEADING);
  constexpr std::string_view kReturnPrefix = "return ";
  if (base::StartsWith(trimmed, kReturnPrefix,
                       base::CompareCase::SENSITIVE)) {
    expression = std::string(trimmed.substr(kReturnPrefix.size()));
  }
  return expression;
}

void StartMcpHttpServer(McpHttpServer* http_server) {
  http_server->StartAndReport();
}

std::optional<std::string> GetString(const base::DictValue& arguments,
                                     std::string_view key) {
  const std::string* value = arguments.FindString(key);
  if (!value) {
    return std::nullopt;
  }
  return *value;
}

std::optional<int32_t> GetTabId(const base::DictValue& arguments) {
  if (const std::optional<int> id = arguments.FindInt("tab_id");
      id.has_value()) {
    if (*id > 0) {
      return static_cast<int32_t>(*id);
    }
    return std::nullopt;
  }

  const std::string* text = arguments.FindString("tab_id");
  if (!text) {
    return std::nullopt;
  }
  int parsed = 0;
  if (!base::StringToInt(*text, &parsed) || parsed <= 0) {
    return std::nullopt;
  }
  return static_cast<int32_t>(parsed);
}

// Reads the human-only incognito access switch from Local State on every call,
// so a change in chrome://settings applies to the next MCP request without a
// browser restart. The preference is never exposed as an MCP tool.
bool IncognitoAccessEnabled() {
  if (!g_browser_process) {
    return false;
  }
  PrefService* local_state = g_browser_process->local_state();
  if (!local_state) {
    return false;
  }
  const PrefService::Preference* pref =
      local_state->FindPreference(prefs::kIncognitoAccess);
  return pref && pref->GetValue()->is_bool() && pref->GetValue()->GetBool();
}

bool IsVisibleNormalWindow(BrowserWindowInterface* browser) {
  return browser && browser->GetType() == BrowserWindowInterface::TYPE_NORMAL &&
         browser->GetWindow() && browser->GetWindow()->IsVisible();
}

bool IsNormalBrowser(BrowserWindowInterface* browser) {
  if (!IsVisibleNormalWindow(browser)) {
    return false;
  }
  Profile* profile = browser->GetProfile();
  return profile && !profile->IsOffTheRecord();
}

// A browser the MCP may target: a normal profile window, or an off-the-record
// window only while the human incognito-access preference is on.
bool IsTargetableBrowser(BrowserWindowInterface* browser) {
  if (!IsVisibleNormalWindow(browser)) {
    return false;
  }
  Profile* profile = browser->GetProfile();
  if (!profile) {
    return false;
  }
  return !profile->IsOffTheRecord() || IncognitoAccessEnabled();
}

bool IsNormalTab(tabs::TabInterface* tab) {
  if (!tab) {
    return false;
  }
  Profile* profile = tab->GetProfile();
  if (!profile || profile->IsOffTheRecord()) {
    return false;
  }
  content::WebContents* contents = tab->GetContents();
  if (!contents) {
    return false;
  }
  BrowserWindowInterface* browser =
      GlobalBrowserCollection::GetInstance()->FindBrowserWithTab(contents);
  return IsNormalBrowser(browser);
}

bool IsTargetableTab(tabs::TabInterface* tab) {
  if (!tab) {
    return false;
  }
  Profile* profile = tab->GetProfile();
  if (!profile) {
    return false;
  }
  if (profile->IsOffTheRecord() && !IncognitoAccessEnabled()) {
    return false;
  }
  content::WebContents* contents = tab->GetContents();
  if (!contents) {
    return false;
  }
  BrowserWindowInterface* browser =
      GlobalBrowserCollection::GetInstance()->FindBrowserWithTab(contents);
  return IsTargetableBrowser(browser);
}

BrowserWindowInterface* FindNormalBrowser() {
  auto* collection = GlobalBrowserCollection::GetInstance();
  BrowserWindowInterface* last_active = collection->GetLastActiveBrowser();
  if (IsNormalBrowser(last_active)) {
    return last_active;
  }

  BrowserWindowInterface* normal = nullptr;
  collection->ForEach(
      [&normal](BrowserWindowInterface* browser) {
        if (IsNormalBrowser(browser)) {
          normal = browser;
          return false;
        }
        return true;
      },
      BrowserCollection::Order::kCreation);
  return normal;
}

// Like FindNormalBrowser, but includes off-the-record windows when the human
// incognito-access preference is on. Used only by tab-targeting tools.
BrowserWindowInterface* FindTargetableBrowser() {
  auto* collection = GlobalBrowserCollection::GetInstance();
  BrowserWindowInterface* last_active = collection->GetLastActiveBrowser();
  if (IsTargetableBrowser(last_active)) {
    return last_active;
  }

  BrowserWindowInterface* targetable = nullptr;
  collection->ForEach(
      [&targetable](BrowserWindowInterface* browser) {
        if (IsTargetableBrowser(browser)) {
          targetable = browser;
          return false;
        }
        return true;
      },
      BrowserCollection::Order::kCreation);
  return targetable;
}

tabs::TabInterface* GetTabById(int32_t id) {
  if (id <= 0) {
    return nullptr;
  }
  return tabs::TabInterface::Handle(id).Get();
}

tabs::TabInterface* GetActiveNormalTab() {
  BrowserWindowInterface* browser = FindNormalBrowser();
  if (!browser || !browser->GetTabStripModel()) {
    return nullptr;
  }
  return browser->GetTabStripModel()->GetActiveTab();
}

tabs::TabInterface* GetActiveTargetableTab() {
  BrowserWindowInterface* browser = FindTargetableBrowser();
  if (!browser || !browser->GetTabStripModel()) {
    return nullptr;
  }
  return browser->GetTabStripModel()->GetActiveTab();
}

Profile* GetNormalProfile() {
  BrowserWindowInterface* browser = FindNormalBrowser();
  return browser ? browser->GetProfile() : nullptr;
}

// Prefers the active normal tab when it already shows `url`, then any normal
// tab with the same exact URL, then any normal tab with the same origin.
tabs::TabInterface* FindNormalTabForUrl(const GURL& url, int32_t* out_tab_id) {
  tabs::TabInterface* active = GetActiveNormalTab();
  if (IsNormalTab(active) && active->GetURL() == url) {
    *out_tab_id = active->GetHandle().raw_value();
    return active;
  }

  tabs::TabInterface* exact = nullptr;
  int32_t exact_id = 0;
  tabs::TabInterface* origin = nullptr;
  int32_t origin_id = 0;
  GlobalBrowserCollection::GetInstance()->ForEach(
      [&](BrowserWindowInterface* browser) {
        if (!IsNormalBrowser(browser)) {
          return true;
        }
        TabStripModel* model = browser->GetTabStripModel();
        if (!model) {
          return true;
        }
        for (int i = 0; i < model->count(); ++i) {
          tabs::TabInterface* tab = model->GetTabAtIndex(i);
          if (!IsNormalTab(tab)) {
            continue;
          }
          const int32_t id = tab->GetHandle().raw_value();
          if (!exact && tab->GetURL() == url) {
            exact = tab;
            exact_id = id;
          } else if (!origin && tab->GetURL().DeprecatedGetOriginAsURL() ==
                                     url.DeprecatedGetOriginAsURL()) {
            origin = tab;
            origin_id = id;
          }
        }
        return true;
      },
      BrowserCollection::Order::kCreation);

  if (exact) {
    *out_tab_id = exact_id;
    return exact;
  }
  if (origin) {
    *out_tab_id = origin_id;
    return origin;
  }
  return nullptr;
}

bookmarks::BookmarkModel* GetBookmarkModel(Profile* profile) {
  if (!profile || profile->IsOffTheRecord()) {
    return nullptr;
  }
  return BookmarkModelFactory::GetForBrowserContext(profile);
}

void AppendBookmarkEntries(const bookmarks::BookmarkNode* node,
                           int64_t bookmark_bar_id,
                           base::ListValue* out) {
  for (const auto& child : node->children()) {
    if (out->size() >= kMaxBookmarkRows) {
      return;
    }
    if (child->is_url()) {
      const bookmarks::BookmarkNode* parent = child->parent();
      std::string folder;
      if (parent && parent->id() == bookmark_bar_id) {
        // Match the reference contract's label for the bookmarks bar.
        folder = "Bookmarks bar";
      } else if (parent) {
        folder = base::UTF16ToUTF8(parent->GetTitle());
      }
      base::DictValue entry;
      entry.Set("id", base::NumberToString(child->id()));
      entry.Set("name", base::UTF16ToUTF8(child->GetTitle()));
      entry.Set("url", child->url().spec());
      entry.Set("folder", std::move(folder));
      out->Append(std::move(entry));
    } else if (child->is_folder()) {
      AppendBookmarkEntries(child.get(), bookmark_bar_id, out);
    }
  }
}

std::optional<int64_t> GetBookmarkId(const base::DictValue& arguments) {
  const std::string* id = arguments.FindString("id");
  if (!id || id->empty()) {
    return std::nullopt;
  }
  int64_t value = 0;
  if (!base::StringToInt64(*id, &value) || value <= 0) {
    return std::nullopt;
  }
  return value;
}

base::FilePath GetDefaultDownloadDirectory(Profile* profile) {
  base::FilePath path;
  if (DownloadPrefs* prefs = DownloadPrefs::FromBrowserContext(profile)) {
    path = prefs->DownloadPath();
  }
  if (path.empty()) {
    path = DownloadPrefs::GetDefaultDownloadDirectory();
  }
  return path;
}

// Accepts a relative path below the default download directory. Absolute
// paths, parent references, and empty components are rejected before the path
// is joined, so a caller cannot escape the directory.
bool SafeDownloadPath(std::string_view filename, base::FilePath* out) {
  if (filename.empty() || filename.size() > 1024 ||
      filename.find('\0') != std::string_view::npos) {
    return false;
  }
  const base::FilePath relative =
      base::FilePath::FromUTF8Unsafe(std::string(filename));
  if (relative.empty() || relative.IsAbsolute() ||
      relative.ReferencesParent()) {
    return false;
  }
  for (const auto& component : relative.GetComponents()) {
    if (component.empty() || component == FILE_PATH_LITERAL(".") ||
        component == FILE_PATH_LITERAL("..")) {
      return false;
    }
  }
  *out = relative;
  return true;
}

base::DictValue ListTargetableTabs() {
  base::ListValue tabs;
  GlobalBrowserCollection::GetInstance()->ForEach(
      [&tabs](BrowserWindowInterface* browser) {
        if (!IsTargetableBrowser(browser)) {
          return true;
        }
        TabStripModel* model = browser->GetTabStripModel();
        if (!model) {
          return true;
        }

        content::WebContents* active = model->GetActiveWebContents();
        for (int i = 0; i < model->count(); ++i) {
          tabs::TabInterface* tab = model->GetTabAtIndex(i);
          if (!IsTargetableTab(tab)) {
            continue;
          }
          content::WebContents* contents = tab->GetContents();
          base::DictValue entry;
          entry.Set("id", tab->GetHandle().raw_value());
          entry.Set("title", base::UTF16ToUTF8(tab->GetTitle()));
          entry.Set("url", tab->GetURL().spec());
          entry.Set("active", contents == active);
          tabs.Append(std::move(entry));
        }
        return true;
      },
      BrowserCollection::Order::kCreation);

  base::DictValue result;
  result.Set("tabs", std::move(tabs));
  return result;
}

int CountTargetableTabs() {
  int count = 0;
  GlobalBrowserCollection::GetInstance()->ForEach(
      [&count](BrowserWindowInterface* browser) {
        if (IsTargetableBrowser(browser) && browser->GetTabStripModel()) {
          count += browser->GetTabStripModel()->count();
        }
        return true;
      },
      BrowserCollection::Order::kCreation);
  return count;
}

}  // namespace

PasswordFillRequest::PasswordFillRequest(CredentialsCallback callback)
    : callback_(std::move(callback)) {}

PasswordFillRequest::~PasswordFillRequest() = default;

void PasswordFillRequest::Start(
    scoped_refptr<password_manager::PasswordStoreInterface> store,
    const GURL& url) {
  if (!store) {
    base::SequencedTaskRunner::GetCurrentDefault()->PostTask(
        FROM_HERE, base::BindOnce(std::move(callback_), std::u16string(),
                                  std::u16string()));
    return;
  }

  // An HTML form's signon realm is the origin with an empty path, query, and
  // fragment. Build it explicitly so this does not depend on a password
  // manager utility that is private to its component target.
  GURL::Replacements replacements;
  replacements.ClearUsername();
  replacements.ClearPassword();
  replacements.ClearQuery();
  replacements.ClearRef();
  replacements.SetPathStr("");
  const std::string signon_realm = url.ReplaceComponents(replacements).spec();

  store->GetLogins(
      password_manager::PasswordFormDigest(
          password_manager::PasswordForm::Scheme::kHtml, signon_realm, url),
      weak_factory_.GetWeakPtr());
}

void PasswordFillRequest::OnGetPasswordStoreResultsOrErrorFrom(
    password_manager::PasswordStoreInterface* store,
    base::expected<std::vector<password_manager::StoredCredential>,
                   password_manager::PasswordStoreBackendError>
        results_or_error) {
  std::u16string username;
  std::u16string password;
  if (results_or_error.has_value()) {
    for (const password_manager::StoredCredential& credential :
         *results_or_error) {
      if (credential.blocked_by_user || credential.password_value.empty()) {
        continue;
      }
      username = credential.username_value;
      password = credential.password_value.value();
      break;
    }
  }

  // The consumer is owned by McpServer and is destroyed by this callback's
  // continuation. Post a fresh task so it is not deleted while this virtual
  // method is still on the stack.
  base::SequencedTaskRunner::GetCurrentDefault()->PostTask(
      FROM_HERE, base::BindOnce(std::move(callback_), std::move(username),
                                std::move(password)));
}

McpServer::McpServer() {
  const std::vector<uint8_t> bytes = base::RandBytesAsVector(32);
  token_ = base::HexEncodeLower(base::as_byte_span(bytes));
}

McpServer::~McpServer() {
  Shutdown();
}

bool McpServer::Start() {
  if (thread_) {
    return true;
  }

  thread_ = std::make_unique<base::Thread>("MemoryBrowserMcp");
  base::Thread::Options options;
  options.message_pump_type = base::MessagePumpType::IO;
  if (!thread_->StartWithOptions(std::move(options))) {
    LOG(ERROR) << "MemoryBrowser MCP: failed to start the IO thread";
    thread_.reset();
    return false;
  }

  // The HTTP object lives on the IO thread. Its StartAndReport() posts the
  // assigned port back to this UI thread, where mcp.json is written.
  http_server_.emplace(thread_->task_runner(),
                       base::SequencedTaskRunner::GetCurrentDefault(),
                       weak_factory_.GetWeakPtr(), token_);
  http_server_.PostTaskWithThisObject(base::BindOnce(&StartMcpHttpServer));
  return true;
}

void McpServer::Shutdown() {
  weak_factory_.InvalidateWeakPtrs();
  pending_evals_.clear();
  pending_navigations_.clear();
  pending_wait_fors_.clear();
  pending_screenshots_.clear();
  pending_downloads_.clear();
  pending_password_fills_.clear();
  pending_password_replies_.clear();
  history_task_tracker_.TryCancelAll();
  if (!http_server_.is_null()) {
    http_server_.Reset();
  }
  if (thread_) {
    thread_->Stop();
    thread_.reset();
  }
  endpoint_url_.clear();
}

void McpServer::OnHttpServerStarted(int port) {
  if (port <= 0) {
    LOG(ERROR) << "MemoryBrowser MCP: server did not start";
    return;
  }
  endpoint_url_ = base::StringPrintf("http://127.0.0.1:%d/mcp", port);
  // mcp.json is blocking file I/O; never call CreateTemporaryFileInDir on the
  // UI thread (it trips AssertBlockingAllowed in debug builds).
  base::ThreadPool::PostTask(
      FROM_HERE, {base::MayBlock(), base::TaskPriority::USER_BLOCKING},
      base::BindOnce(&McpServer::WriteConfigFile, endpoint_url_, token_));
  LOG(INFO) << "MemoryBrowser MCP listening on " << endpoint_url_;
}

void McpServer::HandleToolCall(std::string tool,
                               base::DictValue arguments,
                               ToolReply reply) {
  if (tool == "tabs_list") {
    HandleTabsList(std::move(reply));
    return;
  }
  if (tool == "tabs_open") {
    HandleTabsOpen(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "tabs_close") {
    HandleTabsClose(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "tabs_select") {
    HandleTabsSelect(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "navigate") {
    HandleNavigate(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "evaluate_script") {
    HandleEvaluateScript(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "click") {
    HandleClick(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "type") {
    HandleType(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "scroll") {
    HandleScroll(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "wait_for") {
    HandleWaitFor(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "snapshot") {
    HandleSnapshot(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "screenshot") {
    HandleScreenshot(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "memory_stats") {
    HandleMemoryStats(std::move(reply));
    return;
  }
  if (tool == "downloads_list") {
    HandleDownloadsList(std::move(reply));
    return;
  }
  if (tool == "download") {
    HandleDownload(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "bookmarks_list") {
    HandleBookmarksList(std::move(reply));
    return;
  }
  if (tool == "bookmarks_create") {
    HandleBookmarksCreate(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "bookmarks_update") {
    HandleBookmarksUpdate(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "bookmarks_delete") {
    HandleBookmarksDelete(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "history_search") {
    HandleHistorySearch(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "cookies_metadata") {
    HandleCookiesMetadata(std::move(reply));
    return;
  }
  if (tool == "autofill_password") {
    HandleAutofillPassword(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "memory_freeze") {
    HandleMemoryFreeze(std::move(arguments), std::move(reply));
    return;
  }
  if (tool == "memory_discard") {
    HandleMemoryDiscard(std::move(arguments), std::move(reply));
    return;
  }
  std::move(reply).Run(ToolResult::Error(404, "unknown tool"));
}

void McpServer::HandleTabsList(ToolReply reply) {
  std::move(reply).Run(ToolResult::Ok(ListTargetableTabs()));
}

void McpServer::HandleTabsOpen(base::DictValue arguments, ToolReply reply) {
  if (arguments.FindBool("incognito").value_or(false)) {
    std::move(reply).Run(ToolResult::Error(
        403, "opening incognito tabs is not available over MCP"));
    return;
  }

  const std::optional<std::string> url_string = GetString(arguments, "url");
  if (!url_string.has_value() || url_string->empty()) {
    std::move(reply).Run(ToolResult::Error(400, "url is required"));
    return;
  }

  const GURL url(*url_string);
  if (!IsAllowedNavigationUrl(url)) {
    std::move(reply).Run(
        ToolResult::Error(403, "only http and https URLs are allowed"));
    return;
  }

  BrowserWindowInterface* browser = FindNormalBrowser();
  if (!browser) {
    std::move(reply).Run(
        ToolResult::Error(503, "no normal browser window is open"));
    return;
  }

  // Add the tab to the existing window. A programmatically created second
  // window is not shown/activated reliably enough for its contents to commit,
  // while AddAndReturnTabAt in a live window is the same path the tab strip
  // uses for user navigations.
  content::WebContents* contents =
      chrome::AddAndReturnTabAt(browser, url, -1, true);
  if (!contents) {
    std::move(reply).Run(ToolResult::Error(500, "failed to open the tab"));
    return;
  }
  tabs::TabInterface* tab = tabs::TabInterface::MaybeGetFromContents(contents);
  if (!tab) {
    std::move(reply).Run(ToolResult::Error(500, "failed to resolve the tab"));
    return;
  }
  BeginNavigation(contents, tab->GetHandle().raw_value(), url,
                  std::move(reply));
}

void McpServer::HandleTabsClose(base::DictValue arguments, ToolReply reply) {
  const std::optional<int32_t> tab_id = GetTabId(arguments);
  if (!arguments.contains("tab_id") || !tab_id.has_value()) {
    std::move(reply).Run(ToolResult::Error(400, "tab_id is required"));
    return;
  }

  tabs::TabInterface* tab = GetTabById(*tab_id);
  if (!tab) {
    std::move(reply).Run(ToolResult::Error(404, "tab not found"));
    return;
  }
  if (!IsTargetableTab(tab)) {
    std::move(reply).Run(ToolResult::Error(
        403, "incognito and non-normal tabs are inaccessible"));
    return;
  }

  content::WebContents* contents = tab->GetContents();
  BrowserWindowInterface* browser =
      contents ? GlobalBrowserCollection::GetInstance()->FindBrowserWithTab(
                     contents)
               : nullptr;
  TabStripModel* model = browser ? browser->GetTabStripModel() : nullptr;
  const int index =
      model ? model->GetIndexOfWebContents(contents) : TabStripModel::kNoTab;
  if (!model || index == TabStripModel::kNoTab) {
    std::move(reply).Run(ToolResult::Error(404, "tab not found"));
    return;
  }

  // The tab and its WebContents are destroyed synchronously by this call, so
  // only the id captured above is used afterwards.
  model->CloseWebContentsAt(
      index, CLOSE_USER_GESTURE | CLOSE_CREATE_HISTORICAL_TAB);

  base::DictValue result;
  result.Set("closed", true);
  result.Set("tab_id", *tab_id);
  std::move(reply).Run(ToolResult::Ok(std::move(result)));
}

void McpServer::HandleTabsSelect(base::DictValue arguments, ToolReply reply) {
  const std::optional<int32_t> tab_id = GetTabId(arguments);
  if (!arguments.contains("tab_id") || !tab_id.has_value()) {
    std::move(reply).Run(ToolResult::Error(400, "tab_id is required"));
    return;
  }

  tabs::TabInterface* tab = GetTabById(*tab_id);
  if (!tab) {
    std::move(reply).Run(ToolResult::Error(404, "tab not found"));
    return;
  }
  if (!IsTargetableTab(tab)) {
    std::move(reply).Run(ToolResult::Error(
        403, "incognito and non-normal tabs are inaccessible"));
    return;
  }

  content::WebContents* contents = tab->GetContents();
  BrowserWindowInterface* browser =
      contents ? GlobalBrowserCollection::GetInstance()->FindBrowserWithTab(
                     contents)
               : nullptr;
  TabStripModel* model = browser ? browser->GetTabStripModel() : nullptr;
  const int index =
      model ? model->GetIndexOfWebContents(contents) : TabStripModel::kNoTab;
  if (!model || index == TabStripModel::kNoTab) {
    std::move(reply).Run(ToolResult::Error(404, "tab not found"));
    return;
  }
  if (model->GetActiveWebContents() != contents) {
    model->ActivateTabAt(index);
  }

  base::DictValue result;
  result.Set("selected", true);
  result.Set("tab_id", tab->GetHandle().raw_value());
  result.Set("url", tab->GetURL().spec());
  result.Set("title", base::UTF16ToUTF8(tab->GetTitle()));
  std::move(reply).Run(ToolResult::Ok(std::move(result)));
}

void McpServer::HandleNavigate(base::DictValue arguments, ToolReply reply) {
  const std::optional<std::string> url_string = GetString(arguments, "url");
  if (!url_string.has_value() || url_string->empty()) {
    std::move(reply).Run(ToolResult::Error(400, "url is required"));
    return;
  }

  const GURL url(*url_string);
  if (!IsAllowedNavigationUrl(url)) {
    std::move(reply).Run(
        ToolResult::Error(403, "only http and https URLs are allowed"));
    return;
  }

  const bool has_tab_id = arguments.contains("tab_id");
  const std::optional<int32_t> tab_id = GetTabId(arguments);
  if (has_tab_id && !tab_id.has_value()) {
    std::move(reply).Run(ToolResult::Error(400, "tab_id is invalid"));
    return;
  }
  tabs::TabInterface* tab =
      tab_id.has_value() ? GetTabById(*tab_id) : GetActiveTargetableTab();
  if (!tab) {
    std::move(reply).Run(ToolResult::Error(404, "tab not found"));
    return;
  }
  if (!IsTargetableTab(tab)) {
    std::move(reply).Run(ToolResult::Error(
        403, "incognito and non-normal tabs are inaccessible"));
    return;
  }

  content::WebContents* contents = tab->GetContents();
  if (!contents) {
    std::move(reply).Run(ToolResult::Error(404, "tab not found"));
    return;
  }

  BrowserWindowInterface* browser =
      GlobalBrowserCollection::GetInstance()->FindBrowserWithTab(contents);
  TabStripModel* model = browser ? browser->GetTabStripModel() : nullptr;
  if (model) {
    const int index = model->GetIndexOfWebContents(contents);
    if (index != TabStripModel::kNoTab &&
        model->GetActiveWebContents() != contents) {
      model->ActivateTabAt(index);
    }
  }

  // This is the same entry point CDP's Page.navigate uses: a browser-initiated
  // main-frame load on the tab's NavigationController. The actor/Glic path and
  // the WebContents-level OpenURL path are deliberately not used here.
  content::NavigationController::LoadURLParams params(url);
  params.transition_type = ui::PAGE_TRANSITION_TYPED;
  params.is_renderer_initiated = false;
  contents->GetController().LoadURLWithParams(params);

  BeginNavigation(contents, tab->GetHandle().raw_value(), url,
                  std::move(reply));
}

void McpServer::BeginNavigation(content::WebContents* contents,
                                int32_t tab_id,
                                const GURL& url,
                                ToolReply reply) {
  const uint64_t id = ++next_navigation_id_;
  auto pending = std::make_unique<PendingNavigation>();
  pending->reply = std::move(reply);
  pending->contents = contents->GetWeakPtr();
  pending->tab_id = tab_id;
  pending->target = url;
  const content::NavigationEntry* entry =
      contents->GetController().GetLastCommittedEntry();
  pending->start_entry_id = entry ? entry->GetUniqueID() : 0;
  pending->deadline = base::TimeTicks::Now() + kNavigationTimeout;
  pending->timer.Start(
      FROM_HERE, kNavigationPollInterval,
      base::BindRepeating(&McpServer::OnNavigationPoll,
                          weak_factory_.GetWeakPtr(), id));
  pending_navigations_.emplace(id, std::move(pending));
  OnNavigationPoll(id);
}

void McpServer::OnNavigationPoll(uint64_t id) {
  auto it = pending_navigations_.find(id);
  if (it == pending_navigations_.end()) {
    return;
  }
  PendingNavigation& pending = *it->second;

  if (!pending.contents) {
    CompleteNavigation(id,
                       ToolResult::Error(410, "the tab was closed before the "
                                              "navigation committed"));
    return;
  }

  const base::TimeTicks now = base::TimeTicks::Now();
  const content::NavigationEntry* entry =
      pending.contents->GetController().GetLastCommittedEntry();
  // Only a freshly committed http(s) entry counts. Restricting to http(s) skips
  // a late chrome://newtab/ commit on a tab that was still starting up.
  // Same-document navigations (for example a new #fragment) keep the existing
  // entry id and rewrite its URL, so an exact URL match also counts.
  const bool new_entry =
      entry && entry->GetUniqueID() != pending.start_entry_id;
  const bool same_document_match = entry && entry->GetURL() == pending.target;
  if (entry && (new_entry || same_document_match) &&
      entry->GetURL().SchemeIsHTTPOrHTTPS()) {
    // A network failure commits the browser's error page, which would otherwise
    // look like a successful navigation to the requested URL.
    if (entry->GetPageType() == content::PAGE_TYPE_ERROR) {
      CompleteNavigation(
          id, ToolResult::Error(
                  502, "navigation to " + pending.target.spec() +
                           " failed; the browser committed a network error "
                           "page"));
      return;
    }
    if (pending.committed_at.is_null()) {
      pending.committed_at = now;
    }
    if (!pending.contents->IsLoading() ||
        now - pending.committed_at >= kNavigationSettle) {
      base::DictValue result;
      result.Set("tab_id", pending.tab_id);
      result.Set("url", entry->GetURL().spec());
      result.Set("title",
                 base::UTF16ToUTF8(pending.contents->GetTitle()));
      result.Set("committed", true);
      CompleteNavigation(id, ToolResult::Ok(std::move(result)));
      return;
    }
  }

  if (now >= pending.deadline) {
    std::string message = "navigation to " + pending.target.spec() +
                          " did not commit within 20 seconds";
    if (entry) {
      message += " (the tab is still at " + entry->GetURL().spec() + ")";
    }
    CompleteNavigation(id, ToolResult::Error(504, std::move(message)));
  }
}

void McpServer::CompleteNavigation(uint64_t id, ToolResult result) {
  auto it = pending_navigations_.find(id);
  if (it == pending_navigations_.end()) {
    return;
  }
  std::unique_ptr<PendingNavigation> pending = std::move(it->second);
  pending_navigations_.erase(it);
  pending->timer.Stop();
  std::move(pending->reply).Run(std::move(result));
}

McpServer::ScriptTarget McpServer::ResolveScriptTarget(
    const base::DictValue& arguments) {
  ScriptTarget target;
  const bool has_tab_id = arguments.contains("tab_id");
  const std::optional<int32_t> tab_id = GetTabId(arguments);
  if (has_tab_id && !tab_id.has_value()) {
    target.error = ToolResult::Error(400, "tab_id is invalid");
    return target;
  }
  tabs::TabInterface* tab =
      tab_id.has_value() ? GetTabById(*tab_id) : GetActiveTargetableTab();
  if (!tab) {
    target.error = ToolResult::Error(404, "tab not found");
    return target;
  }
  if (!IsTargetableTab(tab)) {
    target.error = ToolResult::Error(
        403, "incognito and non-normal tabs are inaccessible");
    return target;
  }

  content::WebContents* contents = tab->GetContents();
  if (!contents) {
    target.error = ToolResult::Error(404, "tab not found");
    return target;
  }
  if (!IsAllowedNavigationUrl(tab->GetURL())) {
    target.error = ToolResult::Error(
        403, "script evaluation is limited to http and https pages");
    return target;
  }
  content::RenderFrameHost* frame = contents->GetPrimaryMainFrame();
  if (!frame || !frame->IsRenderFrameLive()) {
    target.error = ToolResult::Error(503, "the page is not ready");
    return target;
  }

  target.contents = contents;
  target.frame = frame;
  target.tab_id = tab->GetHandle().raw_value();
  return target;
}

void McpServer::HandleEvaluateScript(base::DictValue arguments,
                                     ToolReply reply) {
  const std::optional<std::string> script = GetString(arguments, "script");
  if (!script.has_value() || script->empty()) {
    std::move(reply).Run(ToolResult::Error(400, "script is required"));
    return;
  }
  if (script->size() > kMaxScriptBytes) {
    std::move(reply).Run(ToolResult::Error(413, "script exceeds 64 KiB"));
    return;
  }
  if (IsBlockedScript(*script)) {
    std::move(reply).Run(ToolResult::Error(
        403, "script uses a blocked credential or network API"));
    return;
  }

  ScriptTarget target = ResolveScriptTarget(arguments);
  if (!target.frame) {
    std::move(reply).Run(std::move(*target.error));
    return;
  }

  RunToolScript(target.frame, NormalizeScriptExpression(*script),
                EvalMode::kWrapValue, std::move(reply));
}

void McpServer::HandleClick(base::DictValue arguments, ToolReply reply) {
  const std::optional<std::string> selector = GetString(arguments, "selector");
  if (!selector.has_value() || selector->empty()) {
    std::move(reply).Run(ToolResult::Error(400, "selector is required"));
    return;
  }
  if (selector->size() > kMaxSelectorBytes) {
    std::move(reply).Run(ToolResult::Error(413, "selector exceeds 1 KiB"));
    return;
  }

  ScriptTarget target = ResolveScriptTarget(arguments);
  if (!target.frame) {
    std::move(reply).Run(std::move(*target.error));
    return;
  }

  std::string script = FormatScript(
      kClickScript, {{"__SELECTOR__", JsStringLiteral(*selector)}});
  RunToolScript(target.frame, std::move(script), EvalMode::kToolResult,
                std::move(reply));
}

void McpServer::HandleType(base::DictValue arguments, ToolReply reply) {
  const std::optional<std::string> selector = GetString(arguments, "selector");
  if (!selector.has_value() || selector->empty()) {
    std::move(reply).Run(ToolResult::Error(400, "selector is required"));
    return;
  }
  if (selector->size() > kMaxSelectorBytes) {
    std::move(reply).Run(ToolResult::Error(413, "selector exceeds 1 KiB"));
    return;
  }
  const std::optional<std::string> text = GetString(arguments, "text");
  if (!text.has_value()) {
    std::move(reply).Run(ToolResult::Error(400, "text is required"));
    return;
  }
  if (text->size() > kMaxTypeTextBytes) {
    std::move(reply).Run(ToolResult::Error(413, "text exceeds 4 KiB"));
    return;
  }

  ScriptTarget target = ResolveScriptTarget(arguments);
  if (!target.frame) {
    std::move(reply).Run(std::move(*target.error));
    return;
  }

  std::string script = FormatScript(
      kTypeScript, {{"__SELECTOR__", JsStringLiteral(*selector)},
                    {"__TEXT__", JsStringLiteral(*text)}});
  RunToolScript(target.frame, std::move(script), EvalMode::kToolResult,
                std::move(reply));
}

void McpServer::HandleScroll(base::DictValue arguments, ToolReply reply) {
  const base::Value* dy_value = arguments.Find("dy");
  if (!dy_value) {
    std::move(reply).Run(ToolResult::Error(400, "dy is required"));
    return;
  }
  double dy = 0.0;
  if (dy_value->is_int()) {
    dy = static_cast<double>(dy_value->GetInt());
  } else if (dy_value->is_double()) {
    dy = dy_value->GetDouble();
  } else {
    std::move(reply).Run(ToolResult::Error(400, "dy must be a number"));
    return;
  }
  if (!std::isfinite(dy)) {
    std::move(reply).Run(ToolResult::Error(400, "dy must be a finite number"));
    return;
  }
  dy = std::clamp(dy, -kMaxScrollDelta, kMaxScrollDelta);

  ScriptTarget target = ResolveScriptTarget(arguments);
  if (!target.frame) {
    std::move(reply).Run(std::move(*target.error));
    return;
  }

  std::string script = FormatScript(
      kScrollScript, {{"__DY__", base::StringPrintf("%.0f", dy)}});
  RunToolScript(target.frame, std::move(script), EvalMode::kToolResult,
                std::move(reply));
}

void McpServer::HandleWaitFor(base::DictValue arguments, ToolReply reply) {
  const std::optional<std::string> selector = GetString(arguments, "selector");
  if (!selector.has_value() || selector->empty()) {
    std::move(reply).Run(ToolResult::Error(400, "selector is required"));
    return;
  }
  if (selector->size() > kMaxSelectorBytes) {
    std::move(reply).Run(ToolResult::Error(413, "selector exceeds 1 KiB"));
    return;
  }

  int timeout_ms = kDefaultWaitForTimeoutMs;
  if (arguments.contains("timeout_ms")) {
    const std::optional<int> requested = arguments.FindInt("timeout_ms");
    if (!requested.has_value()) {
      std::move(reply).Run(
          ToolResult::Error(400, "timeout_ms must be an integer"));
      return;
    }
    if (*requested <= 0) {
      std::move(reply).Run(
          ToolResult::Error(400, "timeout_ms must be positive"));
      return;
    }
    timeout_ms = std::min(*requested, kMaxWaitForTimeoutMs);
  }

  ScriptTarget target = ResolveScriptTarget(arguments);
  if (!target.frame) {
    std::move(reply).Run(std::move(*target.error));
    return;
  }

  const uint64_t id = ++next_wait_for_id_;
  auto pending = std::make_unique<PendingWaitFor>();
  pending->reply = std::move(reply);
  pending->contents = target.contents->GetWeakPtr();
  pending->selector = *selector;
  pending->tab_id = target.tab_id;
  pending->started = base::TimeTicks::Now();
  pending->deadline_timer.Start(
      FROM_HERE, base::Milliseconds(timeout_ms),
      base::BindOnce(&McpServer::OnWaitForTimeout,
                     weak_factory_.GetWeakPtr(), id));
  pending->poll_timer.Start(
      FROM_HERE, kWaitForPollInterval,
      base::BindRepeating(&McpServer::PollWaitFor,
                          weak_factory_.GetWeakPtr(), id));
  pending_wait_fors_.emplace(id, std::move(pending));
  PollWaitFor(id);
}

void McpServer::HandleSnapshot(base::DictValue arguments, ToolReply reply) {
  ScriptTarget target = ResolveScriptTarget(arguments);
  if (!target.frame) {
    std::move(reply).Run(std::move(*target.error));
    return;
  }
  RunToolScript(target.frame, kSnapshotScript, EvalMode::kToolResult,
                std::move(reply));
}

void McpServer::HandleScreenshot(base::DictValue arguments, ToolReply reply) {
  ScriptTarget target = ResolveScriptTarget(arguments);
  if (!target.frame) {
    std::move(reply).Run(std::move(*target.error));
    return;
  }

  content::RenderWidgetHostView* view =
      target.contents->GetRenderWidgetHostView();
  if (!view) {
    std::move(reply).Run(ToolResult::Error(503, "the page is not ready"));
    return;
  }
  const gfx::Rect bounds = view->GetViewBounds();
  if (bounds.IsEmpty()) {
    std::move(reply).Run(
        ToolResult::Error(503, "the page has no visible area"));
    return;
  }

  gfx::Size output_size = bounds.size();
  const int longest_side = std::max(output_size.width(), output_size.height());
  if (longest_side > kMaxScreenshotDimension) {
    const double scale =
        static_cast<double>(kMaxScreenshotDimension) / longest_side;
    output_size = gfx::Size(
        std::max(1, static_cast<int>(output_size.width() * scale)),
        std::max(1, static_cast<int>(output_size.height() * scale)));
  }

  const uint64_t id = ++next_screenshot_id_;
  auto pending = std::make_unique<PendingScreenshot>();
  pending->reply = std::move(reply);
  pending->timer.Start(
      FROM_HERE, kScreenshotWaitTimeout,
      base::BindOnce(&McpServer::OnScreenshotTimeout,
                     weak_factory_.GetWeakPtr(), id));
  pending_screenshots_.emplace(id, std::move(pending));

  view->CopyFromSurface(
      gfx::Rect(), output_size, kScreenshotCopyTimeout,
      base::BindPostTask(
          base::SequencedTaskRunner::GetCurrentDefault(),
          base::BindOnce(&McpServer::OnScreenshotResult,
                         weak_factory_.GetWeakPtr(), id)));
}

void McpServer::RunToolScript(content::RenderFrameHost* frame,
                              std::string script,
                              EvalMode mode,
                              ToolReply reply) {
  const uint64_t call_id = ++next_eval_id_;
  auto pending = std::make_unique<PendingEval>();
  pending->reply = std::move(reply);
  pending->mode = mode;
  pending->timer.Start(
      FROM_HERE, kEvalTimeout,
      base::BindOnce(&McpServer::OnEvalTimeout,
                     weak_factory_.GetWeakPtr(), call_id));
  pending_evals_.emplace(call_id, std::move(pending));

  frame->ExecuteJavaScriptInIsolatedWorld(
      base::UTF8ToUTF16(script),
      base::BindOnce(&McpServer::OnEvalResult,
                     weak_factory_.GetWeakPtr(), call_id),
      kMcpIsolatedWorldId);
}

void McpServer::PollWaitFor(uint64_t id) {
  auto it = pending_wait_fors_.find(id);
  if (it == pending_wait_fors_.end()) {
    return;
  }
  PendingWaitFor& pending = *it->second;
  if (pending.poll_in_flight) {
    return;
  }

  content::WebContents* contents = pending.contents.get();
  content::RenderFrameHost* frame =
      contents ? contents->GetPrimaryMainFrame() : nullptr;
  if (!contents || !frame || !frame->IsRenderFrameLive()) {
    CompleteWaitFor(
        id, ToolResult::Error(410, "the tab was closed while waiting"));
    return;
  }

  pending.poll_in_flight = true;
  std::string script = FormatScript(
      kWaitForPollScript,
      {{"__SELECTOR__", JsStringLiteral(pending.selector)}});
  frame->ExecuteJavaScriptInIsolatedWorld(
      base::UTF8ToUTF16(script),
      base::BindOnce(&McpServer::OnWaitForPoll,
                     weak_factory_.GetWeakPtr(), id),
      kMcpIsolatedWorldId);
}

void McpServer::OnWaitForPoll(uint64_t id, base::Value value) {
  auto it = pending_wait_fors_.find(id);
  if (it == pending_wait_fors_.end()) {
    return;
  }
  it->second->poll_in_flight = false;

  const std::string* state =
      value.is_string() ? &value.GetString() : nullptr;
  if (state && *state == "found") {
    base::DictValue result;
    result.Set("found", true);
    result.Set("selector", it->second->selector);
    result.Set("tab_id", it->second->tab_id);
    result.Set(
        "waited_ms",
        static_cast<int>(
            (base::TimeTicks::Now() - it->second->started).InMilliseconds()));
    CompleteWaitFor(id, ToolResult::Ok(std::move(result)));
    return;
  }
  if (state && *state == "invalid") {
    CompleteWaitFor(
        id, ToolResult::Error(400, "selector is not a valid CSS selector"));
    return;
  }
  // "missing" (or an unexpected completion value): keep polling until the
  // deadline timer replies.
}

void McpServer::OnWaitForTimeout(uint64_t id) {
  auto it = pending_wait_fors_.find(id);
  if (it == pending_wait_fors_.end()) {
    return;
  }
  const int64_t waited_ms =
      (base::TimeTicks::Now() - it->second->started).InMilliseconds();
  CompleteWaitFor(id, ToolResult::Error(
                          504, base::StringPrintf(
                                   "wait_for timed out after %d ms",
                                   static_cast<int>(waited_ms))));
}

void McpServer::CompleteWaitFor(uint64_t id, ToolResult result) {
  auto it = pending_wait_fors_.find(id);
  if (it == pending_wait_fors_.end()) {
    return;
  }
  std::unique_ptr<PendingWaitFor> pending = std::move(it->second);
  pending_wait_fors_.erase(it);
  pending->poll_timer.Stop();
  pending->deadline_timer.Stop();
  std::move(pending->reply).Run(std::move(result));
}

void McpServer::OnScreenshotResult(
    uint64_t id,
    const content::CopyFromSurfaceResult& result) {
  auto it = pending_screenshots_.find(id);
  if (it == pending_screenshots_.end()) {
    return;
  }
  std::unique_ptr<PendingScreenshot> pending = std::move(it->second);
  pending_screenshots_.erase(it);
  pending->timer.Stop();

  if (!result.has_value() || result->bitmap.drawsNothing() ||
      result->bitmap.width() <= 0 || result->bitmap.height() <= 0) {
    std::move(pending->reply).Run(
        ToolResult::Error(500, "screenshot capture failed"));
    return;
  }

  const SkBitmap& bitmap = result->bitmap;
  const std::optional<std::vector<uint8_t>> png =
      gfx::PNGCodec::EncodeBGRASkBitmap(bitmap, /*discard_transparency=*/true);
  if (!png.has_value()) {
    std::move(pending->reply).Run(
        ToolResult::Error(500, "failed to encode the screenshot"));
    return;
  }
  if (png->size() > kMaxScreenshotPngBytes) {
    std::move(pending->reply).Run(
        ToolResult::Error(413, "screenshot exceeds 2 MiB"));
    return;
  }

  base::DictValue out;
  out.Set("format", "png");
  out.Set("width", bitmap.width());
  out.Set("height", bitmap.height());
  out.Set("bytes", static_cast<int>(png->size()));
  out.Set("data_base64", base::Base64Encode(base::as_byte_span(*png)));
  std::move(pending->reply).Run(ToolResult::Ok(std::move(out)));
}

void McpServer::OnScreenshotTimeout(uint64_t id) {
  auto it = pending_screenshots_.find(id);
  if (it == pending_screenshots_.end()) {
    return;
  }
  std::unique_ptr<PendingScreenshot> pending = std::move(it->second);
  pending_screenshots_.erase(it);
  std::move(pending->reply).Run(
      ToolResult::Error(504, "screenshot timed out"));
}

void McpServer::HandleMemoryStats(ToolReply reply) {
  int renderer_count = 0;
  for (auto it = content::RenderProcessHost::AllHostsIterator();
       !it.IsAtEnd(); it.Advance()) {
    content::RenderProcessHost* host = it.GetCurrentValue();
    if (host && host->IsInitializedAndNotDead()) {
      ++renderer_count;
    }
  }

  base::DictValue result;
  result.Set("renderer_count", renderer_count);
  result.Set("tab_count", CountTargetableTabs());
  result.Set("v8_cap_mb", kV8HeapLimitMb);
  std::move(reply).Run(ToolResult::Ok(std::move(result)));
}

void McpServer::HandleDownloadsList(ToolReply reply) {
  Profile* profile = GetNormalProfile();
  if (!profile) {
    std::move(reply).Run(
        ToolResult::Error(503, "no normal browser profile is available"));
    return;
  }
  content::DownloadManager* manager = profile->GetDownloadManager();
  if (!manager) {
    std::move(reply).Run(
        ToolResult::Error(503, "the download manager is not available"));
    return;
  }

  content::DownloadManager::DownloadVector items;
  manager->GetAllDownloads(&items);
  std::set<std::string> names;
  for (const auto& item : items) {
    if (!item) {
      continue;
    }
    if (names.size() >= kMaxDownloadRows) {
      break;
    }
    base::FilePath path = item->GetTargetFilePath();
    if (path.empty()) {
      path = item->GetFullPath();
    }
    const std::string name = path.BaseName().AsUTF8Unsafe();
    if (!name.empty() && name != "." && name != "..") {
      names.insert(name);
    }
  }

  base::ListValue files;
  for (const std::string& name : names) {
    files.Append(name);
  }
  base::DictValue result;
  result.Set("files", std::move(files));
  std::move(reply).Run(ToolResult::Ok(std::move(result)));
}

void McpServer::HandleDownload(base::DictValue arguments, ToolReply reply) {
  if (arguments.FindBool("incognito").value_or(false)) {
    std::move(reply).Run(
        ToolResult::Error(403, "incognito is not available"));
    return;
  }

  const std::optional<std::string> url_string = GetString(arguments, "url");
  if (!url_string.has_value() || url_string->empty()) {
    std::move(reply).Run(ToolResult::Error(400, "url is required"));
    return;
  }
  const GURL url(*url_string);
  if (!IsAllowedNavigationUrl(url)) {
    std::move(reply).Run(
        ToolResult::Error(403, "only http and https URLs are allowed"));
    return;
  }

  Profile* profile = GetNormalProfile();
  if (!profile) {
    std::move(reply).Run(
        ToolResult::Error(503, "no normal browser profile is available"));
    return;
  }
  content::DownloadManager* manager = profile->GetDownloadManager();
  if (!manager) {
    std::move(reply).Run(
        ToolResult::Error(503, "the download manager is not available"));
    return;
  }

  const base::FilePath download_dir = GetDefaultDownloadDirectory(profile);
  if (download_dir.empty()) {
    std::move(reply).Run(
        ToolResult::Error(503, "the default download directory is unavailable"));
    return;
  }

  std::string filename;
  if (const std::optional<std::string> requested =
          GetString(arguments, "filename");
      requested.has_value() && !requested->empty()) {
    filename = *requested;
  } else {
    filename = url.ExtractFileName();
  }
  if (filename.empty()) {
    filename = "download";
  }

  base::FilePath relative;
  if (!SafeDownloadPath(filename, &relative)) {
    std::move(reply).Run(ToolResult::Error(
        400, "filename escapes the default download directory"));
    return;
  }
  const base::FilePath target_path = download_dir.Append(relative);

  const uint64_t id = ++next_download_id_;
  auto pending = std::make_unique<PendingDownload>();
  pending->reply = std::move(reply);
  pending->manager = manager;
  pending->deadline = base::TimeTicks::Now() + kDownloadTimeout;
  pending->timer.Start(
      FROM_HERE, kDownloadPollInterval,
      base::BindRepeating(&McpServer::PollDownload,
                          weak_factory_.GetWeakPtr(), id));
  pending_downloads_.emplace(id, std::move(pending));

  auto params = std::make_unique<download::DownloadUrlParameters>(
      url, kMcpDownloadTrafficAnnotation);
  params->set_file_path(target_path);
  params->set_prompt(false);
  params->set_callback(base::BindOnce(&McpServer::OnDownloadStarted,
                                      weak_factory_.GetWeakPtr(), id));
  manager->DownloadUrl(std::move(params), nullptr);
}

void McpServer::OnDownloadStarted(uint64_t id,
                                  download::DownloadItem* item,
                                  download::DownloadInterruptReason reason) {
  auto it = pending_downloads_.find(id);
  if (it == pending_downloads_.end()) {
    return;
  }
  if (!item || reason != download::DOWNLOAD_INTERRUPT_REASON_NONE) {
    CompleteDownload(
        id, ToolResult::Error(502, "the download did not start"));
    return;
  }
  it->second->guid = item->GetGuid();
  if (item->GetTotalBytes() > kMaxDownloadBytes) {
    item->Cancel(/*user_cancel=*/true);
    CompleteDownload(id, ToolResult::Error(400, "download exceeds 500 MB"));
    return;
  }
  PollDownload(id);
}

void McpServer::PollDownload(uint64_t id) {
  auto it = pending_downloads_.find(id);
  if (it == pending_downloads_.end()) {
    return;
  }
  PendingDownload& pending = *it->second;

  download::DownloadItem* item = nullptr;
  if (!pending.guid.empty() && pending.manager) {
    item = pending.manager->GetDownloadByGuid(pending.guid);
  }
  if (!item && !pending.guid.empty()) {
    CompleteDownload(
        id, ToolResult::Error(410, "the download item disappeared"));
    return;
  }

  if (base::TimeTicks::Now() >= pending.deadline) {
    if (item) {
      item->Cancel(/*user_cancel=*/true);
    }
    CompleteDownload(id, ToolResult::Error(504, "download timed out"));
    return;
  }
  if (!item) {
    return;
  }

  const int64_t total = item->GetTotalBytes();
  const int64_t received = item->GetReceivedBytes();
  if (total > kMaxDownloadBytes || received > kMaxDownloadBytes) {
    item->Cancel(/*user_cancel=*/true);
    CompleteDownload(id, ToolResult::Error(400, "download exceeds 500 MB"));
    return;
  }

  switch (item->GetState()) {
    case download::DownloadItem::IN_PROGRESS:
      return;
    case download::DownloadItem::COMPLETE: {
      base::FilePath path = item->GetFullPath();
      if (path.empty()) {
        path = item->GetTargetFilePath();
      }
      if (path.empty()) {
        CompleteDownload(
            id, ToolResult::Error(500, "the download has no target path"));
        return;
      }
      base::DictValue result;
      result.Set("path", path.AsUTF8Unsafe());
      result.Set("size", static_cast<int>(received));
      CompleteDownload(id, ToolResult::Ok(std::move(result)));
      return;
    }
    case download::DownloadItem::CANCELLED:
      CompleteDownload(id, ToolResult::Error(400, "download was cancelled"));
      return;
    case download::DownloadItem::INTERRUPTED:
      CompleteDownload(
          id, ToolResult::Error(
                  502, base::StringPrintf("download interrupted (reason %d)",
                                          static_cast<int>(
                                              item->GetLastReason()))));
      return;
    case download::DownloadItem::MAX_DOWNLOAD_STATE:
      break;
  }
  CompleteDownload(id, ToolResult::Error(500, "download entered an unknown "
                                             "state"));
}

void McpServer::CompleteDownload(uint64_t id, ToolResult result) {
  auto it = pending_downloads_.find(id);
  if (it == pending_downloads_.end()) {
    return;
  }
  std::unique_ptr<PendingDownload> pending = std::move(it->second);
  pending_downloads_.erase(it);
  pending->timer.Stop();
  std::move(pending->reply).Run(std::move(result));
}

void McpServer::HandleBookmarksList(ToolReply reply) {
  Profile* profile = GetNormalProfile();
  if (!profile) {
    std::move(reply).Run(
        ToolResult::Error(503, "no normal browser profile is available"));
    return;
  }
  bookmarks::BookmarkModel* model = GetBookmarkModel(profile);
  if (!model) {
    std::move(reply).Run(
        ToolResult::Error(503, "the bookmark model is not available"));
    return;
  }
  if (!model->loaded()) {
    bookmarks::ScheduleCallbackOnBookmarkModelLoad(
        *model, base::BindOnce(&McpServer::ReplyBookmarksList,
                               weak_factory_.GetWeakPtr(), std::move(reply)));
    return;
  }
  ReplyBookmarksList(std::move(reply));
}

void McpServer::ReplyBookmarksList(ToolReply reply) {
  Profile* profile = GetNormalProfile();
  bookmarks::BookmarkModel* model = GetBookmarkModel(profile);
  if (!model || !model->loaded()) {
    std::move(reply).Run(
        ToolResult::Error(503, "the bookmark model is not ready"));
    return;
  }

  base::ListValue entries;
  const bookmarks::BookmarkNode* bar = model->bookmark_bar_node();
  const int64_t bar_id = bar ? bar->id() : 0;
  if (bar) {
    AppendBookmarkEntries(bar, bar_id, &entries);
  }
  if (model->other_node()) {
    AppendBookmarkEntries(model->other_node(), bar_id, &entries);
  }
  if (model->mobile_node()) {
    AppendBookmarkEntries(model->mobile_node(), bar_id, &entries);
  }

  base::DictValue result;
  result.Set("bookmarks", std::move(entries));
  std::move(reply).Run(ToolResult::Ok(std::move(result)));
}

void McpServer::HandleBookmarksCreate(base::DictValue arguments,
                                      ToolReply reply) {
  if (arguments.FindBool("incognito").value_or(false)) {
    std::move(reply).Run(
        ToolResult::Error(403, "incognito is not available"));
    return;
  }
  Profile* profile = GetNormalProfile();
  if (!profile) {
    std::move(reply).Run(
        ToolResult::Error(503, "no normal browser profile is available"));
    return;
  }
  bookmarks::BookmarkModel* model = GetBookmarkModel(profile);
  if (!model) {
    std::move(reply).Run(
        ToolResult::Error(503, "the bookmark model is not available"));
    return;
  }
  if (!model->loaded()) {
    bookmarks::ScheduleCallbackOnBookmarkModelLoad(
        *model,
        base::BindOnce(&McpServer::ReplyBookmarksCreate,
                       weak_factory_.GetWeakPtr(), std::move(arguments),
                       std::move(reply)));
    return;
  }
  ReplyBookmarksCreate(std::move(arguments), std::move(reply));
}

void McpServer::ReplyBookmarksCreate(base::DictValue arguments,
                                     ToolReply reply) {
  Profile* profile = GetNormalProfile();
  bookmarks::BookmarkModel* model = GetBookmarkModel(profile);
  if (!model || !model->loaded()) {
    std::move(reply).Run(
        ToolResult::Error(503, "the bookmark model is not ready"));
    return;
  }

  const std::optional<std::string> name = GetString(arguments, "name");
  if (!name.has_value() || name->empty()) {
    std::move(reply).Run(ToolResult::Error(400, "name is required"));
    return;
  }
  if (name->size() > kMaxBookmarkTextBytes) {
    std::move(reply).Run(ToolResult::Error(413, "name exceeds 1 KiB"));
    return;
  }
  const std::optional<std::string> url_string = GetString(arguments, "url");
  if (!url_string.has_value() || url_string->empty()) {
    std::move(reply).Run(ToolResult::Error(400, "url is required"));
    return;
  }
  const GURL url(*url_string);
  if (!IsAllowedNavigationUrl(url)) {
    std::move(reply).Run(
        ToolResult::Error(403, "only http and https URLs are allowed"));
    return;
  }

  const bookmarks::BookmarkNode* parent = model->bookmark_bar_node();
  if (!parent) {
    std::move(reply).Run(
        ToolResult::Error(503, "the bookmarks bar is unavailable"));
    return;
  }
  const bookmarks::BookmarkNode* node = model->AddURL(
      parent, parent->children().size(), base::UTF8ToUTF16(*name), url,
      /*meta_info=*/nullptr, /*creation_time=*/std::nullopt,
      /*uuid=*/std::nullopt, /*added_by_user=*/true);
  if (!node) {
    std::move(reply).Run(
        ToolResult::Error(500, "failed to create the bookmark"));
    return;
  }

  base::DictValue result;
  result.Set("id", base::NumberToString(node->id()));
  std::move(reply).Run(ToolResult::Ok(std::move(result)));
}

void McpServer::HandleBookmarksUpdate(base::DictValue arguments,
                                      ToolReply reply) {
  if (arguments.FindBool("incognito").value_or(false)) {
    std::move(reply).Run(
        ToolResult::Error(403, "incognito is not available"));
    return;
  }
  Profile* profile = GetNormalProfile();
  if (!profile) {
    std::move(reply).Run(
        ToolResult::Error(503, "no normal browser profile is available"));
    return;
  }
  bookmarks::BookmarkModel* model = GetBookmarkModel(profile);
  if (!model) {
    std::move(reply).Run(
        ToolResult::Error(503, "the bookmark model is not available"));
    return;
  }
  if (!model->loaded()) {
    bookmarks::ScheduleCallbackOnBookmarkModelLoad(
        *model,
        base::BindOnce(&McpServer::ReplyBookmarksUpdate,
                       weak_factory_.GetWeakPtr(), std::move(arguments),
                       std::move(reply)));
    return;
  }
  ReplyBookmarksUpdate(std::move(arguments), std::move(reply));
}

void McpServer::ReplyBookmarksUpdate(base::DictValue arguments,
                                     ToolReply reply) {
  Profile* profile = GetNormalProfile();
  bookmarks::BookmarkModel* model = GetBookmarkModel(profile);
  if (!model || !model->loaded()) {
    std::move(reply).Run(
        ToolResult::Error(503, "the bookmark model is not ready"));
    return;
  }

  const std::optional<int64_t> id = GetBookmarkId(arguments);
  if (!id.has_value()) {
    std::move(reply).Run(
        ToolResult::Error(400, "id is required and must be a bookmark id"));
    return;
  }
  const bookmarks::BookmarkNode* node = model->GetNodeById(*id);
  if (!node || node->is_permanent_node()) {
    std::move(reply).Run(ToolResult::Error(404, "bookmark not found"));
    return;
  }

  const bool has_name = arguments.contains("name");
  const bool has_url = arguments.contains("url");
  if (!has_name && !has_url) {
    std::move(reply).Run(
        ToolResult::Error(400, "name or url is required"));
    return;
  }

  if (has_name) {
    const std::string* name = arguments.FindString("name");
    if (!name) {
      std::move(reply).Run(ToolResult::Error(400, "name must be a string"));
      return;
    }
    if (name->size() > kMaxBookmarkTextBytes) {
      std::move(reply).Run(ToolResult::Error(413, "name exceeds 1 KiB"));
      return;
    }
    model->SetTitle(node, base::UTF8ToUTF16(*name),
                    bookmarks::metrics::BookmarkEditSource::kOther);
  }
  if (has_url) {
    const std::string* url_string = arguments.FindString("url");
    if (!url_string) {
      std::move(reply).Run(ToolResult::Error(400, "url must be a string"));
      return;
    }
    const GURL url(*url_string);
    if (!IsAllowedNavigationUrl(url)) {
      std::move(reply).Run(
          ToolResult::Error(403, "only http and https URLs are allowed"));
      return;
    }
    model->SetURL(node, url,
                  bookmarks::metrics::BookmarkEditSource::kOther);
  }

  base::DictValue result;
  result.Set("updated", *arguments.FindString("id"));
  std::move(reply).Run(ToolResult::Ok(std::move(result)));
}

void McpServer::HandleBookmarksDelete(base::DictValue arguments,
                                      ToolReply reply) {
  if (arguments.FindBool("incognito").value_or(false)) {
    std::move(reply).Run(
        ToolResult::Error(403, "incognito is not available"));
    return;
  }
  Profile* profile = GetNormalProfile();
  if (!profile) {
    std::move(reply).Run(
        ToolResult::Error(503, "no normal browser profile is available"));
    return;
  }
  bookmarks::BookmarkModel* model = GetBookmarkModel(profile);
  if (!model) {
    std::move(reply).Run(
        ToolResult::Error(503, "the bookmark model is not available"));
    return;
  }
  if (!model->loaded()) {
    bookmarks::ScheduleCallbackOnBookmarkModelLoad(
        *model,
        base::BindOnce(&McpServer::ReplyBookmarksDelete,
                       weak_factory_.GetWeakPtr(), std::move(arguments),
                       std::move(reply)));
    return;
  }
  ReplyBookmarksDelete(std::move(arguments), std::move(reply));
}

void McpServer::ReplyBookmarksDelete(base::DictValue arguments,
                                     ToolReply reply) {
  Profile* profile = GetNormalProfile();
  bookmarks::BookmarkModel* model = GetBookmarkModel(profile);
  if (!model || !model->loaded()) {
    std::move(reply).Run(
        ToolResult::Error(503, "the bookmark model is not ready"));
    return;
  }

  const std::optional<int64_t> id = GetBookmarkId(arguments);
  if (!id.has_value()) {
    std::move(reply).Run(
        ToolResult::Error(400, "id is required and must be a bookmark id"));
    return;
  }
  const bookmarks::BookmarkNode* node = model->GetNodeById(*id);
  if (!node || node->is_permanent_node()) {
    std::move(reply).Run(ToolResult::Error(404, "bookmark not found"));
    return;
  }
  const std::string id_text = *arguments.FindString("id");
  model->Remove(node, bookmarks::metrics::BookmarkEditSource::kOther,
                FROM_HERE);

  base::DictValue result;
  result.Set("deleted", id_text);
  std::move(reply).Run(ToolResult::Ok(std::move(result)));
}

void McpServer::HandleHistorySearch(base::DictValue arguments,
                                    ToolReply reply) {
  const std::optional<std::string> query = GetString(arguments, "query");
  if (!query.has_value()) {
    std::move(reply).Run(ToolResult::Error(400, "query is required"));
    return;
  }
  if (query->size() > kMaxBookmarkTextBytes) {
    std::move(reply).Run(ToolResult::Error(413, "query exceeds 1 KiB"));
    return;
  }

  Profile* profile = GetNormalProfile();
  if (!profile) {
    std::move(reply).Run(
        ToolResult::Error(503, "no normal browser profile is available"));
    return;
  }
  history::HistoryService* service = HistoryServiceFactory::GetForProfile(
      profile, ServiceAccessType::EXPLICIT_ACCESS);
  if (!service) {
    std::move(reply).Run(
        ToolResult::Error(503, "the history service is not available"));
    return;
  }

  history::QueryOptions options;
  options.max_count = static_cast<int>(kMaxHistoryRows);
  service->QueryHistory(
      base::UTF8ToUTF16(*query), options,
      base::BindOnce(&McpServer::OnHistorySearchResult,
                     weak_factory_.GetWeakPtr(), std::move(reply)),
      &history_task_tracker_);
}

void McpServer::OnHistorySearchResult(ToolReply reply,
                                      history::QueryResults results) {
  base::ListValue rows;
  size_t count = 0;
  for (const history::URLResult& row : results) {
    if (count++ >= kMaxHistoryRows) {
      break;
    }
    base::DictValue entry;
    entry.Set("url", row.url().spec());
    entry.Set("title", base::UTF16ToUTF8(row.title()));
    entry.Set("visit_count", row.visit_count());
    entry.Set("last_visit_time",
              static_cast<double>(row.last_visit().ToInternalValue()));
    rows.Append(std::move(entry));
  }

  base::DictValue result;
  result.Set("rows", std::move(rows));
  std::move(reply).Run(ToolResult::Ok(std::move(result)));
}

void McpServer::HandleCookiesMetadata(ToolReply reply) {
  Profile* profile = GetNormalProfile();
  if (!profile) {
    std::move(reply).Run(
        ToolResult::Error(503, "no normal browser profile is available"));
    return;
  }
  content::StoragePartition* partition = profile->GetDefaultStoragePartition();
  if (!partition) {
    std::move(reply).Run(
        ToolResult::Error(503, "the default storage partition is unavailable"));
    return;
  }
  network::mojom::CookieManager* cookie_manager =
      partition->GetCookieManagerForBrowserProcess();
  if (!cookie_manager) {
    std::move(reply).Run(
        ToolResult::Error(503, "the cookie manager is unavailable"));
    return;
  }

  cookie_manager->GetAllCookies(
      base::BindOnce(&McpServer::OnCookiesMetadata,
                     weak_factory_.GetWeakPtr(), std::move(reply)));
}

void McpServer::OnCookiesMetadata(
    ToolReply reply,
    const std::vector<net::CanonicalCookie>& cookies) {
  base::ListValue entries;
  size_t count = 0;
  for (const net::CanonicalCookie& cookie : cookies) {
    if (count++ >= kMaxCookieRows) {
      break;
    }
    const base::Time expiry = cookie.ExpiryDate();
    int expiry_seconds = 0;
    if (!expiry.is_null()) {
      const double seconds = expiry.InSecondsFSinceUnixEpoch();
      expiry_seconds =
          seconds <= 0.0
              ? 0
              : static_cast<int>(std::min(
                    seconds,
                    static_cast<double>(std::numeric_limits<int>::max())));
    }
    base::DictValue entry;
    entry.Set("name", cookie.Name());
    entry.Set("domain", cookie.Domain());
    entry.Set("path", cookie.Path());
    entry.Set("expiry", expiry_seconds);
    entry.Set("size",
              static_cast<int>(static_cast<int64_t>(cookie.Name().size()) +
                               cookie.ValueSize().InBytes()));
    entry.Set("secure", cookie.SecureAttribute());
    entry.Set("httpOnly", cookie.IsHttpOnly());
    entries.Append(std::move(entry));
  }

  base::DictValue result;
  result.Set("cookies", std::move(entries));
  std::move(reply).Run(ToolResult::Ok(std::move(result)));
}

void McpServer::HandleAutofillPassword(base::DictValue arguments,
                                       ToolReply reply) {
  const std::optional<std::string> url_string = GetString(arguments, "url");
  if (!url_string.has_value() || url_string->empty()) {
    std::move(reply).Run(ToolResult::Error(400, "url is required"));
    return;
  }
  const GURL url(*url_string);
  if (!IsAllowedNavigationUrl(url)) {
    std::move(reply).Run(
        ToolResult::Error(403, "only http and https URLs are allowed"));
    return;
  }

  int32_t tab_id = 0;
  tabs::TabInterface* tab = FindNormalTabForUrl(url, &tab_id);
  content::WebContents* contents = tab ? tab->GetContents() : nullptr;
  content::RenderFrameHost* frame =
      contents ? contents->GetPrimaryMainFrame() : nullptr;
  const bool has_live_page =
      contents && frame && frame->IsRenderFrameLive();

  Profile* profile = GetNormalProfile();
  if (!profile) {
    std::move(reply).Run(
        ToolResult::Error(503, "no normal browser profile is available"));
    return;
  }
  scoped_refptr<password_manager::PasswordStoreInterface> store =
      ProfilePasswordStoreFactory::GetForProfile(
          profile, ServiceAccessType::EXPLICIT_ACCESS);
  if (!store) {
    std::move(reply).Run(
        ToolResult::Error(503, "the password store is not available"));
    return;
  }

  const uint64_t id = ++next_password_fill_id_;
  auto pending = std::make_unique<PendingPasswordFill>();
  pending->reply = std::move(reply);
  if (has_live_page) {
    pending->contents = contents->GetWeakPtr();
    pending->tab_id = tab_id;
    pending->had_page = true;
  }
  pending->timer.Start(
      FROM_HERE, kPasswordFillTimeout,
      base::BindOnce(&McpServer::OnPasswordFillTimeout,
                     weak_factory_.GetWeakPtr(), id));
  pending_password_replies_.emplace(id, std::move(pending));

  auto request = std::make_unique<PasswordFillRequest>(base::BindOnce(
      &McpServer::OnPasswordFillCredentials, weak_factory_.GetWeakPtr(), id));
  request->Start(store, url);
  pending_password_fills_.emplace(id, std::move(request));
}

void McpServer::OnPasswordFillCredentials(uint64_t id,
                                          std::u16string username,
                                          std::u16string password) {
  // This runs in a posted task, so destroying the request is safe.
  pending_password_fills_.erase(id);

  auto it = pending_password_replies_.find(id);
  if (it == pending_password_replies_.end()) {
    return;
  }
  std::unique_ptr<PendingPasswordFill> pending = std::move(it->second);
  pending_password_replies_.erase(it);
  pending->timer.Stop();

  if (password.empty()) {
    base::DictValue result;
    result.Set("filled", false);
    result.Set("fields", 0);
    std::move(pending->reply).Run(ToolResult::Ok(std::move(result)));
    return;
  }

  content::WebContents* contents = pending->contents.get();
  content::RenderFrameHost* frame =
      contents ? contents->GetPrimaryMainFrame() : nullptr;
  if (!pending->had_page) {
    std::move(pending->reply).Run(ToolResult::Error(
        404, "no normal tab is open at that URL"));
    return;
  }
  if (!contents || !frame || !frame->IsRenderFrameLive()) {
    std::move(pending->reply).Run(
        ToolResult::Error(410, "the tab was closed before it could be filled"));
    return;
  }

  std::string script = FormatScript(
      kAutofillPasswordScript,
      {{"__USERNAME__", JsStringLiteral(base::UTF16ToUTF8(username))},
       {"__PASSWORD__", JsStringLiteral(base::UTF16ToUTF8(password))}});
  if (script.size() > kMaxScriptBytes) {
    std::move(pending->reply).Run(
        ToolResult::Error(413, "the saved login is too large to fill"));
    return;
  }
  RunToolScript(frame, std::move(script), EvalMode::kToolResult,
                std::move(pending->reply));
}

void McpServer::OnPasswordFillTimeout(uint64_t id) {
  pending_password_fills_.erase(id);
  CompletePasswordFill(id, ToolResult::Error(504, "password lookup timed out"));
}

void McpServer::CompletePasswordFill(uint64_t id, ToolResult result) {
  auto it = pending_password_replies_.find(id);
  if (it == pending_password_replies_.end()) {
    return;
  }
  std::unique_ptr<PendingPasswordFill> pending = std::move(it->second);
  pending_password_replies_.erase(it);
  pending->timer.Stop();
  std::move(pending->reply).Run(std::move(result));
}

void McpServer::HandleMemoryFreeze(base::DictValue arguments,
                                   ToolReply reply) {
  if (arguments.FindBool("incognito").value_or(false)) {
    std::move(reply).Run(
        ToolResult::Error(403, "incognito is not available"));
    return;
  }
  const std::optional<int32_t> tab_id = GetTabId(arguments);
  if (!arguments.contains("tab_id") || !tab_id.has_value()) {
    std::move(reply).Run(ToolResult::Error(400, "tab_id is required"));
    return;
  }
  tabs::TabInterface* tab = GetTabById(*tab_id);
  if (!tab) {
    std::move(reply).Run(ToolResult::Error(404, "tab not found"));
    return;
  }
  if (!IsTargetableTab(tab)) {
    std::move(reply).Run(ToolResult::Error(
        403, "incognito and non-normal tabs are inaccessible"));
    return;
  }
  content::WebContents* contents = tab->GetContents();
  if (!contents) {
    std::move(reply).Run(ToolResult::Error(404, "tab not found"));
    return;
  }

  // WebContents::SetPageFrozen refuses a visible page. Match the CDP
  // Page.setWebLifecycleState path and hide the page first.
  if (contents->GetVisibility() == content::Visibility::VISIBLE) {
    contents->WasHidden();
  }
  contents->SetPageFrozen(true);

  base::DictValue result;
  result.Set("frozen", *tab_id);
  std::move(reply).Run(ToolResult::Ok(std::move(result)));
}

void McpServer::HandleMemoryDiscard(base::DictValue arguments,
                                    ToolReply reply) {
  if (arguments.FindBool("incognito").value_or(false)) {
    std::move(reply).Run(
        ToolResult::Error(403, "incognito is not available"));
    return;
  }
  const std::optional<int32_t> tab_id = GetTabId(arguments);
  if (!arguments.contains("tab_id") || !tab_id.has_value()) {
    std::move(reply).Run(ToolResult::Error(400, "tab_id is required"));
    return;
  }
  tabs::TabInterface* tab = GetTabById(*tab_id);
  if (!tab) {
    std::move(reply).Run(ToolResult::Error(404, "tab not found"));
    return;
  }
  if (!IsTargetableTab(tab)) {
    std::move(reply).Run(ToolResult::Error(
        403, "incognito and non-normal tabs are inaccessible"));
    return;
  }
  content::WebContents* contents = tab->GetContents();
  if (!contents) {
    std::move(reply).Run(ToolResult::Error(404, "tab not found"));
    return;
  }

  resource_coordinator::TabLifecycleUnitExternal* lifecycle =
      resource_coordinator::TabLifecycleUnitExternal::FromWebContents(
          contents);
  if (!lifecycle) {
    std::move(reply).Run(ToolResult::Error(
        503, "the tab lifecycle service is not available"));
    return;
  }
  const bool was_discarded = contents->WasDiscarded();
  if (!lifecycle->DiscardTab(
          mojom::LifecycleUnitDiscardReason::EXTERNAL)) {
    if (was_discarded) {
      base::DictValue result;
      result.Set("discarded", *tab_id);
      std::move(reply).Run(ToolResult::Ok(std::move(result)));
      return;
    }
    std::move(reply).Run(
        ToolResult::Error(409, "the tab could not be discarded"));
    return;
  }

  base::DictValue result;
  result.Set("discarded", *tab_id);
  std::move(reply).Run(ToolResult::Ok(std::move(result)));
}

void McpServer::OnEvalResult(uint64_t call_id, base::Value value) {
  auto it = pending_evals_.find(call_id);
  if (it == pending_evals_.end()) {
    return;
  }
  std::unique_ptr<PendingEval> pending = std::move(it->second);
  pending_evals_.erase(it);
  pending->timer.Stop();

  ToolResult result;
  if (pending->mode == EvalMode::kToolResult) {
    result = ToolObjectResult(std::move(value));
  } else {
    base::DictValue value_dict;
    value_dict.Set("value", std::move(value));
    result = ToolResult::Ok(std::move(value_dict));
  }
  if (!result.is_error && result.body.size() > kMaxToolResultBytes) {
    result = ToolResult::Error(
        413, pending->mode == EvalMode::kToolResult
                 ? "tool result exceeds 256 KiB"
                 : "script result exceeds 256 KiB");
  }
  std::move(pending->reply).Run(std::move(result));
}

void McpServer::OnEvalTimeout(uint64_t call_id) {
  auto it = pending_evals_.find(call_id);
  if (it == pending_evals_.end()) {
    return;
  }
  std::unique_ptr<PendingEval> pending = std::move(it->second);
  pending_evals_.erase(it);
  std::move(pending->reply).Run(ToolResult::Error(504, "script timed out"));
}

void McpServer::WriteConfigFile(std::string endpoint, std::string token) {
  base::FilePath user_data_dir;
  if (!base::PathService::Get(chrome::DIR_USER_DATA, &user_data_dir)) {
    LOG(ERROR) << "MemoryBrowser MCP: user data directory is unavailable";
    return;
  }

  base::DictValue config;
  config.Set("url", endpoint);
  config.Set("token", token);
  std::string json;
  if (!base::JSONWriter::Write(config, &json)) {
    LOG(ERROR) << "MemoryBrowser MCP: cannot serialize mcp.json";
    return;
  }
  json.push_back('\n');

  base::FilePath temp_path;
  if (!base::CreateTemporaryFileInDir(user_data_dir, &temp_path)) {
    LOG(ERROR) << "MemoryBrowser MCP: cannot create mcp.json temp file";
    return;
  }

  base::File file(temp_path,
                  base::File::FLAG_OPEN_TRUNCATED | base::File::FLAG_WRITE);
  if (!file.IsValid()) {
    base::DeleteFile(temp_path);
    LOG(ERROR) << "MemoryBrowser MCP: cannot open mcp.json temp file";
    return;
  }

#if BUILDFLAG(IS_POSIX)
  base::SetPosixFilePermissions(temp_path, 0600);
#endif  // BUILDFLAG(IS_POSIX)

  const bool wrote =
      file.WriteAtCurrentPosAndCheck(base::as_byte_span(json));
  file.Flush();
  file.Close();
  if (!wrote) {
    base::DeleteFile(temp_path);
    LOG(ERROR) << "MemoryBrowser MCP: cannot write mcp.json";
    return;
  }

  const base::FilePath config_path = user_data_dir.AppendASCII("mcp.json");
  if (!base::ReplaceFile(temp_path, config_path, nullptr)) {
    base::DeleteFile(temp_path);
    LOG(ERROR) << "MemoryBrowser MCP: cannot install mcp.json";
  }
}


}  // namespace mcp
