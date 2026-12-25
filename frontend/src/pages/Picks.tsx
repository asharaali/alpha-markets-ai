import { useState } from "react";
import { InjuriesBlock } from "../board/EspnBlock";
import type { CardInjuries } from "../board/types";
import { Panel, stamp } from "../components/Panel";
import { useApi, type ApiState, type PanelStatus } from "../lib/api";
import { combine, MAX_LEGS, toggle, type Leg } from "../lib/parlay";

export interface SheetRow { selection: string; ticker: string; side: string; market: string; price: number | null;
  model: number | null; book: number | null; fair: number | null; max_price: number | null;
  edge_cents: number | null; clears: boolean; why: string }
export interface Sheet { id: string; sport: string; league: string; matchup: string; start: number | null; started: boolean;
  projected: { away: string; home: string; away_score: number; home_score: number } | null;
  rows: SheetRow[]; injuries: CardInjuries | null; notes: string[]; verdict: "BET" | "PASS"; paper: boolean;
  pick: SheetRow | null; reason: string }
export interface SportRecord { picks: number; settled: number; won: number; needed: number; roi: number | null;
  ci95: [number, number] | null; state: "PROVEN" | "WATCHING" | "FAILING" }
export interface SheetsData { ready: boolean; built_at?: number; sheets: Sheet[]; errors?: string[];
  record?: { sports: Record<string, SportRecord> } }

const pct = (p: number | null) => (p == null ? "—" : `${Math.round(p * 100)}%`);
const cents = (p: number | null) => (p == null ? "—" : `${Math.round(p * 100)}¢`);
const signed = (p: number) => `${p > 0 ? "+" : ""}${(p * 100).toFixed(1)}%`;
const SPORTS = [["all", "All"], ["nfl", "NFL"], ["soccer", "Soccer"], ["tennis", "Tennis"]] as const;

function status(s: ApiState<SheetsData>): PanelStatus {
  return s.data && !s.data.ready ? "LOADING" : s.status;
}

function Game({ s, inSlip, onLeg }: { s: Sheet; inSlip: boolean; onLeg: (l: Leg) => void }) {
  const [open, setOpen] = useState(s.pick != null);
  const verdict = s.verdict === "BET" ? "BET" : s.paper ? "PAPER PICK" : "PASS";
  const p = s.pick;
  return (
    <article className="gs" aria-label={s.matchup}>
      <button className="gs-head" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className={`gs-verdict gs-${s.verdict === "BET" ? "bet" : s.paper ? "paper" : "pass"}`}>{verdict}</span>
        <span className="gs-game"><b>{s.matchup}</b>
          <small className="muted">{s.league}{s.notes.length > 0 && ` · ${s.notes.join(" ")}`} · {s.started ? "started" : s.start ? stamp(s.start) : "time unknown"}</small></span>
        {s.projected && <span className="gs-proj"><small className="muted">Projected</small>
          <b className="num">{s.projected.away} {s.projected.away_score.toFixed(1)} – {s.projected.home} {s.projected.home_score.toFixed(1)}</b></span>}
      </button>
      {p && p.price != null && p.fair != null && (
        <p className="gs-pick"><b>{p.selection}</b> at {cents(p.price)}. Pay no more than <b>{cents(p.max_price)}</b>.
          <button aria-pressed={inSlip} onClick={() => onLeg({ event: s.id, matchup: s.matchup, selection: p.selection,
            price: p.price!, fair: p.fair!, proven: s.verdict === "BET" })}>{inSlip ? "Remove from parlay" : "Add to parlay"}</button></p>)}
      <p className="gs-why muted">{s.reason}</p>
      {open && (<>
        <div className="gs-scroll"><table className="gs-table">
          <thead><tr><th>Side</th><th className="r">Kalshi</th><th className="r">Our model</th><th className="r">Sportsbooks</th><th className="r">Max price</th></tr></thead>
          <tbody>{s.rows.map((r) => (
            <tr key={r.ticker + r.side} className={r.clears ? "good" : undefined} title={r.why}>
              <td>{r.selection}</td><td className="num r">{cents(r.price)}</td><td className="num r">{pct(r.model)}</td>
              <td className="num r">{pct(r.book)}</td><td className="num r">{cents(r.max_price)}</td></tr>))}
          </tbody></table></div>
        {s.injuries && <InjuriesBlock inj={s.injuries} matchup={s.matchup} />}
      </>)}
    </article>
  );
}

function Parlay({ slip, anyPicks, onLeg }: { slip: Leg[]; anyPicks: boolean; onLeg: (l: Leg) => void }) {
  if (!anyPicks) return <p className="gs-why">No parlay today. Legs only come from games with a pick, and there are none.</p>;
  if (slip.length === 0) return <p className="gs-why">Add 2 to {MAX_LEGS} picks from different games.</p>;
  const c = combine(slip);
  return (<>
    <ul className="gs-slip">{slip.map((l) => (
      <li key={l.event}><span><b>{l.selection}</b> <small className="muted">{l.matchup}</small></span>
        <button aria-label={`Remove ${l.selection}`} onClick={() => onLeg(l)}>Remove</button></li>))}</ul>
    {slip.length < 2 ? <p className="gs-why">Add one more pick to make a parlay.</p> : (<>
      <p className="gs-pick">Hits about <b>{pct(c.fair)}</b> of the time. {c.max == null ? "Not worth buying at any price."
        : <>Take it only if Kalshi quotes <b>{cents(c.max)}</b> or less.</>}</p>
      <p className="gs-why muted">{c.proven ? "Every leg has a proven record." : "Paper only: at least one leg isn't proven yet."} Kalshi
        quotes parlays on request, so check its price before you accept.</p></>)}
  </>);
}

function Track({ rec }: { rec: Record<string, SportRecord> }) {
  return (
    <table className="gs-table"><thead><tr><th>Sport</th><th className="r">Graded</th><th className="r">Won</th><th className="r">Return</th><th className="r">Status</th></tr></thead>
      <tbody>{SPORTS.slice(1).filter(([k]) => rec[k]).map(([k, label]) => { const r = rec[k]; return (
        <tr key={k}><td>{label}</td><td className="num r">{r.settled}/{r.needed}</td><td className="num r">{r.won}</td>
          <td className="num r" title={r.ci95 ? `95% range ${signed(r.ci95[0])} to ${signed(r.ci95[1])}` : undefined}>{r.roi == null ? "—" : signed(r.roi)}</td>
          <td className={`r ${r.state === "PROVEN" ? "good" : r.state === "FAILING" ? "bad" : "muted"}`}>{r.state}</td></tr>); })}</tbody></table>
  );
}

export function Picks() {
  const state = useApi<SheetsData>("/sheets", { maxAgeSec: 1800, asOf: (d) => d.built_at ?? null, refreshSec: 120 });
  const [sport, setSport] = useState<string>("all");
  const [slip, setSlip] = useState<Leg[]>([]);
  const sheets = state.data?.sheets ?? [];
  const shown = sheets.filter((s) => !s.started && (sport === "all" || s.sport === sport));
  const bets = sheets.filter((s) => s.verdict === "BET").length;
  const papers = sheets.filter((s) => s.paper).length;
  // Prices move: always use the current sheet for a chosen leg, and drop it once its pick is gone.
  const live = slip.flatMap((l) => {
    const s = sheets.find((x) => x.id === l.event);
    return s?.pick && s.pick.selection === l.selection && s.pick.price != null && s.pick.fair != null
      ? [{ ...l, price: s.pick.price, fair: s.pick.fair, proven: s.verdict === "BET" }] : [];
  });
  const onLeg = (l: Leg) => setSlip(toggle(live, l));
  return (
    <div className="gs-page">
      <Panel title="Picks" source="Kalshi · sportsbooks via ESPN and The Odds API · our models" status={status(state)} asOf={state.asOf} error={state.error}>
        <p className="gs-lead"><b>{bets > 0 ? `${bets} bet${bets > 1 ? "s" : ""} today` : "No bets today"}</b>
          <span className="muted"> {papers > 0 ? `${papers} paper pick${papers > 1 ? "s" : ""} being tracked. ` : ""}A side has to beat both our model and the sportsbooks after fees.</span></p>
        <div className="board-controls" role="group" aria-label="Sport">{SPORTS.map(([k, label]) => (
          <button key={k} className={sport === k ? "on" : ""} aria-pressed={sport === k} onClick={() => setSport(k)}>{label}</button>))}</div>
        {state.data?.errors && state.data.errors.length > 0 && <p className="warn small">Some sources failed: {state.data.errors.join("; ")}</p>}
        {shown.length === 0 ? <p className="gs-why">No upcoming games here in the next few days.</p>
          : shown.map((s) => <Game key={s.id} s={s} inSlip={live.some((l) => l.event === s.id)} onLeg={onLeg} />)}
      </Panel>
      <div className="gs-side">
        <Panel title="Parlay" source="Different games only" status={status(state)} asOf={null} error={state.error}>
          <Parlay slip={live} anyPicks={bets + papers > 0} onLeg={onLeg} /></Panel>
        <Panel title="Paper record" source="Graded by Kalshi results" status={status(state)} asOf={null} error={state.error}>
          {state.data?.record && <Track rec={state.data.record.sports} />}
          <p className="gs-why muted">A sport turns PROVEN after 150 graded picks with a profit too steady to be luck. Until then its picks are paper.</p></Panel>
      </div>
    </div>
  );
}
