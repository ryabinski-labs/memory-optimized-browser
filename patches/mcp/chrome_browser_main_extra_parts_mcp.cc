// Copyright 2026 The Chromium Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#include "chrome/browser/mcp/chrome_browser_main_extra_parts_mcp.h"

#include "base/logging.h"
#include "chrome/browser/mcp/mcp_server.h"

ChromeBrowserMainExtraPartsMcp::ChromeBrowserMainExtraPartsMcp() = default;

ChromeBrowserMainExtraPartsMcp::~ChromeBrowserMainExtraPartsMcp() = default;

void ChromeBrowserMainExtraPartsMcp::PostBrowserStart() {
  server_ = std::make_unique<mcp::McpServer>();
  if (!server_->Start()) {
    LOG(ERROR) << "MemoryBrowser MCP server failed to start";
    server_.reset();
  }
}

void ChromeBrowserMainExtraPartsMcp::PostMainMessageLoopRun() {
  server_.reset();
}
