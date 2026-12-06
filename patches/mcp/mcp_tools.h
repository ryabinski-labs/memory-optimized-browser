// Copyright 2026 The Chromium Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#ifndef CHROME_BROWSER_MCP_MCP_TOOLS_H_
#define CHROME_BROWSER_MCP_MCP_TOOLS_H_

#include <cstddef>
#include <string>
#include <string_view>

#include "base/functional/callback.h"
#include "base/values.h"

class GURL;

namespace mcp {

// The V8 old-space cap compiled into every renderer by
// patch_chromium_memory_defaults.py. Keep this in sync with that patch.
inline constexpr int kV8HeapLimitMb = 1024;

// Bounds the response body so a page cannot make the browser allocate an
// unbounded JSON-RPC result.
inline constexpr size_t kMaxToolResultBytes = 256 * 1024;

struct ToolResult {
  // HTTP status used when the result is an error. Successful tool results
  // always use 200 and carry the MCP result envelope.
  int http_status = 200;
  bool is_error = false;
  // Serialized structured content for a successful result, or a short
  // secret-free error message for a failed result.
  std::string body;

  static ToolResult Ok(base::DictValue value);
  static ToolResult Error(int http_status, std::string message);
};

// Runs on the UI thread. The HTTP layer wraps the result in the JSON-RPC and
// MCP envelopes.
using ToolReply = base::OnceCallback<void(ToolResult)>;

bool IsKnownToolName(std::string_view name);

// Returns {"tools": [...]} for the tools/list result.
base::DictValue BuildToolsListResult();

// Navigation and tabs_open accept http(s) URLs with a non-empty host and no
// embedded credentials.
bool IsAllowedNavigationUrl(const GURL& url);

// Best-effort guard against evaluate_script being used as a credential store
// reader. The real policy is narrower tooling plus the secret-blind response
// rules; this blocklist keeps accidental cookie/password reads out of the
// scaffold.
bool IsBlockedScript(std::string_view script);

}  // namespace mcp

#endif  // CHROME_BROWSER_MCP_MCP_TOOLS_H_
