// Copyright 2026 The Chromium Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#include "chrome/browser/mcp/mcp_http_server.h"

#include <cstddef>
#include <cstdint>
#include <optional>
#include <string_view>
#include <utility>

#include "base/check.h"
#include "base/containers/span.h"
#include "base/functional/bind.h"
#include "base/json/json_reader.h"
#include "base/json/json_writer.h"
#include "base/logging.h"
#include "base/strings/string_util.h"
#include "base/task/bind_post_task.h"
#include "base/time/time.h"
#include "chrome/browser/mcp/mcp_server.h"
#include "crypto/secure_util.h"
#include "net/base/ip_endpoint.h"
#include "net/base/net_errors.h"
#include "net/log/net_log_source.h"
#include "net/server/http_server_request_info.h"
#include "net/server/http_server_response_info.h"
#include "net/socket/tcp_server_socket.h"
#include "net/traffic_annotation/network_traffic_annotation.h"

namespace mcp {
namespace {

constexpr int kBacklog = 10;
constexpr size_t kRateLimitPerSecond = 60;
// A burst of 60 cheap calls can all be in flight before the UI replies, so the
// hard cap sits above the rate limit; it is a memory backstop, not the throttle.
constexpr size_t kMaxInFlight = 128;
constexpr size_t kMaxConnections = 64;
constexpr size_t kMaxBodyBytes = 256 * 1024;
const base::TimeDelta kToolTimeout = base::Seconds(35);

const net::NetworkTrafficAnnotationTag kMcpTrafficAnnotation =
    net::DefineNetworkTrafficAnnotation("memory_browser_native_mcp", R"(
      semantics {
        sender: "MemoryBrowser native MCP server"
        description:
          "Loopback JSON-RPC responses to a local MCP client."
        trigger:
          "A local MCP client posts a request to the loopback MCP endpoint."
        data:
          "Tool results requested by the local client. Nothing is sent off "
          "the device."
        destination: OTHER
        destination_other:
          "The local MCP client connected to 127.0.0.1."
      }
      policy {
        cookies_allowed: NO
        setting:
          "The server binds to 127.0.0.1 only and requires a per-install "
          "bearer token."
        policy_exception_justification:
          "Not implemented."
      })");

bool IsJsonRpcId(const base::Value& value) {
  return value.is_none() || value.is_int() || value.is_double() ||
         value.is_string();
}

}  // namespace

McpHttpServer::McpHttpServer(
    scoped_refptr<base::SequencedTaskRunner> ui_task_runner,
    base::WeakPtr<McpServer> ui_server,
    std::string token)
    : ui_task_runner_(std::move(ui_task_runner)),
      ui_server_(ui_server),
      token_(std::move(token)) {}

McpHttpServer::~McpHttpServer() = default;

void McpHttpServer::StartAndReport() {
  const int port = Start();
  ui_task_runner_->PostTask(
      FROM_HERE, base::BindOnce(&McpServer::OnHttpServerStarted, ui_server_,
                                port));
}

int McpHttpServer::Start() {
  DCHECK(!server_);

  auto socket =
      std::make_unique<net::TCPServerSocket>(nullptr, net::NetLogSource());
  const int result =
      socket->ListenWithAddressAndPort("127.0.0.1", 0, kBacklog);
  if (result != net::OK) {
    LOG(ERROR) << "MemoryBrowser MCP: failed to bind 127.0.0.1:0 ("
               << net::ErrorToString(result) << ")";
    return 0;
  }

  server_ = std::make_unique<net::HttpServer>(std::move(socket), this);

  net::IPEndPoint address;
  if (server_->GetLocalAddress(&address) != net::OK) {
    LOG(ERROR) << "MemoryBrowser MCP: failed to read the assigned port";
    server_.reset();
    return 0;
  }
  return address.port();
}

void McpHttpServer::OnConnect(int connection_id) {
  connections_.insert(connection_id);
  if (connections_.size() > kMaxConnections) {
    // Keep the listener bounded even if a local process opens idle sockets.
    server_->Close(connection_id);
  }
}

void McpHttpServer::OnHttpRequest(
    int connection_id,
    const net::HttpServerRequestInfo& info) {
  if (info.method != "POST") {
    SendEmpty(connection_id, net::HTTP_METHOD_NOT_ALLOWED);
    return;
  }

  std::string_view path = info.path;
  const size_t query_position = path.find('?');
  if (query_position != std::string_view::npos) {
    path = path.substr(0, query_position);
  }
  if (path != "/mcp") {
    SendEmpty(connection_id, net::HTTP_NOT_FOUND);
    return;
  }

  if (info.data.size() > kMaxBodyBytes) {
    SendEmpty(connection_id, net::HTTP_REQUEST_ENTITY_TOO_LARGE);
    return;
  }

  if (!IsAuthorized(info)) {
    SendEmpty(connection_id, net::HTTP_UNAUTHORIZED);
    return;
  }

  if (!AllowRequest()) {
    SendEmpty(connection_id, net::HTTP_TOO_MANY_REQUESTS);
    return;
  }

  HandleJsonRpc(connection_id, info.data);
}

void McpHttpServer::OnWebSocketRequest(
    int connection_id,
    const net::HttpServerRequestInfo&) {
  SendEmpty(connection_id, net::HTTP_NOT_FOUND);
  server_->Close(connection_id);
}

void McpHttpServer::OnWebSocketMessage(int, std::string) {}

void McpHttpServer::OnClose(int connection_id) {
  connections_.erase(connection_id);
  RemovePendingForConnection(connection_id);
}

bool McpHttpServer::IsAuthorized(
    const net::HttpServerRequestInfo& info) const {
  const std::string authorization = info.GetHeaderValue("authorization");
  constexpr std::string_view kBearerPrefix = "Bearer ";
  if (!base::StartsWith(authorization, kBearerPrefix,
                        base::CompareCase::INSENSITIVE_ASCII)) {
    return false;
  }

  std::string_view supplied =
      std::string_view(authorization).substr(kBearerPrefix.size());
  supplied = base::TrimWhitespaceASCII(supplied, base::TRIM_ALL);
  return crypto::SecureMemEqual(base::as_byte_span(supplied),
                                base::as_byte_span(token_));
}

bool McpHttpServer::AllowRequest() {
  const base::TimeTicks now = base::TimeTicks::Now();
  if (rate_window_start_.is_null() ||
      now - rate_window_start_ >= base::Seconds(1)) {
    rate_window_start_ = now;
    rate_count_ = 0;
  }
  if (rate_count_ >= kRateLimitPerSecond) {
    return false;
  }
  ++rate_count_;
  return true;
}

void McpHttpServer::HandleJsonRpc(int connection_id,
                                  const std::string& body) {
  std::optional<base::DictValue> request =
      base::JSONReader::ReadDict(body, base::JSON_PARSE_RFC);
  if (!request) {
    SendEmpty(connection_id, net::HTTP_BAD_REQUEST);
    return;
  }

  const std::string* jsonrpc = request->FindString("jsonrpc");
  if (!jsonrpc || *jsonrpc != "2.0") {
    SendEmpty(connection_id, net::HTTP_BAD_REQUEST);
    return;
  }

  const std::string* method = request->FindString("method");
  if (!method) {
    SendEmpty(connection_id, net::HTTP_BAD_REQUEST);
    return;
  }
  const std::string method_name = *method;

  std::optional<base::Value> id_holder = request->Extract("id");
  base::Value id =
      id_holder.has_value() ? std::move(*id_holder) : base::Value();
  if (!IsJsonRpcId(id)) {
    SendEmpty(connection_id, net::HTTP_BAD_REQUEST);
    return;
  }

  if (method_name == "initialize") {
    base::DictValue capabilities;
    base::DictValue tools_capability;
    tools_capability.Set("listChanged", false);
    capabilities.Set("tools", std::move(tools_capability));

    base::DictValue server_info;
    server_info.Set("name", "memory-browser");
    server_info.Set("version", "0.1.0");

    base::DictValue result;
    result.Set("protocolVersion", "2025-06-18");
    result.Set("capabilities", std::move(capabilities));
    result.Set("serverInfo", std::move(server_info));

    base::DictValue response;
    response.Set("jsonrpc", "2.0");
    response.Set("id", std::move(id));
    response.Set("result", std::move(result));
    SendJson(connection_id, net::HTTP_OK, response);
    return;
  }

  if (method_name == "tools/list") {
    base::DictValue response;
    response.Set("jsonrpc", "2.0");
    response.Set("id", std::move(id));
    response.Set("result", BuildToolsListResult());
    SendJson(connection_id, net::HTTP_OK, response);
    return;
  }

  if (method_name == "ping") {
    base::DictValue response;
    response.Set("jsonrpc", "2.0");
    response.Set("id", std::move(id));
    response.Set("result", base::DictValue());
    SendJson(connection_id, net::HTTP_OK, response);
    return;
  }

  // JSON-RPC notifications carry no id and expect no body. MCP clients send
  // these immediately after initialize.
  if (method_name == "notifications/initialized" ||
      method_name == "notifications/cancelled") {
    SendEmpty(connection_id, net::HTTP_NO_CONTENT);
    return;
  }

  if (method_name != "tools/call") {
    SendEmpty(connection_id, net::HTTP_NOT_FOUND);
    return;
  }

  std::optional<base::Value> params_holder = request->Extract("params");
  base::DictValue params;
  if (params_holder.has_value() && params_holder->is_dict()) {
    params = std::move(*params_holder).TakeDict();
  }

  const std::string* tool_name = params.FindString("name");
  if (!tool_name || !IsKnownToolName(*tool_name)) {
    SendEmpty(connection_id, net::HTTP_NOT_FOUND);
    return;
  }
  const std::string tool = *tool_name;

  if (pending_.size() >= kMaxInFlight) {
    SendEmpty(connection_id, net::HTTP_SERVICE_UNAVAILABLE);
    return;
  }

  std::optional<base::Value> args_holder = params.Extract("arguments");
  base::DictValue arguments;
  if (args_holder.has_value() && args_holder->is_dict()) {
    arguments = std::move(*args_holder).TakeDict();
  }

  const int64_t request_id = ++next_request_id_;
  auto pending = std::make_unique<PendingRequest>();
  pending->connection_id = connection_id;
  pending->id = std::move(id);
  pending->timeout.Start(
      FROM_HERE, kToolTimeout,
      base::BindOnce(&McpHttpServer::OnToolTimeout,
                     weak_factory_.GetWeakPtr(), request_id));
  pending_.emplace(request_id, std::move(pending));

  ToolReply reply = base::BindPostTask(
      base::SequencedTaskRunner::GetCurrentDefault(),
      base::BindOnce(&McpHttpServer::SendToolResult,
                     weak_factory_.GetWeakPtr(), request_id));

  // The browser objects live on the UI thread. The reply trampoline posts the
  // result back here, where the net::HttpServer lives.
  ui_task_runner_->PostTask(
      FROM_HERE, base::BindOnce(&McpServer::HandleToolCall, ui_server_, tool,
                                std::move(arguments), std::move(reply)));
}

void McpHttpServer::SendToolResult(int64_t request_id, ToolResult result) {
  auto it = pending_.find(request_id);
  if (it == pending_.end()) {
    // The connection closed or the timeout already replied.
    return;
  }
  std::unique_ptr<PendingRequest> pending = std::move(it->second);
  pending_.erase(it);
  pending->timeout.Stop();

  base::DictValue response;
  response.Set("jsonrpc", "2.0");
  response.Set("id", std::move(pending->id));

  if (result.http_status != net::HTTP_OK || result.is_error) {
    base::DictValue error;
    error.Set("code", -32000);
    error.Set("message", std::move(result.body));
    response.Set("error", std::move(error));
    SendJson(pending->connection_id, result.http_status, response);
    return;
  }

  base::DictValue mcp_result;
  base::ListValue content;
  base::DictValue text_item;
  text_item.Set("type", "text");
  text_item.Set("text", result.body);
  content.Append(std::move(text_item));
  mcp_result.Set("content", std::move(content));

  std::optional<base::DictValue> structured =
      base::JSONReader::ReadDict(result.body, base::JSON_PARSE_RFC);
  if (structured.has_value()) {
    mcp_result.Set("structuredContent", std::move(*structured));
  }
  mcp_result.Set("isError", false);

  response.Set("result", std::move(mcp_result));
  SendJson(pending->connection_id, net::HTTP_OK, response);
}

void McpHttpServer::OnToolTimeout(int64_t request_id) {
  auto it = pending_.find(request_id);
  if (it == pending_.end()) {
    return;
  }
  std::unique_ptr<PendingRequest> pending = std::move(it->second);
  pending_.erase(it);

  base::DictValue response;
  response.Set("jsonrpc", "2.0");
  response.Set("id", std::move(pending->id));

  base::DictValue error;
  error.Set("code", -32000);
  error.Set("message", "tool timed out");
  response.Set("error", std::move(error));
  SendJson(pending->connection_id, net::HTTP_GATEWAY_TIMEOUT, response);
}

void McpHttpServer::SendJson(int connection_id,
                             int status,
                             const base::DictValue& body) {
  std::string json;
  if (!base::JSONWriter::Write(body, &json)) {
    SendEmpty(connection_id, net::HTTP_INTERNAL_SERVER_ERROR);
    return;
  }

  net::HttpServerResponseInfo response(
      static_cast<net::HttpStatusCode>(status));
  response.AddHeader("Cache-Control", "no-store");
  response.AddHeader("X-Content-Type-Options", "nosniff");
  response.SetBody(json, "application/json");
  server_->SendResponse(connection_id, response, kMcpTrafficAnnotation);
}

void McpHttpServer::SendEmpty(int connection_id, net::HttpStatusCode status) {
  net::HttpServerResponseInfo response(status);
  response.AddHeader("Cache-Control", "no-store");
  response.AddHeader("X-Content-Type-Options", "nosniff");
  if (status != net::HTTP_NO_CONTENT) {
    response.SetBody("", "application/json");
  }
  server_->SendResponse(connection_id, response, kMcpTrafficAnnotation);
}

void McpHttpServer::RemovePendingForConnection(int connection_id) {
  for (auto it = pending_.begin(); it != pending_.end();) {
    if (it->second->connection_id == connection_id) {
      it->second->timeout.Stop();
      it = pending_.erase(it);
    } else {
      ++it;
    }
  }
}

}  // namespace mcp
