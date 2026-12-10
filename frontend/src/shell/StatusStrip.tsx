import { useSession } from "../auth";
import { stamp } from "../components/Panel";
import { isDemo, type PanelStatus } from "../lib/api";
import { latestAsOf, rollUp, useFeeds } from "./feeds";

const SHORT: Record<PanelStatus, string> = { LIVE: "LIVE", STALE: "STALE", ERROR: "ERR", DEMO: "DEMO", LOADING: "…", OFF: "OFF" };

/** Thin bottom bar: one honest roll-up of the shell feeds, the newest as-of, and who is looking. */
export function StatusStrip() {
  const { slate, macro, politics } = useFeeds();
  const { user } = useSession();
  const demo = isDemo();
  const feeds = [["NFL", slate], ["MACRO", macro], ["POL", politics]] as const;
  const status = rollUp(feeds.map(([, s]) => s.status));
  const asOf = latestAsOf(feeds.map(([, s]) => s));
  return (
    <footer className="status-strip" role="status" aria-label="Terminal status">
      <span className={`chip chip-${status.toLowerCase()}`}>{status}</span>
      <span className="status-feeds">
        {feeds.map(([name, s]) => (
          <span key={name} className={`status-feed feed-${s.status.toLowerCase()}`} title={s.error ?? s.status}>
            {name} {SHORT[s.status]}
          </span>
        ))}
      </span>
      <span className="status-asof">UPDATED {asOf != null ? <time dateTime={new Date(asOf * 1000).toISOString()}>{stamp(asOf)}</time> : "—"}</span>
      <span className="status-session">{demo ? "DEMO SESSION" : `SIGNED IN${user ? ` · ${user}` : ""}`}</span>
    </footer>
  );
}
