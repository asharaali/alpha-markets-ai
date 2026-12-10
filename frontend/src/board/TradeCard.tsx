import { kickoffTime } from "../lib/slate";
import { cents, edge, pct } from "./format";
import type { BoardCard } from "./types";
import { InjuriesBlock, LiveChip } from "./EspnBlock";
import { XContextBlock } from "./XContextBlock";

const MARK = { PROVEN: "●", WATCHING: "○", FAILING: "✕" } as const;

/** Column labels for the ruled board rows; Board renders them once as a header, each cell repeats its own for mobile/AT. */
const BOARD_COLUMNS = ["", "Matchup / selection", "Kickoff", "Hit", "Price", "Edge", "Evidence", "Max entry", "Stake", ""] as const;
const NUMERIC = new Set<string>(["Kickoff", "Hit", "Price", "Edge", "Max entry", "Stake"]);

export function BoardHead() {
  return (
    <div className="trade-head" aria-hidden="true">
      {BOARD_COLUMNS.map((c, i) => (
        <span key={i} className={NUMERIC.has(c) ? "r" : undefined}>
          {c}{c === "Edge" && <small> after fees</small>}
        </span>
      ))}
    </div>
  );
}

export function TradeCard({ card, onTrade }: { card: BoardCard; onTrade: (c: BoardCard) => void }) {
  const ev = card.evidence;
  const state = ev.state.toLowerCase();
  return (
    <article className={`trade-card state-${state}`}>
      <div className="trade-row">
        <span className={`state-mark mark-${state}`} title={ev.state} aria-hidden="true" />
        <header className="tr-match">
          <h3>{card.matchup}</h3>
          {card.live && <LiveChip live={card.live} />}
          <span className="muted">{card.selection} · {card.side.toUpperCase()} · Kalshi</span>
        </header>
        {/* display: contents on desktop (cells join the row grid); a labelled mini-grid when stacked on mobile. */}
        <div className="tr-figs">
          <span className="fig tr-kick"><em className="fig-l">KICKOFF</em> <b className="num">{card.kickoff ? kickoffTime(card.kickoff) : "—"}</b></span>
          <span className="fig tr-hit" title={`Model's raw estimate: ${pct(card.raw_hit)}. Shown: what calls like this have actually hit.`}>
            <em className="fig-l">HIT</em> <b className="num">{pct(card.hit)}</b></span>
          <span className="fig tr-price"><em className="fig-l">PRICE</em> <b className="num">{cents(card.price)}</b></span>
          <span className="fig tr-edge"><em className="fig-l">EDGE</em> <b className="num good">{edge(card.edge_cents)}</b> <small className="fig-l">after fees</small></span>
          <span className="tr-ev">
            <span className={`evidence-chip ev-${state}`}>{MARK[ev.state]} {ev.state} ({ev.calls} calls)</span>
          </span>
          <span className="fig tr-max"><em className="fig-l">MAX ENTRY</em> <b className="num">{cents(card.max_entry_price)}</b></span>
          <span className="fig tr-stake" title={card.sizing_note}>
            <em className="fig-l">STAKE</em> <b className={`num${card.stake > 0 ? "" : " muted"}`}>{card.stake > 0 ? `$${card.stake.toFixed(2)}` : "—"}</b>
          </span>
        </div>
        <button className="trade-btn" onClick={() => onTrade(card)}>TRADE</button>
      </div>
      <div className="trade-detail">
        {card.reasons.length > 0 && <p className="why"><em>why:</em> <span>{card.reasons.join(" · ")}</span></p>}
        <p className="record">
          <span>{ev.reason}</span>
          {ev.roi_after_fees != null && <span className="num"> · ROI after fees {(ev.roi_after_fees * 100).toFixed(1)}%</span>}
          {card.stake > 0
            ? <span className="num" title={card.sizing_note}> · stake ${card.stake.toFixed(2)} ({card.contracts} contracts){card.capped_by ? ` · ${card.capped_by}` : ""}</span>
            : <span> · {ev.state === "PROVEN" ? `no stake: ${card.sizing_note}` : "no stake until proven"}</span>}
        </p>
        {card.injuries && <InjuriesBlock inj={card.injuries} matchup={card.matchup} />}
        {card.missing.length > 0 && <p className="missing">{card.missing.join(" ")}</p>}
        {card.x_context && <XContextBlock x={card.x_context} modelX={card.model_x} />}
      </div>
    </article>
  );
}
