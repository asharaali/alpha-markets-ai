import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { kickoffTime, pct } from "../lib/slate";
import type { Outcomes } from "../pages/Politics";
import { useFeeds, type ShellFeeds } from "./feeds";

interface Item { key: string; body: ReactNode }
interface Group { tag: string; label: string; items: Item[] }

const signed = (v: number) => `${v > 0 ? "+" : ""}${v.toFixed(2)}%`;

/** Leading outcome of a chamber market; "WON" once it has settled. */
const chamber = (name: string, o?: Outcomes): Item | null => {
  const top = [...(o?.rows ?? [])].sort((a, b) => b.prob - a.prob)[0];
  if (!top || !Number.isFinite(top.prob)) return null;
  return { key: name, body: <>{name} {top.label} <b>{o?.settled ? "WON" : pct(top.prob)}</b></> };
};

/** Each group is built only from data that came back; a failed or empty feed simply drops out. */
export function tickerGroups({ slate, macro, politics }: ShellFeeds): Group[] {
  const groups: Group[] = [];
  const games = slate.data?.games?.map((g) => g.game) ?? [];
  if (games.length) {
    groups.push({ tag: "nfl", label: "NFL", items: games.map((g) => ({
      key: g.game_id,
      body: g.completed
        ? <>{g.away} {g.away_score} @ {g.home} {g.home_score} <em>FINAL</em></>
        : <>{g.away} @ {g.home} <em>{kickoffTime(g.kickoff)}</em></>,
    })) });
  }
  const quotes = (macro.data?.sections?.markets?.quotes ?? []).filter((q) => Number.isFinite(q.price));
  if (quotes.length) {
    groups.push({ tag: "macro", label: "MACRO", items: quotes.map((q) => ({
      key: q.symbol,
      body: <>{q.symbol} {q.price.toLocaleString([], { maximumFractionDigits: 2 })}
        {q.change_pct != null && <b className={q.change_pct > 0 ? "good" : q.change_pct < 0 ? "bad" : undefined}> {signed(q.change_pct)}</b>}</>,
    })) });
  }
  const m = politics.data?.sections?.markets;
  const chambers = [chamber("HOUSE", m?.control_house), chamber("SENATE", m?.control_senate)].filter((x): x is Item => x != null);
  if (chambers.length) groups.push({ tag: "politics", label: "POLITICS", items: chambers });
  return groups;
}

function Track({ groups, hidden }: { groups: Group[]; hidden?: boolean }) {
  return (
    <div className="ticker-run" aria-hidden={hidden || undefined}>
      {groups.map((g) => (
        <span key={g.tag} className={`ticker-group ticker-group-${g.tag}`}>
          <span className="ticker-tag">{g.label}</span>
          {g.items.map((it) => <span key={it.key} className="ticker-item mono">{it.body}</span>)}
        </span>
      ))}
    </div>
  );
}

export function Ticker() {
  const feeds = useFeeds();
  const { data, status } = feeds.slate;
  const groups = tickerGroups(feeds);
  const trackRef = useRef<HTMLDivElement>(null);
  const [overflow, setOverflow] = useState(false);
  const sig = groups.map((g) => `${g.tag}:${g.items.length}`).join("|");

  // Scroll as a marquee only when the items don't fit; the duplicate run makes the loop seamless.
  useLayoutEffect(() => {
    const el = trackRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const check = () => {
      const run = el.querySelector<HTMLElement>(".ticker-run");
      setOverflow(!!run && run.scrollWidth > el.clientWidth);
    };
    check();
    const ro = new ResizeObserver(check);
    ro.observe(el);
    return () => ro.disconnect();
  }, [sig]);

  return (
    <div className="ticker" aria-label="Ticker">
      <span className={`chip chip-${status.toLowerCase()}`}>{data ? `NFL WK ${data.week}` : `NFL ${status}`}</span>
      <div ref={trackRef} className={`ticker-track${overflow ? " marquee" : ""}`} tabIndex={overflow ? 0 : undefined}
        aria-label={overflow ? "Ticker items, scrolling" : undefined}>
        {groups.length === 0 ? <span className="ticker-empty">No market data</span> : (
          <div className="ticker-reel">
            <Track groups={groups} />
            {overflow && <Track groups={groups} hidden />}
          </div>
        )}
      </div>
    </div>
  );
}
