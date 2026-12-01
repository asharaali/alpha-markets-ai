import { stamp } from "../components/Panel";
import { edge, pct } from "./format";
import type { ModelXView, XContext } from "./types";

const MARK = { PROVEN: "●", WATCHING: "○", FAILING: "✕" } as const;
export const X_DISCLAIMER = "Context only. Not a recommendation until this signal is PROVEN.";

/** "x.com/1234…" for a status URL, host alone otherwise; null for anything not http(s). */
function postLabel(url: string): string | null {
  try {
    const u = new URL(url);
    if (u.protocol !== "https:" && u.protocol !== "http:") return null;
    const host = u.hostname.replace(/^www\./, "");
    const id = u.pathname.match(/\/status(?:es)?\/(\d+)/)?.[1];
    return id ? `${host}/${id}` : host || "post";
  } catch {
    return null;
  }
}

export function XContextBlock({ x, modelX }: { x: XContext; modelX?: ModelXView }) {
  const status = x.status;
  const posts = x.posts
    .map((p) => ({ ...p, label: postLabel(p.url) }))
    .filter((p): p is typeof p & { label: string } => p.label != null);
  return (
    <section className={`x-context x-${status.toLowerCase()}`} aria-label="X context">
      {x.hard_news && (
        <p className="x-hard-news" role="alert"><b>HARD NEWS</b> {x.hard_news_text.trim() || "Hard news on this game."}</p>
      )}
      <p className="x-head">
        <em>X CONTEXT</em>
        <span className={`chip chip-x-${status.toLowerCase()}`}>{status}</span>
        {x.as_of != null && <span className="x-asof">X research as of <time>{stamp(x.as_of)}</time></span>}
        {status === "STALE" && <span className="x-stale-note">not live</span>}
      </p>
      {status !== "OFF" && x.summary.trim() && <p className="x-summary">{x.summary}</p>}
      {status !== "OFF" && posts.length > 0 && (
        <p className="x-posts">
          {posts.map((p, i) => (
            <a key={`${p.url}-${i}`} href={p.url} target="_blank" rel="noopener noreferrer" title={p.posted_at ?? p.url}>{p.label}</a>
          ))}
        </p>
      )}
      {modelX?.applied && <ModelX m={modelX} />}
      <p className="x-foot">{X_DISCLAIMER}</p>
    </section>
  );
}

function ModelX({ m }: { m: ModelXView }) {
  const ev = m.evidence;
  const reasons = m.adjustment ?? (m.reasons ?? []).join("; ");
  return (
    <div className="model-x" aria-label="Model + X">
      <span className="mx-label">MODEL + X</span>
      <span className={`evidence-chip ev-${ev.state.toLowerCase()}`}>{MARK[ev.state]} {ev.state} ({ev.calls} calls)</span>
      {m.hit != null && <span className="num">hit {pct(m.hit)}</span>}
      {m.edge_cents != null && <span className="num">edge {edge(m.edge_cents)} after fees</span>}
      {reasons && <span className="mx-adj">{reasons}</span>}
      {ev.state === "PROVEN" && m.stake > 0
        ? <span className="num" title={m.sizing_note}>stake ${m.stake.toFixed(2)} ({m.contracts} contracts){m.capped_by ? ` · ${m.capped_by}` : ""}</span>
        : <span>{ev.state === "PROVEN" && m.sizing_note ? `no stake: ${m.sizing_note}` : "no stake until proven"}</span>}
    </div>
  );
}
