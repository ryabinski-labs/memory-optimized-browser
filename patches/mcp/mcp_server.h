// Copyright 2026 The Chromium Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#ifndef CHROME_BROWSER_MCP_MCP_SERVER_H_
#define CHROME_BROWSER_MCP_MCP_SERVER_H_

#include <cstdint>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <vector>

#include "base/memory/raw_ptr.h"
#include "base/memory/scoped_refptr.h"
#include "base/memory/weak_ptr.h"
#include "base/task/cancelable_task_tracker.h"
#include "base/threading/sequence_bound.h"
#include "base/timer/timer.h"
#include "base/values.h"
#include "chrome/browser/mcp/mcp_http_server.h"
#include "chrome/browser/mcp/mcp_tools.h"
#include "components/download/public/common/download_item.h"
#include "components/history/core/browser/history_types.h"
#include "components/password_manager/core/browser/password_store/password_store_consumer.h"
#include "content/public/browser/render_widget_host_view.h"
#include "net/cookies/canonical_cookie.h"
#include "url/gurl.h"

namespace base {
class Thread;
}

namespace content {
class DownloadManager;
class RenderFrameHost;
class WebContents;
}  // namespace content

namespace password_manager {
class PasswordStoreInterface;
}

namespace mcp {

// Owns one asynchronous password-store lookup. Kept alive by McpServer until
// the consumer is called or the request times out; the store only holds a weak
// pointer to it.
class PasswordFillRequest : public password_manager::PasswordStoreConsumer {
 public:
  using CredentialsCallback =
      base::OnceCallback<void(std::u16string username,
                              std::u16string password)>;

  explicit PasswordFillRequest(CredentialsCallback callback);
  ~PasswordFillRequest() override;

  PasswordFillRequest(const PasswordFillRequest&) = delete;
  PasswordFillRequest& operator=(const PasswordFillRequest&) = delete;

  void Start(scoped_refptr<password_manager::PasswordStoreInterface> store,
             const GURL& url);

  // password_manager::PasswordStoreConsumer:
  void OnGetPasswordStoreResultsOrErrorFrom(
      password_manager::PasswordStoreInterface* store,
      base::expected<std::vector<password_manager::StoredCredential>,
                     password_manager::PasswordStoreBackendError>
          results_or_error) override;

 private:
  CredentialsCallback callback_;
  base::WeakPtrFactory<PasswordFillRequest> weak_factory_{this};
};

// UI-thread owner of the native MCP server. It generates the per-install
// bearer token, starts a dedicated IO thread for net::HttpServer, and executes
// tool calls against the browser on the UI thread.
class McpServer {
 public:
  McpServer();
  ~McpServer();

  McpServer(const McpServer&) = delete;
  McpServer& operator=(const McpServer&) = delete;

  // Starts the listener and writes mcp.json once the OS assigns a port.
  bool Start();
  void Shutdown();

  // Posted by McpHttpServer on the UI thread for every tools/call request.
  void HandleToolCall(std::string tool,
                      base::DictValue arguments,
                      ToolReply reply);

  // Posted by McpHttpServer on the UI thread after it binds. Public only so
  // the HTTP-thread object can post a bound method; not for general use.
  void OnHttpServerStarted(int port);

 private:
  // How OnEvalResult turns the page's completion value into a tool result.
  enum class EvalMode {
    // evaluate_script: wrap the value as {"value": ...}.
    kWrapValue,
    // Internal tools: the script returns {ok: true, ...} or
    // {ok: false, code, error}.
    kToolResult,
  };

  // The resolved page for a DOM/script tool, or the error reply to send.
  struct ScriptTarget {
    raw_ptr<content::WebContents> contents = nullptr;
    raw_ptr<content::RenderFrameHost> frame = nullptr;
    int32_t tab_id = 0;
    std::optional<ToolResult> error;
  };

  struct PendingEval {
    ToolReply reply;
    base::OneShotTimer timer;
    EvalMode mode = EvalMode::kWrapValue;
  };

  // A tool call that is waiting for its browser-initiated navigation to commit.
  struct PendingNavigation {
    ToolReply reply;
    base::WeakPtr<content::WebContents> contents;
    int32_t tab_id = 0;
    GURL target;
    int start_entry_id = 0;
    base::TimeTicks deadline;
    base::TimeTicks committed_at;
    base::RepeatingTimer timer;
  };

  // A wait_for call polling the page for a selector.
  struct PendingWaitFor {
    ToolReply reply;
    base::WeakPtr<content::WebContents> contents;
    std::string selector;
    int32_t tab_id = 0;
    base::TimeTicks started;
    base::RepeatingTimer poll_timer;
    base::OneShotTimer deadline_timer;
    bool poll_in_flight = false;
  };

  // A screenshot copy in flight from the compositor.
  struct PendingScreenshot {
    ToolReply reply;
    base::OneShotTimer timer;
  };

  // A download started through the profile's DownloadManager. The item is
  // looked up by GUID on every poll so a destroyed item cannot be dereferenced.
  struct PendingDownload {
    ToolReply reply;
    raw_ptr<content::DownloadManager> manager = nullptr;
    std::string guid;
    base::TimeTicks deadline;
    base::RepeatingTimer timer;
  };

  // The reply side of an in-flight password-manager fill. The store lookup
  // itself is owned by `pending_password_fills_`.
  struct PendingPasswordFill {
    ToolReply reply;
    base::WeakPtr<content::WebContents> contents;
    int32_t tab_id = 0;
    bool had_page = false;
    base::OneShotTimer timer;
  };

  void HandleTabsList(ToolReply reply);
  void HandleTabsOpen(base::DictValue arguments, ToolReply reply);
  void HandleTabsClose(base::DictValue arguments, ToolReply reply);
  void HandleTabsSelect(base::DictValue arguments, ToolReply reply);
  void HandleNavigate(base::DictValue arguments, ToolReply reply);
  void HandleEvaluateScript(base::DictValue arguments, ToolReply reply);
  void HandleClick(base::DictValue arguments, ToolReply reply);
  void HandleType(base::DictValue arguments, ToolReply reply);
  void HandleScroll(base::DictValue arguments, ToolReply reply);
  void HandleWaitFor(base::DictValue arguments, ToolReply reply);
  void HandleSnapshot(base::DictValue arguments, ToolReply reply);
  void HandleScreenshot(base::DictValue arguments, ToolReply reply);
  void HandleMemoryStats(ToolReply reply);

  void HandleDownloadsList(ToolReply reply);
  void HandleDownload(base::DictValue arguments, ToolReply reply);
  void OnDownloadStarted(uint64_t id,
                         download::DownloadItem* item,
                         download::DownloadInterruptReason reason);
  void PollDownload(uint64_t id);
  void CompleteDownload(uint64_t id, ToolResult result);

  void HandleBookmarksList(ToolReply reply);
  void ReplyBookmarksList(ToolReply reply);
  void HandleBookmarksCreate(base::DictValue arguments, ToolReply reply);
  void ReplyBookmarksCreate(base::DictValue arguments, ToolReply reply);
  void HandleBookmarksUpdate(base::DictValue arguments, ToolReply reply);
  void ReplyBookmarksUpdate(base::DictValue arguments, ToolReply reply);
  void HandleBookmarksDelete(base::DictValue arguments, ToolReply reply);
  void ReplyBookmarksDelete(base::DictValue arguments, ToolReply reply);

  void HandleHistorySearch(base::DictValue arguments, ToolReply reply);
  void OnHistorySearchResult(ToolReply reply,
                             history::QueryResults results);
  void HandleCookiesMetadata(ToolReply reply);
  void OnCookiesMetadata(ToolReply reply,
                         const std::vector<net::CanonicalCookie>& cookies);

  void HandleAutofillPassword(base::DictValue arguments, ToolReply reply);
  void OnPasswordFillCredentials(uint64_t id,
                                 std::u16string username,
                                 std::u16string password);
  void OnPasswordFillTimeout(uint64_t id);
  void CompletePasswordFill(uint64_t id, ToolResult result);

  void HandleMemoryFreeze(base::DictValue arguments, ToolReply reply);
  void HandleMemoryDiscard(base::DictValue arguments, ToolReply reply);

  // Resolves tab_id (or the active normal tab) to a live http(s) frame. On
  // failure the returned target has no frame and carries the error to send.
  ScriptTarget ResolveScriptTarget(const base::DictValue& arguments);

  // Starts watching `contents` for a commit and replies once the navigation
  // reaches commit for an http(s) entry, or after kNavigationTimeout.
  void BeginNavigation(content::WebContents* contents,
                       int32_t tab_id,
                       const GURL& url,
                       ToolReply reply);
  void OnNavigationPoll(uint64_t id);
  void CompleteNavigation(uint64_t id, ToolResult result);

  // Registers a pending eval and runs `script` in the MCP isolated world.
  void RunToolScript(content::RenderFrameHost* frame,
                     std::string script,
                     EvalMode mode,
                     ToolReply reply);
  void OnEvalResult(uint64_t call_id, base::Value value);
  void OnEvalTimeout(uint64_t call_id);

  void OnWaitForPoll(uint64_t id, base::Value value);
  void PollWaitFor(uint64_t id);
  void OnWaitForTimeout(uint64_t id);
  void CompleteWaitFor(uint64_t id, ToolResult result);

  void OnScreenshotResult(uint64_t id,
                          const content::CopyFromSurfaceResult& result);
  void OnScreenshotTimeout(uint64_t id);

  static void WriteConfigFile(std::string endpoint, std::string token);

  std::string token_;
  std::string endpoint_url_;

  // Declared before http_server_ so the server is destroyed on the IO thread
  // before the thread is stopped.
  std::unique_ptr<base::Thread> thread_;
  base::SequenceBound<McpHttpServer> http_server_;

  std::map<uint64_t, std::unique_ptr<PendingEval>> pending_evals_;
  uint64_t next_eval_id_ = 0;

  std::map<uint64_t, std::unique_ptr<PendingNavigation>> pending_navigations_;
  uint64_t next_navigation_id_ = 0;

  std::map<uint64_t, std::unique_ptr<PendingWaitFor>> pending_wait_fors_;
  uint64_t next_wait_for_id_ = 0;

  std::map<uint64_t, std::unique_ptr<PendingScreenshot>> pending_screenshots_;
  uint64_t next_screenshot_id_ = 0;

  std::map<uint64_t, std::unique_ptr<PendingDownload>> pending_downloads_;
  uint64_t next_download_id_ = 0;

  std::map<uint64_t, std::unique_ptr<PasswordFillRequest>>
      pending_password_fills_;
  std::map<uint64_t, std::unique_ptr<PendingPasswordFill>>
      pending_password_replies_;
  uint64_t next_password_fill_id_ = 0;

  // CancelableTaskTracker must outlive in-flight history callbacks.
  base::CancelableTaskTracker history_task_tracker_;

  base::WeakPtrFactory<McpServer> weak_factory_{this};
};

}  // namespace mcp

#endif  // CHROME_BROWSER_MCP_MCP_SERVER_H_
