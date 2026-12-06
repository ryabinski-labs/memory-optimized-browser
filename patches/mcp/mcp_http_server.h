// Copyright 2026 The Chromium Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#ifndef CHROME_BROWSER_MCP_MCP_HTTP_SERVER_H_
#define CHROME_BROWSER_MCP_MCP_HTTP_SERVER_H_

#include <cstddef>
#include <cstdint>
#include <map>
#include <memory>
#include <set>
#include <string>

#include "base/memory/weak_ptr.h"
#include "base/task/sequenced_task_runner.h"
#include "base/time/time.h"
#include "base/timer/timer.h"
#include "base/values.h"
#include "chrome/browser/mcp/mcp_tools.h"
#include "net/server/http_server.h"

namespace mcp {

class McpServer;

// Owns the loopback HTTP listener and the JSON-RPC transport. This object is
// created, used, and destroyed on a dedicated IO thread; the only browser
// state it touches is a posted McpServer::HandleToolCall on the UI thread.
class McpHttpServer : public net::HttpServer::Delegate {
 public:
  McpHttpServer(scoped_refptr<base::SequencedTaskRunner> ui_task_runner,
                base::WeakPtr<McpServer> ui_server,
                std::string token);
  ~McpHttpServer() override;

  McpHttpServer(const McpHttpServer&) = delete;
  McpHttpServer& operator=(const McpHttpServer&) = delete;

  // Runs on the IO thread. Binds 127.0.0.1:0, reports the assigned port to the
  // UI thread, and returns without blocking.
  void StartAndReport();

 private:
  struct PendingRequest {
    int connection_id = 0;
    base::Value id;
    base::OneShotTimer timeout;
  };

  // net::HttpServer::Delegate:
  void OnConnect(int connection_id) override;
  void OnHttpRequest(int connection_id,
                     const net::HttpServerRequestInfo& info) override;
  void OnWebSocketRequest(int connection_id,
                          const net::HttpServerRequestInfo& info) override;
  void OnWebSocketMessage(int connection_id, std::string data) override;
  void OnClose(int connection_id) override;

  int Start();
  bool IsAuthorized(const net::HttpServerRequestInfo& info) const;
  bool AllowRequest();
  void HandleJsonRpc(int connection_id, const std::string& body);
  void SendToolResult(int64_t request_id, ToolResult result);
  void OnToolTimeout(int64_t request_id);
  void SendJson(int connection_id, int status, const base::DictValue& body);
  void SendEmpty(int connection_id, net::HttpStatusCode status);
  void RemovePendingForConnection(int connection_id);

  const scoped_refptr<base::SequencedTaskRunner> ui_task_runner_;
  const base::WeakPtr<McpServer> ui_server_;
  const std::string token_;

  std::unique_ptr<net::HttpServer> server_;
  std::set<int> connections_;
  std::map<int64_t, std::unique_ptr<PendingRequest>> pending_;
  int64_t next_request_id_ = 0;

  base::TimeTicks rate_window_start_;
  size_t rate_count_ = 0;

  base::WeakPtrFactory<McpHttpServer> weak_factory_{this};
};

}  // namespace mcp

#endif  // CHROME_BROWSER_MCP_MCP_HTTP_SERVER_H_
