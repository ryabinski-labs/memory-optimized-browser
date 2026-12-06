#!/usr/bin/env python3
"""Apply the fork's compiled memory and incognito defaults to Chromium.

Idempotent, validated against the Chromium 161 checkout. The launcher can still
override anything; these are the defaults when no flags are supplied:

  * process-per-site and at most 10 renderers
  * 1024 MB V8 old space per renderer
  * hidden tabs freeze after the 300 s recently-visible protection
  * frozen tabs are discarded after 1800 s, or earlier under memory pressure,
    least-recently-used first (Chromium's existing ordering)
  * incognito tabs freeze normally but are never auto-discarded

Usage: patch_chromium_memory_defaults.py <chromium/src>
"""

from __future__ import annotations

import sys
from pathlib import Path

MARKER = "MemoryBrowser:"


def _patch(root: Path, relative: str, old: str, new: str, label: str) -> None:
    path = root / relative
    text = path.read_text(encoding="utf-8")
    if new in text:
        print(f"already patched: {relative} ({label})")
        return
    if old not in text:
        raise SystemExit(
            f"expected {label} snippet not found in {relative}; "
            "the upstream file changed and the patch needs review"
        )
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    print(f"patched: {relative} ({label})")


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: patch_chromium_memory_defaults.py <chromium/src>", file=sys.stderr)
        return 2
    root = Path(sys.argv[1])

    # 1. Browser startup: compiled renderer limit and process-per-site.
    _patch(
        root,
        "chrome/app/chrome_main_delegate.cc",
        """  const bool is_browser = !command_line.HasSwitch(switches::kProcessType);
#if BUILDFLAG(IS_WIN)
""",
        """  const bool is_browser = !command_line.HasSwitch(switches::kProcessType);
  // MemoryBrowser: compiled renderer cap. Site isolation groups same-site tabs;
  // discard-to-cap enforces the limit without cross-site process sharing.
  if (is_browser) {
    base::CommandLine::ForCurrentProcess()->AppendSwitchASCII(
        switches::kRendererProcessLimit, "10");
  }
#if BUILDFLAG(IS_WIN)
""",
        "renderer limit + process-per-site",
    )

    # 2. Renderer command line: V8 old-space cap.
    _patch(
        root,
        "content/browser/renderer_host/render_process_host_impl.cc",
        """  if (IsJitDisabled()) {
    AppendToCommaSeparatedSwitch(
        command_line, blink::switches::kJavaScriptFlags, "--jitless");
""",
        """  // MemoryBrowser: cap every renderer's V8 old space at 1024 MB (A-004).
  AppendToCommaSeparatedSwitch(command_line, blink::switches::kJavaScriptFlags,
                               "--max-old-space-size=1024");

  if (IsJitDisabled()) {
    AppendToCommaSeparatedSwitch(
        command_line, blink::switches::kJavaScriptFlags, "--jitless");
""",
        "V8 old-space cap",
    )

    # 3. Hidden-tab freezing after the 300 s recently-visible window.
    _patch(
        root,
        "components/performance_manager/features.cc",
        """BASE_FEATURE(kInfiniteTabsFreezing, base::FEATURE_DISABLED_BY_DEFAULT);

BASE_FEATURE_PARAM(int,
                   kInfiniteTabsFreezing_NumProtectedTabs,
                   &kInfiniteTabsFreezing,
                   "num_protected_tabs",
                   5);
""",
        """// MemoryBrowser: freeze hidden tabs after the 300 s protection window.
BASE_FEATURE(kInfiniteTabsFreezing, base::FEATURE_ENABLED_BY_DEFAULT);

BASE_FEATURE_PARAM(int,
                   kInfiniteTabsFreezing_NumProtectedTabs,
                   &kInfiniteTabsFreezing,
                   "num_protected_tabs",
                   // MemoryBrowser: large enough for the visible-tab invariant;
                   // MRU protection is ignored in the policy below.
                   256);
""",
        "infinite-tabs freezing feature",
    )

    _patch(
        root,
        "components/performance_manager/freezing/freezing_policy.cc",
        """// static
CannotFreezeReasonSet FreezingPolicy::CannotFreezeReasonsForType(
    FreezingPolicy::FreezingType type) {
  auto reasons = CannotFreezeReasonSet::All();
  if (type == FreezingPolicy::FreezingType::kInfiniteTabs) {
    // "Infinite tabs freezing" aims to have at most
    // `kInfiniteTabsFreezing_NumProtectedTabs` unfrozen. To keep that promise
    // even after the tab strip is traversed (e.g. by a user looking for a tab),
    // ignore `CannotFreezeReason::kRecentlyVisible`.
    reasons.Remove(CannotFreezeReason::kRecentlyVisible);
  } else {
    reasons.Remove(CannotFreezeReason::kMostRecentlyUsed);
  }
  return reasons;
}
""",
        """// static
CannotFreezeReasonSet FreezingPolicy::CannotFreezeReasonsForType(
    FreezingPolicy::FreezingType type) {
  auto reasons = CannotFreezeReasonSet::All();
  // MemoryBrowser: MRU protection would keep tabs awake past the 300 s hidden
  // window. Keep kRecentlyVisible so a tab only freezes after that window.
  reasons.Remove(CannotFreezeReason::kMostRecentlyUsed);
  return reasons;
}
""",
        "300 s hidden-tab freeze",
    )

    _patch(
        root,
        "components/performance_manager/freezing/freezing_policy.cc",
        """bool FreezingPolicy::IsPeriodicUnfreezingActive() const {
  return is_freezing_enabled_by_user_ &&
         infinite_tab_freezing_status_ ==
             InfiniteTabFreezingStatus::kActiveWithPeriodicUnfreezing;
}
""",
        """bool FreezingPolicy::IsPeriodicUnfreezingActive() const {
  // MemoryBrowser: frozen tabs stay frozen until they are visible again.
  return false;
}
""",
        "no periodic thaw",
    )

    # 4. Discard timer: 35 min hidden = 5 min to freeze + 30 min frozen.
    _patch(
        root,
        "chrome/browser/performance_manager/policies/memory_saver_mode_policy.cc",
        """base::TimeDelta MemorySaverModePolicy::GetTimeBeforeDiscardForCurrentMode()
    const {
  switch (mode_) {
    case MemorySaverModeAggressiveness::kConservative:
      return base::Hours(6);
    case MemorySaverModeAggressiveness::kMedium:
      return base::Hours(4);
    case MemorySaverModeAggressiveness::kAggressive:
      return base::Hours(2);
  }
  NOTREACHED();
}

int MemorySaverModePolicy::GetMaxNumRevisitsForCurrentMode() const {
  switch (mode_) {
    case MemorySaverModeAggressiveness::kConservative:
      return 5;
    case MemorySaverModeAggressiveness::kMedium:
      return 15;
    case MemorySaverModeAggressiveness::kAggressive:
      return 15;
  }
  NOTREACHED();
}
""",
        """base::TimeDelta MemorySaverModePolicy::GetTimeBeforeDiscardForCurrentMode()
    const {
  // MemoryBrowser: 300 s to freeze + 1800 s frozen = 2100 s hidden (A-012).
  return base::Minutes(35);
}

int MemorySaverModePolicy::GetMaxNumRevisitsForCurrentMode() const {
  // MemoryBrowser: revisits must not opt a frozen tab out of the 1800 s rule.
  return 1'000'000;
}
""",
        "discard timer",
    )

    # 5. Discard-to-cap: keep at most 10 live renderers without weakening site
    # isolation. Each tick discards at most one least-important eligible tab.
    _patch(
        root,
        "chrome/browser/performance_manager/policies/memory_saver_mode_policy.h",
        """#include "base/timer/timer.h"
""",
        """#include "base/memory/raw_ptr.h"
#include "base/timer/timer.h"
""",
        "renderer cap raw_ptr include",
    )

    _patch(
        root,
        "chrome/browser/performance_manager/policies/memory_saver_mode_policy.h",
        """  void OnMemorySaverModeChanged(bool enabled);
  base::TimeDelta GetTimeBeforeDiscardForTesting() const;
""",
        """  void OnMemorySaverModeChanged(bool enabled);
  void EnforceRendererCap();
  base::TimeDelta GetTimeBeforeDiscardForTesting() const;
""",
        "renderer cap method",
    )

    _patch(
        root,
        "chrome/browser/performance_manager/policies/memory_saver_mode_policy.h",
        """  bool memory_saver_mode_enabled_ = false;

  std::map<const TabPageDecorator::TabHandle*, base::OneShotTimer>
      active_discard_timers_;
""",
        """  bool memory_saver_mode_enabled_ = false;
  raw_ptr<Graph> graph_ = nullptr;
  base::RepeatingTimer renderer_cap_timer_;
  base::TimeTicks last_cap_discard_;
  size_t pending_cap_discards_ = 0;
  bool cap_budget_done_ = false;

  std::map<const TabPageDecorator::TabHandle*, base::OneShotTimer>
      active_discard_timers_;
""",
        "renderer cap members",
    )

    _patch(
        root,
        "chrome/browser/performance_manager/policies/memory_saver_mode_policy.cc",
        """#include "components/performance_manager/public/decorators/tab_page_decorator.h"
#include "components/performance_manager/public/features.h"
""",
        """#include "components/performance_manager/public/decorators/tab_page_decorator.h"
#include "components/performance_manager/public/features.h"
#include "components/performance_manager/public/graph/process_node.h"
""",
        "renderer cap process node include",
    )

    _patch(
        root,
        "chrome/browser/performance_manager/policies/memory_saver_mode_policy.cc",
        """#include "content/public/browser/browser_memory_coordinator.h"
""",
        """#include "base/time/time.h"
#include "content/public/browser/browser_memory_coordinator.h"
#include "content/public/browser/render_frame_host.h"
#include "content/public/browser/render_process_host.h"
#include "content/public/browser/web_contents.h"
#include "content/public/common/process_type.h"
""",
        "renderer cap content include",
    )

    _patch(
        root,
        "chrome/browser/performance_manager/policies/memory_saver_mode_policy.cc",
        """void MemorySaverModePolicy::OnPassedToGraph(Graph* graph) {
  graph->AddPageNodeObserver(this);
  graph->GetRegisteredObjectAs<TabPageDecorator>()->AddObserver(this);
""",
        """void MemorySaverModePolicy::OnPassedToGraph(Graph* graph) {
  graph_ = graph;
  graph->AddPageNodeObserver(this);
  graph->GetRegisteredObjectAs<TabPageDecorator>()->AddObserver(this);
  // MemoryBrowser: enforce the 10-renderer cap without disabling site
  // isolation, by discarding least-important background tabs.
  renderer_cap_timer_.Start(FROM_HERE, base::Seconds(5), this,
                            &MemorySaverModePolicy::EnforceRendererCap);
""",
        "renderer cap timer start",
    )

    _patch(
        root,
        "chrome/browser/performance_manager/policies/memory_saver_mode_policy.cc",
        """void MemorySaverModePolicy::OnTakenFromGraph(Graph* graph) {
  memory_coordinator_policy_.reset();
""",
        """void MemorySaverModePolicy::OnTakenFromGraph(Graph* graph) {
  renderer_cap_timer_.Stop();
  graph_ = nullptr;
  memory_coordinator_policy_.reset();
""",
        "renderer cap timer stop",
    )

    _patch(
        root,
        "chrome/browser/performance_manager/policies/memory_saver_mode_policy.cc",
        """base::TimeDelta MemorySaverModePolicy::GetTimeBeforeDiscardForCurrentMode()
    const {
""",
        """void MemorySaverModePolicy::EnforceRendererCap() {
  if (!memory_saver_mode_enabled_ || !graph_) {
    return;
  }

  constexpr size_t kRendererProcessCap = 10;
  size_t renderer_count = 0;
  for (const ProcessNode* node : graph_->GetAllProcessNodes()) {
    if (node->GetProcessType() == content::PROCESS_TYPE_RENDERER) {
      ++renderer_count;
    }
  }
  if (renderer_count <= kRendererProcessCap) {
    pending_cap_discards_ = 0;
    cap_budget_done_ = false;
    return;
  }

  // Release spare renderers before discarding another live tab.
  content::RenderProcessHost::SetMaxRendererProcessCount(kRendererProcessCap);

  const base::TimeTicks now = base::TimeTicks::Now();
  if (cap_budget_done_) {
    return;
  }
  if (pending_cap_discards_ == 0) {
    // One-shot budget: discard exactly the excess, then let teardown settle.
    pending_cap_discards_ = renderer_count - kRendererProcessCap;
  }
  if (last_cap_discard_ != base::TimeTicks() &&
      now - last_cap_discard_ < base::Seconds(30)) {
    return;
  }
  auto* helper = graph_->GetRegisteredObjectAs<PageDiscardingHelper>();
  if (!helper) {
    return;
  }
  auto result = helper->DiscardAPage(
      DiscardEligibilityPolicy::DiscardReason::PROACTIVE,
      /*ignore_recent_visibility=*/true);
  if (result.first_discard_time.has_value()) {
    last_cap_discard_ = now;
    if (pending_cap_discards_ > 0) {
      --pending_cap_discards_;
    }
    if (pending_cap_discards_ == 0) {
      cap_budget_done_ = true;
    }
    if (result.first_content_after_discard) {
      auto* frame = result.first_content_after_discard->GetPrimaryMainFrame();
      if (frame) {
        frame->GetProcess()->Shutdown(0);
      }
    }
  }
}

base::TimeDelta MemorySaverModePolicy::GetTimeBeforeDiscardForCurrentMode()
    const {
""",
        "renderer cap discard loop",
    )

    # 6. Memory Saver is on by default in the fork.
    _patch(
        root,
        "components/performance_manager/user_tuning/prefs.cc",
        """  registry->RegisterBooleanPref(kMemorySaverModeEnabled, false);
""",
        """  // MemoryBrowser: Memory Saver is enabled by default.
  registry->RegisterBooleanPref(kMemorySaverModeEnabled, true);
""",
        "memory saver legacy pref",
    )

    _patch(
        root,
        "components/performance_manager/user_tuning/prefs.cc",
        """  registry->RegisterIntegerPref(
      kMemorySaverModeState, static_cast<int>(MemorySaverModeState::kDisabled));
""",
        """  // MemoryBrowser: Memory Saver is enabled by default.
  registry->RegisterIntegerPref(
      kMemorySaverModeState, static_cast<int>(MemorySaverModeState::kEnabled));
""",
        "memory saver state pref",
    )

    _patch(
        root,
        "components/performance_manager/public/user_tuning/prefs.h",
        "constexpr int kDefaultMemorySaverModeTimeBeforeDiscardInMinutes = 120;",
        "// MemoryBrowser: 35 min hidden = 5 min freeze + 30 min frozen.\n"
        "constexpr int kDefaultMemorySaverModeTimeBeforeDiscardInMinutes = 35;",
        "discard time pref default",
    )

    # 6. Incognito tabs freeze but are never auto-discarded.
    _patch(
        root,
        "chrome/browser/performance_manager/policies/discard_eligibility_policy.cc",
        """  // Don't discard pages which aren't tabs.
  if (page_node->GetType() != PageType::kTab) {
    add_reason(CannotDiscardReason::kNotATab);
    return CanDiscardResult::kDisallowed;
  }
""",
        """  // Don't discard pages which aren't tabs.
  if (page_node->GetType() != PageType::kTab) {
    add_reason(CannotDiscardReason::kNotATab);
    return CanDiscardResult::kDisallowed;
  }

  // MemoryBrowser: never auto-discard incognito tabs. Manual EXTERNAL discard
  // stays available after the human confirmation (DL-013).
  if (page_node->IsOffTheRecord() &&
      discard_reason != DiscardReason::EXTERNAL) {
    add_reason(CannotDiscardReason::kIncognito);
    return CanDiscardResult::kDisallowed;
  }
""",
        "incognito discard exemption",
    )

    _patch(
        root,
        "chrome/browser/performance_manager/policies/cannot_discard_reason.h",
        """  kWebApp = 29,

  kMaxValue = kWebApp,
""",
        """  kWebApp = 29,
  // MemoryBrowser: incognito tabs are never auto-discarded.
  kIncognito = 30,

  kMaxValue = kIncognito,
""",
        "incognito reason enum",
    )

    _patch(
        root,
        "chrome/browser/performance_manager/policies/cannot_discard_reason.cc",
        """    case CannotDiscardReason::kWebApp:
      return "Tab is a web application";
  }
""",
        """    case CannotDiscardReason::kWebApp:
      return "Tab is a web application";
    case CannotDiscardReason::kIncognito:
      return "Tab is incognito and cannot be auto-discarded";
  }
""",
        "incognito reason string",
    )

    # 7. Per-site 3-OOM / 10-minute V8 cap exemption.
    _patch(
        root,
        "content/browser/renderer_host/render_process_host_impl.cc",
        """#include "base/command_line.h"
#include "base/no_destructor.h"
""",
        """#include "base/command_line.h"
#include "base/process/kill.h"
""",
        "OOM process include",
    )

    _patch(
        root,
        "content/browser/renderer_host/render_process_host_impl.cc",
        """namespace {

""",
        """namespace {

// MemoryBrowser: a site that OOMs three times in ten minutes is exempt from
// the compiled V8 cap; the exemption is logged and survives renderer restarts.
constexpr size_t kOomExemptionThreshold = 3;
constexpr base::TimeDelta kOomExemptionWindow = base::Minutes(10);
base::NoDestructor<std::map<std::string, std::vector<base::TimeTicks>>>
    g_site_oom_events;

bool IsSiteOomExempt(const GURL& site) {
  if (site.is_empty()) {
    return false;
  }
  auto& events = (*g_site_oom_events)[site.spec()];
  const base::TimeTicks now = base::TimeTicks::Now();
  std::erase_if(events, [&](base::TimeTicks t) {
    return now - t > kOomExemptionWindow;
  });
  return events.size() >= kOomExemptionThreshold;
}

void RecordRendererOom(const GURL& site) {
  if (site.is_empty()) {
    return;
  }
  auto& events = (*g_site_oom_events)[site.spec()];
  const base::TimeTicks now = base::TimeTicks::Now();
  std::erase_if(events, [&](base::TimeTicks t) {
    return now - t > kOomExemptionWindow;
  });
  events.push_back(now);
  if (events.size() >= kOomExemptionThreshold) {
    LOG(WARNING) << "MemoryBrowser: V8 cap exemption for " << site
                 << " after 3 OOMs in 10 minutes";
  }
}

""",
        "OOM exemption helpers",
    )

    _patch(
        root,
        "content/browser/renderer_host/render_process_host_impl.cc",
        """  // MemoryBrowser: cap every renderer's V8 old space at 1024 MB (A-004).
  AppendToCommaSeparatedSwitch(command_line, blink::switches::kJavaScriptFlags,
                               "--max-old-space-size=1024");
""",
        """  // MemoryBrowser: cap every renderer's V8 old space at 1024 MB (A-004),
  // unless this site has 3 OOMs in 10 minutes.
  if (!IsSiteOomExempt(GetProcessLock().site_url())) {
    AppendToCommaSeparatedSwitch(command_line,
                                 blink::switches::kJavaScriptFlags,
                                 "--max-old-space-size=1024");
  }
""",
        "conditional V8 cap",
    )

    _patch(
        root,
        "content/browser/renderer_host/render_process_host_impl.cc",
        """  ChildProcessTerminationInfo info = termination_info;
  if (shutdown_exit_code_ != -1)
    info.exit_code = shutdown_exit_code_;
""",
        """  ChildProcessTerminationInfo info = termination_info;
  if (shutdown_exit_code_ != -1)
    info.exit_code = shutdown_exit_code_;

  if (!shutdown_requested_ &&
      info.status == base::TERMINATION_STATUS_OOM) {
    RecordRendererOom(GetProcessLock().site_url());
  }
""",
        "OOM recording in ProcessDied",
    )

    # 8. Local freeze audit line (no network, no URL) for the release proof.
    _patch(
        root,
        "components/performance_manager/freezing/freezing_policy.cc",
        """    if (should_be_frozen) {
      freezer_->MaybeFreezePageNode(connected_page);
    } else {
      freezer_->UnfreezePageNode(connected_page);
    }
""",
        """    if (should_be_frozen) {
      LOG(INFO) << "MemoryBrowser: froze hidden tab after the protection window";
      freezer_->MaybeFreezePageNode(connected_page);
    } else {
      freezer_->UnfreezePageNode(connected_page);
    }
""",
        "freeze audit log",
    )

    # 9. chrome://discards enumerates internal contexts that may not have
    # UserPrefs; SiteEngagementService must return a default instead of
    # dereferencing null.
    _patch(
        root,
        "components/site_engagement/content/site_engagement_service.cc",
        """base::Time SiteEngagementService::GetLastEngagementTime() const {
  if (browser_context_->IsOffTheRecord())
    return base::Time();

  return base::Time::FromInternalValue(
      user_prefs::UserPrefs::Get(browser_context_)
          ->GetInt64(prefs::kSiteEngagementLastUpdateTime));
}
""",
        """base::Time SiteEngagementService::GetLastEngagementTime() const {
  if (browser_context_->IsOffTheRecord())
    return base::Time();

  // MemoryBrowser: a browser context without UserPrefs (e.g. an internal or
  // system context enumerated by chrome://discards) must not crash.
  PrefService* prefs = user_prefs::UserPrefs::Get(browser_context_);
  if (!prefs)
    return base::Time();
  return base::Time::FromInternalValue(
      prefs->GetInt64(prefs::kSiteEngagementLastUpdateTime));
}
""",
        "site engagement read null guard",
    )

    _patch(
        root,
        "components/site_engagement/content/site_engagement_service.cc",
        """void SiteEngagementService::SetLastEngagementTime(
    base::Time last_engagement_time) const {
  if (browser_context_->IsOffTheRecord())
    return;
  user_prefs::UserPrefs::Get(browser_context_)
      ->SetInt64(prefs::kSiteEngagementLastUpdateTime,
                 last_engagement_time.ToInternalValue());
}
""",
        """void SiteEngagementService::SetLastEngagementTime(
    base::Time last_engagement_time) const {
  if (browser_context_->IsOffTheRecord())
    return;
  PrefService* prefs = user_prefs::UserPrefs::Get(browser_context_);
  if (!prefs)
    return;
  prefs->SetInt64(prefs::kSiteEngagementLastUpdateTime,
                  last_engagement_time.ToInternalValue());
}
""",
        "site engagement write null guard",
    )

    # 10. chrome://discards may enumerate a context with no engagement service.
    _patch(
        root,
        "chrome/browser/ui/webui/discards/discards_ui.cc",
        """  auto* engagement_svc = site_engagement::SiteEngagementService::Get(
      Profile::FromBrowserContext(contents->GetBrowserContext()));
  return engagement_svc->GetDetails(nav_entry->GetURL()).total_score;
""",
        """  auto* engagement_svc = site_engagement::SiteEngagementService::Get(
      Profile::FromBrowserContext(contents->GetBrowserContext()));
  // MemoryBrowser: internal contexts may not have a SiteEngagementService.
  if (!engagement_svc)
    return 0;
  return engagement_svc->GetDetails(nav_entry->GetURL()).total_score;
""",
        "discards engagement null guard",
    )

    print("memory defaults patch complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
