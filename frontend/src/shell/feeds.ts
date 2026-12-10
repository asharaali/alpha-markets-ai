import { createContext, useContext } from "react";
import { useApi, type ApiState, type PanelStatus } from "../lib/api";
import { slateAsOf, type Slate } from "../lib/slate";
import type { MacroBlob } from "../panels/macro/types";
import type { PoliticsBlob } from "../pages/Politics";

/** The three shell-level feeds the ticker and status strip share (one fetch each, not one per consumer). */
export interface ShellFeeds { slate: ApiState<Slate>; macro: ApiState<MacroBlob>; politics: ApiState<PoliticsBlob> }

const builtAt = (d: { built_at?: number }) => d.built_at ?? null;

export function useShellFeeds(): ShellFeeds {
  const slate = useApi<Slate>("/slate", { maxAgeSec: 3600, asOf: slateAsOf, refreshSec: 300 });
  const macro = useApi<MacroBlob>("/macro", { maxAgeSec: 1800, asOf: builtAt, refreshSec: 300 });
  const politics = useApi<PoliticsBlob>("/politics", { maxAgeSec: 3600, asOf: builtAt, refreshSec: 600 });
  return { slate, macro, politics };
}

export const FeedsContext = createContext<ShellFeeds | null>(null);

export function useFeeds(): ShellFeeds {
  const f = useContext(FeedsContext);
  if (!f) throw new Error("useFeeds outside FeedsContext");
  return f;
}

/**
 * One honest status for the whole shell. LIVE only when every feed that answered is fresh and none failed;
 * a mix of fresh and stale/failed feeds reads STALE; ERROR only when nothing answered at all.
 */
export function rollUp(states: PanelStatus[]): PanelStatus {
  if (states.includes("DEMO")) return "DEMO";
  const settled = states.filter((s) => s !== "LOADING");
  if (settled.length === 0) return "LOADING";
  if (settled.every((s) => s === "ERROR")) return "ERROR";
  if (settled.every((s) => s === "LIVE") && settled.length === states.length) return "LIVE";
  if (settled.every((s) => s === "LIVE")) return "LOADING";
  return "STALE";
}

/** Newest as-of across feeds that actually returned data (epoch seconds). */
export const latestAsOf = (states: ApiState<unknown>[]): number | null => {
  const ts = states.filter((s) => s.data != null && s.asOf != null).map((s) => s.asOf as number);
  return ts.length ? Math.max(...ts) : null;
};
