import { Panel } from "../components/Panel";
import { isDemo, useApi } from "../lib/api";

/** The Odds API credit budget (backend app.data.odds_budget). Every field optional: an older
 *  backend, or an unconfigured key, sends less or nothing at all. */
export interface OddsBudget {
  configured?: boolean;
  remaining?: number | null;
  plan_total?: number;
  monthly_budget?: number;
  spent_this_month?: number;
  calls_this_month?: number;
  projected_month_end?: number | null;
  mode?: "normal" | "backoff" | "off_hours" | "exhausted" | "disabled" | string;
  effective_ttl_s?: number;
  reset_note?: string;
}

interface Jobs {
  enabled: boolean;
  jobs: Record<string, { runs: number; errors: number; last_run: number | null; last_error: string | null }>;
  odds?: OddsBudget | null;
}

/** Configured intervals (render.yaml); the endpoint does not report them. */
const INTERVAL_SEC: Record<string, number> = { market_snapshots: 600, grading: 1800 };
const DEFAULT_INTERVAL = 3600;

const age = (sec: number) => (sec < 3600 ? `${Math.round(sec / 60)}m` : `${(sec / 3600).toFixed(1)}h`);
const n = (v: number | null | undefined) => (v == null ? "?" : v.toLocaleString("en-US"));

const MODE_LABEL: Record<string, string> = {
  normal: "NORMAL", backoff: "BACKING OFF", off_hours: "OFF-HOURS", exhausted: "PAUSED", disabled: "OFF",
};
const MODE_CLASS: Record<string, string> = {
  normal: "verdict-good", off_hours: "verdict-good", backoff: "verdict-warn", exhausted: "verdict-bad",
};

function OddsCredits({ odds }: { odds: OddsBudget }) {
  if (odds.configured === false) {
    return <p className="odds-credits muted" data-testid="odds-credits">Odds API credits · no key set, cross-check off</p>;
  }
  const mode = odds.mode ?? "normal";
  const ttl = odds.effective_ttl_s ? ` · refresh every ${age(odds.effective_ttl_s)}` : "";
  const projected = odds.projected_month_end != null ? ` · on pace for ${n(odds.projected_month_end)}` : "";
  return (
    <p className="odds-credits" data-testid="odds-credits">
      <span className="mono">Odds API credits</span>
      {" · "}remaining {n(odds.remaining)} of {n(odds.plan_total ?? 20000)}
      {" · "}spent this month {n(odds.spent_this_month)} / {n(odds.monthly_budget ?? 16000)} budget
      {projected}{ttl}
      {" · "}mode <span className={MODE_CLASS[mode] ?? ""}>{MODE_LABEL[mode] ?? mode.toUpperCase()}</span>
      {mode === "exhausted" || mode === "backoff" ? <span className="odds-note"> · {odds.reset_note}</span> : null}
    </p>
  );
}

export function JobsHealth() {
  const { data, status, asOf, error } = useApi<Jobs>("/status/jobs", {
    maxAgeSec: 1200, refreshSec: 120,
    asOf: (d) => Math.max(0, ...Object.values(d.jobs).map((j) => j.last_run ?? 0)) || null,
  });
  // A demo snapshot is frozen in time: measure ages against the snapshot, not today.
  const now = isDemo() && asOf ? asOf : Date.now() / 1000;
  return (
    <Panel title="Background jobs" source="scheduler" status={status} asOf={asOf} error={error}>
      <table className="table">
        <thead><tr><th>Job</th><th className="r">Last run</th><th className="r">Errors</th><th>State</th></tr></thead>
        <tbody>{Object.entries(data?.jobs ?? {}).map(([name, j]) => {
          const since = j.last_run ? now - j.last_run : Infinity;
          const stale = since > 3 * (INTERVAL_SEC[name] ?? DEFAULT_INTERVAL);
          return (
            <tr key={name}>
              <td className="mono">{name}</td>
              <td className="num r">{Number.isFinite(since) ? age(since) : "never"}</td>
              <td className="num r">{j.errors}</td>
              <td className={stale || j.last_error ? "verdict-bad" : "verdict-good"}>{j.last_error ? "ERROR" : stale ? "STALE" : "OK"}</td>
            </tr>
          );
        })}</tbody>
      </table>
      {data?.odds ? <OddsCredits odds={data.odds} /> : null}
    </Panel>
  );
}
