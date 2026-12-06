// Copyright 2026 The Chromium Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#include "chrome/browser/mcp/mcp_tools.h"

#include <array>
#include <utility>

#include "base/json/json_writer.h"
#include "base/strings/string_util.h"
#include "url/gurl.h"

namespace mcp {
namespace {

base::DictValue StringProperty(std::string_view description) {
  base::DictValue property;
  property.Set("type", "string");
  property.Set("description", description);
  return property;
}

base::DictValue IntegerProperty(std::string_view description) {
  base::DictValue property;
  property.Set("type", "integer");
  property.Set("description", description);
  return property;
}

base::DictValue NumberProperty(std::string_view description) {
  base::DictValue property;
  property.Set("type", "number");
  property.Set("description", description);
  return property;
}

base::DictValue MakeTool(std::string_view name,
                         std::string_view description,
                         base::DictValue properties,
                         base::ListValue required) {
  base::DictValue schema;
  schema.Set("type", "object");
  schema.Set("properties", std::move(properties));
  if (!required.empty()) {
    schema.Set("required", std::move(required));
  }

  base::DictValue tool;
  tool.Set("name", name);
  tool.Set("description", description);
  tool.Set("inputSchema", std::move(schema));
  return tool;
}

}  // namespace

// static
ToolResult ToolResult::Ok(base::DictValue value) {
  ToolResult result;
  if (!base::JSONWriter::Write(value, &result.body)) {
    return Error(500, "failed to serialize the tool result");
  }
  return result;
}

// static
ToolResult ToolResult::Error(int http_status, std::string message) {
  ToolResult result;
  result.http_status = http_status;
  result.is_error = true;
  result.body = std::move(message);
  return result;
}

bool IsKnownToolName(std::string_view name) {
  return name == "tabs_list" || name == "tabs_open" || name == "tabs_close" ||
         name == "tabs_select" || name == "navigate" ||
         name == "evaluate_script" || name == "click" || name == "type" ||
         name == "scroll" || name == "wait_for" || name == "snapshot" ||
         name == "screenshot" || name == "downloads_list" ||
         name == "download" || name == "bookmarks_list" ||
         name == "bookmarks_create" || name == "bookmarks_update" ||
         name == "bookmarks_delete" || name == "history_search" ||
         name == "cookies_metadata" || name == "autofill_password" ||
         name == "memory_stats" || name == "memory_freeze" ||
         name == "memory_discard";
}

base::DictValue BuildToolsListResult() {
  base::ListValue tools;

  tools.Append(MakeTool(
      "tabs_list",
      "List browser tabs with id, title, url, and active state. Incognito "
      "tabs appear only while the human has enabled agent access to incognito "
      "in Settings.",
      base::DictValue(), base::ListValue()));

  base::DictValue open_properties;
  open_properties.Set("url", StringProperty("http or https URL to open."));
  base::ListValue open_required;
  open_required.Append("url");
  tools.Append(MakeTool(
      "tabs_open",
      "Open an http or https URL in a new foreground tab in a normal browser "
      "window. Incognito is never available.",
      std::move(open_properties), std::move(open_required)));

  base::DictValue close_properties;
  close_properties.Set(
      "tab_id", IntegerProperty("Tab id from tabs_list to close."));
  base::ListValue close_required;
  close_required.Append("tab_id");
  tools.Append(MakeTool(
      "tabs_close",
      "Close a tab by id. Incognito tabs can be closed only while the human "
      "has enabled agent incognito access. Closing the last tab closes its "
      "window.",
      std::move(close_properties), std::move(close_required)));

  base::DictValue select_properties;
  select_properties.Set(
      "tab_id", IntegerProperty("Tab id from tabs_list to activate."));
  base::ListValue select_required;
  select_required.Append("tab_id");
  tools.Append(MakeTool(
      "tabs_select",
      "Activate a tab by id and return its URL and title. Incognito tabs are "
      "available only while the human has enabled agent incognito access.",
      std::move(select_properties), std::move(select_required)));

  base::DictValue navigate_properties;
  navigate_properties.Set(
      "tab_id", IntegerProperty("Optional tab id from tabs_list; defaults to "
                                "the active targetable tab."));
  navigate_properties.Set("url",
                          StringProperty("http or https URL to navigate to."));
  base::ListValue navigate_required;
  navigate_required.Append("url");
  tools.Append(MakeTool(
      "navigate",
      "Navigate an existing tab (or the active targetable tab) to an http or "
      "https URL. file://, chrome://, devtools://, about:, data:, and "
      "javascript: are denied.",
      std::move(navigate_properties), std::move(navigate_required)));

  base::DictValue evaluate_properties;
  evaluate_properties.Set(
      "tab_id", IntegerProperty("Optional tab id from tabs_list; defaults to "
                                "the active targetable tab."));
  evaluate_properties.Set(
      "script",
      StringProperty("JavaScript expression to evaluate in a targetable tab. A "
                     "single leading 'return ' is accepted."));
  base::ListValue evaluate_required;
  evaluate_required.Append("script");
  tools.Append(MakeTool(
      "evaluate_script",
      "Evaluate a JavaScript expression in an http/https tab (or the active "
      "targetable tab). The result must be JSON-serializable and is capped at "
      "256 KiB. Credential-store APIs are blocked.",
      std::move(evaluate_properties), std::move(evaluate_required)));

  base::DictValue click_properties;
  click_properties.Set(
      "selector",
      StringProperty("CSS selector for the element to click."));
  click_properties.Set(
      "tab_id", IntegerProperty("Optional tab id from tabs_list; defaults to "
                                "the active targetable tab."));
  base::ListValue click_required;
  click_required.Append("selector");
  tools.Append(MakeTool(
      "click",
      "Click the first element matching a CSS selector on an http/https tab by "
      "dispatching a DOM click. Returns the element tag and a short text "
      "label.",
      std::move(click_properties), std::move(click_required)));

  base::DictValue type_properties;
  type_properties.Set(
      "selector",
      StringProperty("CSS selector for the input, textarea, or contenteditable "
                     "element."));
  type_properties.Set(
      "text", StringProperty("Text to enter; capped at 4 KiB."));
  type_properties.Set(
      "tab_id", IntegerProperty("Optional tab id from tabs_list; defaults to "
                                "the active targetable tab."));
  base::ListValue type_required;
  type_required.Append("selector");
  type_required.Append("text");
  tools.Append(MakeTool(
      "type",
      "Focus the first element matching a CSS selector and set its value, "
      "then dispatch input and change events. Password and file inputs are "
      "not supported; the typed text is never returned.",
      std::move(type_properties), std::move(type_required)));

  base::DictValue scroll_properties;
  scroll_properties.Set(
      "dy", NumberProperty("Vertical scroll delta in CSS pixels; negative "
                           "scrolls up. Clamped to +/-100000."));
  scroll_properties.Set(
      "tab_id", IntegerProperty("Optional tab id from tabs_list; defaults to "
                                "the active targetable tab."));
  base::ListValue scroll_required;
  scroll_required.Append("dy");
  tools.Append(MakeTool(
      "scroll",
      "Scroll the page by a vertical pixel delta and return the resulting "
      "scroll offset and page height.",
      std::move(scroll_properties), std::move(scroll_required)));

  base::DictValue wait_properties;
  wait_properties.Set(
      "selector", StringProperty("CSS selector to wait for."));
  wait_properties.Set(
      "timeout_ms",
      IntegerProperty("Optional timeout in milliseconds, 1-30000; defaults to "
                      "10000."));
  wait_properties.Set(
      "tab_id", IntegerProperty("Optional tab id from tabs_list; defaults to "
                                "the active targetable tab."));
  base::ListValue wait_required;
  wait_required.Append("selector");
  tools.Append(MakeTool(
      "wait_for",
      "Wait until an element matching a CSS selector exists in the page. "
      "Polls every 200 ms and fails with a timeout after at most 30 s.",
      std::move(wait_properties), std::move(wait_required)));

  base::DictValue snapshot_properties;
  snapshot_properties.Set(
      "tab_id", IntegerProperty("Optional tab id from tabs_list; defaults to "
                                "the active targetable tab."));
  tools.Append(MakeTool(
      "snapshot",
      "Return a compact DOM text snapshot of an http/https tab: title, URL, "
      "visible text (up to 16 KiB), and an outline of h1-h3 headings.",
      std::move(snapshot_properties), base::ListValue()));

  base::DictValue screenshot_properties;
  screenshot_properties.Set(
      "tab_id", IntegerProperty("Optional tab id from tabs_list; defaults to "
                                "the active targetable tab."));
  tools.Append(MakeTool(
      "screenshot",
      "Capture the visible tab surface as a PNG (longest side scaled to 1024 "
      "px) and return it base64 encoded. Capped at 2 MiB.",
      std::move(screenshot_properties), base::ListValue()));

  tools.Append(MakeTool(
      "memory_stats",
      "Report the live renderer count, targetable tab count, and the compiled "
      "V8 heap cap in MB.",
      base::DictValue(), base::ListValue()));

  tools.Append(MakeTool(
      "downloads_list",
      "List the file names known to the normal profile's download manager.",
      base::DictValue(), base::ListValue()));

  base::DictValue download_properties;
  download_properties.Set(
      "url", StringProperty("http or https URL to download."));
  download_properties.Set(
      "filename",
      StringProperty("Optional relative file name below the default download "
                     "directory. Absolute paths and '..' are rejected."));
  base::ListValue download_required;
  download_required.Append("url");
  tools.Append(MakeTool(
      "download",
      "Download an http or https URL through the browser download manager into "
      "the default download directory. The file name is confined to that "
      "directory and the download is capped at 500 MB.",
      std::move(download_properties), std::move(download_required)));

  tools.Append(MakeTool(
      "bookmarks_list",
      "List bookmarks from the normal profile's bookmark model as id, name, "
      "url, and folder.",
      base::DictValue(), base::ListValue()));

  base::DictValue bookmark_create_properties;
  bookmark_create_properties.Set("name",
                                 StringProperty("Bookmark title, up to 1 KiB."));
  bookmark_create_properties.Set(
      "url", StringProperty("http or https URL to bookmark."));
  base::ListValue bookmark_create_required;
  bookmark_create_required.Append("name");
  bookmark_create_required.Append("url");
  tools.Append(MakeTool(
      "bookmarks_create",
      "Create a bookmark in the normal profile's bookmarks bar and return its "
      "id.",
      std::move(bookmark_create_properties),
      std::move(bookmark_create_required)));

  base::DictValue bookmark_update_properties;
  bookmark_update_properties.Set(
      "id", StringProperty("Bookmark id from bookmarks_list."));
  bookmark_update_properties.Set(
      "name", StringProperty("Optional new bookmark title."));
  bookmark_update_properties.Set(
      "url", StringProperty("Optional new http or https URL."));
  base::ListValue bookmark_update_required;
  bookmark_update_required.Append("id");
  tools.Append(MakeTool(
      "bookmarks_update",
      "Rename or re-target an existing bookmark in the normal profile.",
      std::move(bookmark_update_properties),
      std::move(bookmark_update_required)));

  base::DictValue bookmark_delete_properties;
  bookmark_delete_properties.Set(
      "id", StringProperty("Bookmark id from bookmarks_list."));
  base::ListValue bookmark_delete_required;
  bookmark_delete_required.Append("id");
  tools.Append(MakeTool(
      "bookmarks_delete",
      "Delete an existing bookmark from the normal profile by id.",
      std::move(bookmark_delete_properties),
      std::move(bookmark_delete_required)));

  base::DictValue history_properties;
  history_properties.Set(
      "query", StringProperty("Text to match against URL and title; an empty "
                              "string returns recent history."));
  base::ListValue history_required;
  history_required.Append("query");
  tools.Append(MakeTool(
      "history_search",
      "Search the normal profile's browsing history (read-only). Returns up to "
      "50 rows with url, title, visit_count, and last_visit_time.",
      std::move(history_properties), std::move(history_required)));

  tools.Append(MakeTool(
      "cookies_metadata",
      "List cookie metadata from the normal profile: name, domain, path, "
      "expiry, size, secure, and httpOnly. Cookie values are never returned.",
      base::DictValue(), base::ListValue()));

  base::DictValue autofill_properties;
  autofill_properties.Set(
      "url",
      StringProperty("URL of the open normal tab whose form should be filled "
                     "with a saved password-manager login."));
  base::ListValue autofill_required;
  autofill_required.Append("url");
  tools.Append(MakeTool(
      "autofill_password",
      "Fill the username and password fields of the normal tab at the given "
      "URL with a saved login from the password manager. Returns only filled "
      "and fields; password values are never returned.",
      std::move(autofill_properties), std::move(autofill_required)));

  base::DictValue freeze_properties;
  freeze_properties.Set(
      "tab_id", IntegerProperty("Targetable tab id from tabs_list to freeze."));
  base::ListValue freeze_required;
  freeze_required.Append("tab_id");
  tools.Append(MakeTool(
      "memory_freeze",
      "Freeze a targetable tab's page lifecycle so it uses less memory. "
      "Incognito tabs are available only while the human has enabled agent "
      "incognito access; non-normal tabs are refused.",
      std::move(freeze_properties), std::move(freeze_required)));

  base::DictValue discard_properties;
  discard_properties.Set(
      "tab_id", IntegerProperty("Targetable tab id from tabs_list to discard."));
  base::ListValue discard_required;
  discard_required.Append("tab_id");
  tools.Append(MakeTool(
      "memory_discard",
      "Discard a targetable tab, unloading its renderer while keeping the tab "
      "and its navigation entry. Incognito tabs are available only while the "
      "human has enabled agent incognito access; non-normal tabs are refused.",
      std::move(discard_properties), std::move(discard_required)));

  base::DictValue result;
  result.Set("tools", std::move(tools));
  return result;
}

bool IsAllowedNavigationUrl(const GURL& url) {
  if (!url.is_valid() || url.is_empty()) {
    return false;
  }
  if (!url.SchemeIsHTTPOrHTTPS()) {
    return false;
  }
  if (url.host().empty()) {
    return false;
  }
  // Do not let credentials be embedded in a tab URL and then returned by
  // tabs_list.
  if (url.has_username() || url.has_password()) {
    return false;
  }
  return true;
}

bool IsBlockedScript(std::string_view script) {
  const std::string lower = base::ToLowerASCII(script);
  static constexpr std::array<std::string_view, 19> kBlockedTokens = {
      "document.cookie", "cookiestore",     "localstorage",   "sessionstorage",
      "indexeddb",       "credential",      "password",       "fetch(",
      "xmlhttprequest",  "websocket",       "eventsource",    "sendbeacon",
      "navigator.clipboard", "document.domain", "window.open", "eval(",
      "function(",       "import(",         "serviceworker",
  };
  for (std::string_view token : kBlockedTokens) {
    if (lower.find(token) != std::string::npos) {
      return true;
    }
  }
  return false;
}

}  // namespace mcp
