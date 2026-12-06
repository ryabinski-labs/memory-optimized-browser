// Copyright 2026 The Chromium Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#ifndef CHROME_BROWSER_MCP_MCP_PREFS_H_
#define CHROME_BROWSER_MCP_MCP_PREFS_H_

class PrefRegistrySimple;

namespace mcp::prefs {

// Human-only switch that lets the native MCP server see and target incognito
// tabs that already exist. It is stored in Local State, defaults to false, and
// is written only by the Memory section of chrome://settings. No MCP tool can
// read or write this preference directly.
inline constexpr char kIncognitoAccess[] =
    "memory_browser.mcp.incognito_access";

void RegisterLocalStatePrefs(PrefRegistrySimple* registry);

}  // namespace mcp::prefs

#endif  // CHROME_BROWSER_MCP_MCP_PREFS_H_
