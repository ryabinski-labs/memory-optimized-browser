// Copyright 2026 The Chromium Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#ifndef CHROME_BROWSER_MCP_CHROME_BROWSER_MAIN_EXTRA_PARTS_MCP_H_
#define CHROME_BROWSER_MCP_CHROME_BROWSER_MAIN_EXTRA_PARTS_MCP_H_

#include <memory>

#include "chrome/browser/chrome_browser_main_extra_parts.h"

namespace mcp {
class McpServer;
}

// Starts the native MCP server after the browser is up and tears it down before
// the main message loop exits.
class ChromeBrowserMainExtraPartsMcp : public ChromeBrowserMainExtraParts {
 public:
  ChromeBrowserMainExtraPartsMcp();
  ~ChromeBrowserMainExtraPartsMcp() override;

  ChromeBrowserMainExtraPartsMcp(const ChromeBrowserMainExtraPartsMcp&) =
      delete;
  ChromeBrowserMainExtraPartsMcp& operator=(
      const ChromeBrowserMainExtraPartsMcp&) = delete;

  // ChromeBrowserMainExtraParts:
  void PostBrowserStart() override;
  void PostMainMessageLoopRun() override;

 private:
  std::unique_ptr<mcp::McpServer> server_;
};

#endif  // CHROME_BROWSER_MCP_CHROME_BROWSER_MAIN_EXTRA_PARTS_MCP_H_
