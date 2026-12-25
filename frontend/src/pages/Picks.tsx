import { useState, type FormEvent } from "react";
import { InjuriesBlock } from "../board/EspnBlock";
import type { CardInjuries } from "../board/types";
import { Panel, stamp } from "../components/Panel";
import { useApi, type ApiState, type PanelStatus } from "../lib/api";
import { check, legChance, toggle, type Leg } from "../lib/parlay";

export interface SheetRow { selection: string; ticker: string; side: string; market: string; bid: number | null; price: number | null;
  model: number | null; book: number | null; fair: number | null; max_price: number | null;
  edge_cents: number | null; clears: boolean; why: string }
export interface Prop { ticker: string; kind: string; name: string; bid: number; price: number }
export interface ValueParlay { legs: { matchup: string; selection: string }[]; fair: number; max_quote: number; proven: boolean }
export interface Sheet { id: string; sport: string; league: string; matchup: string; start: number | null; started: boolean;
  projected: { away: string; home: string; away_score: number; home_score: number } | null;
  rows: SheetRow[]; props?: Prop[]; injuries: CardInjuries | null; notes: string[]; verdict: "BET" | "PASS"; paper: boolean;
  pick: SheetRow | null; reason: string }
export interface SportRecord { picks: number; settled: number; won: number; needed: number; roi: number | null;
  ci95: [number, number] | null; state: "PROVEN" | "WATCHING" | "FAILING" }
export interface SheetsData { ready: boolean; built_at?: number; sheets: Sheet[]; errors?: string[]; parlay?: ValueParlay | null; alerts_on?: boolean;
  record?: { sports: Record<string, SportRecord> } }

const pct = (p: number | null) => (p == null ? "—" : `${Math.round(p * 100)}%`);
const cents = (p: number | null) => (p == null ? "—" : `${Math.round(p * 100)}¢`);
const signed = (p: number) => `${p > 0 ? "+" : ""}${(p * 100).toFixed(1)}%`;
const tenth = (p: number) => `${(p * 100).toFixed(1).replace(/\.0$/, "")}¢`;
const odds = (p: number) => (p >= 0.1 ? `${Math.round(p * 100)}%` : p >= 0.001 ? `${(p * 100).toFixed(1)}%` : "under 0.1%");
const SPORTS = [["all", "All"], ["nfl", "NFL"], ["soccer", "Soccer"], ["tennis", "Tennis"]] as const;

function status(s: ApiState<SheetsData>): PanelStatus {
  return s.data && !s.data.ready ? "LOADING" : s.status;
}

const legKey = (s: Sheet, r: SheetRow) => `${s.id}|${r.ticker}|${r.side}`;
function toLeg(s: Sheet, r: SheetRow): Leg | null {
  const c = legChance(r);
  return c && { key: legKey(s, r), game: s.matchup, selection: r.selection, ...c };
}

const propLeg = (s: Sheet, p: Prop): Leg => ({ key: `${s.id}|${p.ticker}|yes`, game: s.matchup,
  selection: `${p.name} ${p.kind.toLowerCase()}`, chance: (p.bid + p.price) / 2, source: "Kalshi price" });

function AddLeg({ leg, slip, onLeg }: { leg: Leg | null; slip: Leg[]; onLeg: (l: Leg) => void }) {
  if (!leg) return null;
  const on = slip.some((l) => l.key === leg.key);
  return <button className="gs-add" aria-pressed={on} aria-label={`${on ? "Remove" : "Add"} ${leg.selection}, ${leg.game}`}
    onClick={() => onLeg(leg)}>{on ? "Remove" : "Add"}</button>;
}

const SHOW = 12;
function Props({ s, slip, onLeg }: { s: Sheet; slip: Leg[]; onLeg: (l: Leg) => void }) {
  const props = s.props ?? [];
  const kinds = [...new Set(props.map((p) => p.kind))];
  const [kind, setKind] = useState(kinds[0] ?? "");
  const [q, setQ] = useState("");
  if (props.length === 0) return null;
  const hits = props.filter((p) => p.kind === kind && p.name.toLowerCase().includes(q.trim().toLowerCase()));
  return (
    <section aria-label={`Player props, ${s.matchup}`}>
      <div className="board-controls gs-props"><b>Player props</b>
        <select aria-label="Prop type" value={kind} onChange={(e) => setKind(e.target.value)}>{kinds.map((k) => <option key={k}>{k}</option>)}</select>
        <input aria-label="Find a player" placeholder="Find a player" value={q} onChange={(e) => setQ(e.target.value)} /></div>
      <p className="gs-why muted">For building parlays, not picks. In 103 past games Kalshi's prop prices were accurate, so we have no edge here. Props under 5¢ are left out: touchdown ones lost about half the money bet.</p>
      <table className="gs-table"><thead><tr><th>Prop</th><th className="r">Kalshi</th><th className="r">Chance</th><th className="r">Parlay</th></tr></thead>
        <tbody>{hits.slice(0, SHOW).map((p) => { const leg = propLeg(s, p); return (
          <tr key={p.ticker}><td>{p.name}</td><td className="num r">{cents(p.price)}</td><td className="num r">{pct(leg.chance)}</td>
            <td className="r"><AddLeg leg={leg} slip={slip} onLeg={onLeg} /></td></tr>); })}</tbody></table>
      {hits.length === 0 && <p className="gs-why">No match.</p>}
      {hits.length > SHOW && <p className="gs-why muted">Showing {SHOW} of {hits.length}. Search a player to see the rest.</p>}
    </section>
  );
}

function Game({ s, slip, onLeg }: { s: Sheet; slip: Leg[]; onLeg: (l: Leg) => void }) {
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
          <AddLeg leg={toLeg(s, p)} slip={slip} onLeg={onLeg} /></p>)}
      <p className="gs-why muted">{s.reason}</p>
      {open && (<>
        <div className="gs-scroll"><table className="gs-table">
          <thead><tr><th>Side</th><th className="r">Kalshi</th><th className="r">Our model</th><th className="r">Sportsbooks</th><th className="r">Max price</th><th className="r">Parlay</th></tr></thead>
          <tbody>{s.rows.map((r) => (
            <tr key={r.ticker + r.side} className={r.clears ? "good" : undefined} title={r.why}>
              <td>{r.selection}</td><td className="num r">{cents(r.price)}</td><td className="num r">{pct(r.model)}</td>
              <td className="num r">{pct(r.book)}</td><td className="num r">{cents(r.max_price)}</td>
              <td className="r"><AddLeg leg={toLeg(s, r)} slip={slip} onLeg={onLeg} /></td></tr>))}
          </tbody></table></div>
        <Props s={s} slip={slip} onLeg={onLeg} />
        {s.injuries && <InjuriesBlock inj={s.injuries} matchup={s.matchup} />}
      </>)}
    </article>
  );
}

function Parlay({ slip, games, onLeg }: { slip: Leg[]; games: string[]; onLeg: (l: Leg) => void }) {
  const [quote, setQuote] = useState("");
  const [f, setF] = useState({ selection: "", game: "", chance: "" });
  const [error, setError] = useState("");
  const c = check(slip, quote.trim() === "" ? null : Number(quote) / 100);
  const badQuote = quote.trim() !== "" && !(Number(quote) > 0 && Number(quote) < 100);
  const add = (e: FormEvent) => {
    e.preventDefault();
    const chance = Number(f.chance) / 100;
    if (!f.selection.trim() || !f.game.trim()) return setError("Enter the bet and its game.");
    if (!(chance > 0 && chance < 1)) return setError("Chance must be between 0 and 100.");
    const key = `you|${f.game.trim().toLowerCase()}|${f.selection.trim().toLowerCase()}`;
    if (slip.some((l) => l.key === key)) return setError("That leg is already in the parlay.");
    onLeg({ key, game: f.game.trim(), selection: f.selection.trim(), chance, source: "you" });
    setF({ selection: "", game: "", chance: "" }); setError("");
  };
  const field = (k: keyof typeof f, label: string, extra: object = {}) => (
    <label>{label}<input value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} {...extra} /></label>);
  return (<>
    {slip.length === 0 ? <p className="gs-why">Open a game and tap Add, or type in any leg below.</p> : (
      <ul className="gs-slip">{slip.map((l) => (
        <li key={l.key}><span><b>{l.selection}</b> <small className="muted">{l.game} · {odds(l.chance)}, {l.source === "you" ? "entered by you" : `from ${l.source}`}</small></span>
          <button aria-label={`Remove ${l.selection} from parlay`} onClick={() => onLeg(l)}>Remove</button></li>))}</ul>)}
    <form className="gs-form" onSubmit={add}>
      {field("selection", "Bet", { placeholder: "Gibbs 1+ TD" })}
      {field("game", "Game", { placeholder: "Lions at Vikings", list: "gs-games" })}
      {field("chance", "Chance %", { inputMode: "decimal", placeholder: "61" })}
      <button type="submit">Add leg</button>
      <datalist id="gs-games">{games.map((g) => <option key={g} value={g} />)}</datalist>
    </form>
    {error && <p className="gs-why bad" role="alert">{error}</p>}
    <div className="gs-form gs-quote"><label>Kalshi's quote, in cents
      <input inputMode="decimal" placeholder="1.4" value={quote} onChange={(e) => setQuote(e.target.value)} /></label></div>
    {badQuote && <p className="gs-why bad" role="alert">Enter the price in cents, between 0 and 100.</p>}
    <div aria-live="polite">
      {slip.length === 1 && <p className="gs-why">Add one more leg to check a parlay.</p>}
      {c.shared.length > 0 && <p className="gs-why warn">Can't check this one: more than one leg is from {c.shared[0]}. Legs in the same game affect each other, so their chances can't be multiplied.</p>}
      {c.ready && <p className="gs-pick">Hits about <b>{odds(c.fair)}</b> of the time. {c.max ? <>Break-even price: <b>{tenth(c.max)}</b>.</> : "Too unlikely to be worth any price."}</p>}
      {c.verdict && c.ret != null && <p className="gs-pick"><b className={c.verdict === "OVERPAYING" ? "bad" : "good"}>{c.verdict}</b>{" "}
        {c.verdict === "OVERPAYING" ? `On average you lose about ${Math.max(1, Math.round(-c.ret * 100))}¢ of every $1, fees included.`
          : "At or below break-even, if these chances are right."}</p>}
      {c.ready && <p className="gs-why muted">This checks the price. It isn't a pick. Small errors in each chance multiply, so trust it less with more legs.</p>}
    </div>
  </>);
}

function Value({ p }: { p: ValueParlay }) {
  return (<>
    <p className="gs-pick"><span className={`gs-verdict gs-${p.proven ? "bet" : "paper"}`}>{p.proven ? "BET" : "PAPER PICK"}</span></p>
    <ul className="gs-slip">{p.legs.map((l) => <li key={l.matchup + l.selection}><span><b>{l.selection}</b> <small className="muted">{l.matchup}</small></span></li>)}</ul>
    <p className="gs-pick">Hits about <b>{odds(p.fair)}</b> of the time. Pay no more than <b>{tenth(p.max_quote)}</b> for the parlay.</p>
    {!p.proven && <p className="gs-why warn">Paper only: these picks aren't proven yet.</p>}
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
  // Prices move: always use the current sheet for a chosen leg, and drop it once its game starts.
  const live = slip.flatMap((l) => {
    if (l.source === "you") return [l];
    for (const s of sheets) if (!s.started) for (const r of s.rows) if (legKey(s, r) === l.key) return toLeg(s, r) ?? [];
    for (const s of sheets) if (!s.started) for (const p of s.props ?? []) if (propLeg(s, p).key === l.key) return [propLeg(s, p)];
    return [];
  });
  const onLeg = (l: Leg) => setSlip(toggle(live, l));
  return (
    <div className="gs-page">
      <Panel title="Picks" source="Kalshi · sportsbook via ESPN · our models" status={status(state)} asOf={state.asOf} error={state.error}>
        <p className="gs-lead"><b>{bets > 0 ? `${bets} bet${bets > 1 ? "s" : ""} today` : "No bets today"}</b>
          <span className="muted"> {papers > 0 ? `${papers} paper pick${papers > 1 ? "s" : ""} being tracked. ` : ""}A side has to beat both our model and the sportsbooks after fees.</span></p>
        <div className="board-controls" role="group" aria-label="Sport">{SPORTS.map(([k, label]) => (
          <button key={k} className={sport === k ? "on" : ""} aria-pressed={sport === k} onClick={() => setSport(k)}>{label}</button>))}</div>
        {state.data?.errors && state.data.errors.length > 0 && <p className="warn small">Some sources failed: {state.data.errors.join("; ")}</p>}
        {shown.length === 0 ? <p className="gs-why">No upcoming games here in the next few days.</p>
          : shown.map((s) => <Game key={s.id} s={s} slip={live} onLeg={onLeg} />)}
      </Panel>
      <div className="gs-side">
        <Panel title="Value parlay" source="Built from today's picks" status={status(state)} asOf={null} error={state.error}>
          {state.data?.parlay ? <Value p={state.data.parlay} /> : <p className="gs-why">None right now. It takes two picks from different games.</p>}
          <p className="gs-why muted">Phone alerts are {state.data?.alerts_on ? "on, for new picks and parlays" : "off"}.</p></Panel>
        <Panel title="Parlay checker" source="Kalshi fee included" status={status(state)} asOf={null} error={state.error}>
          <Parlay slip={live} games={sheets.filter((s) => !s.started).map((s) => s.matchup)} onLeg={onLeg} /></Panel>
        <Panel title="Paper record" source="Graded by Kalshi results" status={status(state)} asOf={null} error={state.error}>
          {state.data?.record && <Track rec={state.data.record.sports} />}
          <p className="gs-why muted">A sport turns PROVEN after 150 graded picks with a profit too steady to be luck. Until then its picks are paper.</p></Panel>
      </div>
    </div>
  );
}
