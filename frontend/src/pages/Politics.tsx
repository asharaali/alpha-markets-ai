import { useState, type ReactNode } from "react";
import { Panel } from "../components/Panel";
import { useApi, type ApiState, type PanelStatus } from "../lib/api";
import { Fundraising, type FecSection } from "../panels/politics/Fundraising";

type Party = "D" | "R" | "I";
export interface Avg { date: string; a: number; b: number; net: number; pollsters: number }
export interface PollSummary { current: Avg | null; final: Avg | null; dormant: boolean; change_30d: number | null;
  series: Avg[]; last_poll: string | null; n_polls: number; window_days: number; gaps: { from: string; to: string }[];
  source: string; subject?: string | null; cycle?: string | null }
export interface Poll { id: string; type: "approval" | "generic-ballot"; pollster: string; start: string | null; end: string;
  n: number | null; pop: string | null; a: number; b: number; url: string | null }
export interface Row { label: string; prob: number; ticker?: string }
export interface Outcomes { event?: string; title?: string; rows?: Row[]; settled?: boolean; url?: string }
export interface Ladder { at_least: number; settled: boolean; event: string; title: string }
export interface Bracket { event: string; title: string; rows: (Row & { order: number })[]; mode: Row; url: string }
export interface Candidate { name: string; party: Party; ticker: string; won: boolean; pre: number | null; now: number | null }
export interface MapRace { event: string; settled: boolean; winner_party: Party | null; winner: string | null;
  leader_party: Party | null; candidates: Candidate[]; url: string }
export interface HouseRace { series: string; event: string; state: string; district: string; settled: boolean;
  winner_party: Party | null; candidates: Candidate[]; url: string }
export interface Stats { n: number; favorite_won: number | null; brier: number | null; logloss: number | null }
export interface TrackRecord { all: Stats; competitive: Stats; unscored: number; cutoff: number;
  buckets: { lo: number; hi: number; n: number; priced: number; won: number }[];
  upsets: { series: string; kind: string; state: string; district: string | null; winner: string; party: Party; pre: number }[] }
export interface PoliticsBlob { ready: boolean; built_at?: number; errors?: Record<string, string>;
  sections?: { approval?: PollSummary; generic?: PollSummary; watch?: Poll[]; fec?: FecSection;
    markets?: { control_house?: Outcomes; control_senate?: Outcomes; next_house?: Outcomes; next_senate?: Outcomes;
      president_party?: Outcomes; nominee_d?: Outcomes; nominee_r?: Outcomes; president?: Outcomes;
      approval_market?: Bracket | null; senate_seats_d?: Ladder | null; house_won_d?: Ladder | null; house_won_r?: Ladder | null };
    races?: { cycle: number; total: number; settled: number; series_known: number; pending: number | null;
      map: { senate: Record<string, MapRace[]>; governor: Record<string, MapRace[]> }; house: HouseRace[]; record: TrackRecord } } }

const pct = (p: number | null | undefined, d = 0) => (p == null ? "—" : `${(p * 100).toFixed(d)}%`);
const signed = (x: number, d = 1) => `${x > 0 ? "+" : x < 0 ? "−" : ""}${Math.abs(x).toFixed(d)}`;
const lead = (net: number, a: string, b: string) => (net >= 0 ? `${a}+${net.toFixed(1)}` : `${b}+${(-net).toFixed(1)}`);
const day = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString([], { month: "short", day: "numeric" });
const PARTY: Record<Party, string> = { D: "Dem", R: "Rep", I: "Ind" };
const MARKET = "Kalshi market price · not our forecast";

function chipOf(state: ApiState<PoliticsBlob>, err?: string): PanelStatus {
  if (state.data && !state.data.ready) return "LOADING";
  return err && state.status === "LIVE" ? "STALE" : state.status;
}

// ── tile map ─────────────────────────────────────────────────────────────────────────────────
const TILES: Record<string, [number, number]> = {
  AK: [0, 0], ME: [11, 0], WI: [6, 1], VT: [10, 1], NH: [11, 1],
  WA: [1, 2], ID: [2, 2], MT: [3, 2], ND: [4, 2], MN: [5, 2], IL: [6, 2], MI: [7, 2], NY: [9, 2], MA: [10, 2],
  OR: [1, 3], NV: [2, 3], WY: [3, 3], SD: [4, 3], IA: [5, 3], IN: [6, 3], OH: [7, 3], PA: [8, 3], NJ: [9, 3], CT: [10, 3], RI: [11, 3],
  CA: [1, 4], UT: [2, 4], CO: [3, 4], NE: [4, 4], MO: [5, 4], KY: [6, 4], WV: [7, 4], VA: [8, 4], MD: [9, 4], DE: [10, 4],
  AZ: [2, 5], NM: [3, 5], KS: [4, 5], AR: [5, 5], TN: [6, 5], NC: [7, 5], SC: [8, 5],
  OK: [4, 6], LA: [5, 6], MS: [6, 6], AL: [7, 6], GA: [8, 6], HI: [0, 7], TX: [4, 7], FL: [9, 7],
};

function tileClass(races: MapRace[] | undefined) {
  if (!races?.length) return "pol-tile none";
  const r = races[0];
  const p = r.settled ? r.winner_party : r.leader_party;
  const flipped = races.some((x) => x.settled && (x.candidates.find((c) => c.won)?.pre ?? 1) < 0.5);
  return `pol-tile p-${p ?? "x"}${r.settled ? "" : " open"}${flipped ? " upset" : ""}`;
}

function CandidateTable({ cands }: { cands: Candidate[] }) {
  return (
    <table className="table"><thead><tr><th>Candidate</th><th className="r" title="Kalshi price at 5am ET on election day, normalised across candidates">Pre-election</th><th className="r">Result</th></tr></thead>
      <tbody>{cands.map((c) => (
        <tr key={c.ticker}><td><span className={`pol-dot p-${c.party}`} />{c.name} <span className="muted small">{PARTY[c.party]}</span></td>
          <td className="num r">{pct(c.pre)}</td><td className="r">{c.won ? <b className="verdict-good">WON</b> : <span className="muted">—</span>}</td></tr>))}
      </tbody></table>
  );
}

function RaceMap({ state, onPick }: { state: ApiState<PoliticsBlob>; onPick?: (kind: "senate" | "governor", st: string | null) => void }) {
  const [kind, setKind] = useState<"senate" | "governor">("senate");
  const [sel, setSel] = useState<string | null>(null);
  const races = state.data?.sections?.races;
  const map = races?.map[kind] ?? {};
  const picked = sel ? map[sel] : undefined;
  const count = (p: Party) => Object.values(map).flat().filter((r) => r.settled && r.winner_party === p).length;
  return (
    <Panel title="2026 race map" source="results and pre-election odds: Kalshi" status={chipOf(state, state.data?.errors?.races)}
      asOf={state.asOf} error={state.error} className="pol-map-panel"
      actions={<div className="sp-tabs pol-kinds">{(["senate", "governor"] as const).map((k) => (
        <button key={k} type="button" className={`sp-tab ${kind === k ? "on" : ""}`} aria-pressed={kind === k}
          onClick={() => { setKind(k); setSel(null); onPick?.(k, null); }}>{k === "senate" ? "Senate" : "Governor"}</button>))}</div>}>
      <p className="small muted">{Object.keys(map).length} states with a {kind} race · won: <span className="p-D-text">D {count("D")}</span> ·{" "}
        <span className="p-R-text">R {count("R")}</span>{count("I") ? <> · I {count("I")}</> : null}
        {races?.pending ? <> · loading {races.pending} more races</> : null}</p>
      <div className="pol-map-body">
      <div className="pol-tiles" role="group" aria-label={`${kind} map`}>
        {Object.entries(TILES).map(([st, [x, y]]) => (
          <button key={st} type="button" className={`${tileClass(map[st])}${sel === st ? " sel" : ""}`}
            style={{ gridColumn: x + 1, gridRow: y + 1 }} disabled={!map[st]} aria-pressed={sel === st}
            title={map[st] ? map[st].map((r) => r.winner ?? "undecided").join(" / ") : `${st}: no ${kind} race`}
            onClick={() => { const next = sel === st ? null : st; setSel(next); onPick?.(kind, next); }}>{st}</button>))}
      </div>
      <div className="pol-side">
      {!picked && <p className="muted small">Click a state for its candidates, their pre-election odds and the result.</p>}
      {picked && picked.map((r) => (
        <div key={r.event} className="pol-detail"><h3>{sel} {kind === "senate" ? "Senate" : "Governor"}{picked.length > 1 ? ` · ${r.event}` : ""}
          <a className="mini-link" href={r.url} target="_blank" rel="noreferrer"> market ↗</a></h3>
          <CandidateTable cands={r.candidates} /></div>))}
      </div></div>
      <p className="footnote">Filled = winner's party. Dashed outline = the winner was priced under 50% before polls opened.</p>
    </Panel>
  );
}

// ── chambers & 2028 ──────────────────────────────────────────────────────────────────────────
const winnerOf = (o?: Outcomes) => (o?.settled ? o.rows?.find((r) => r.prob === 1)?.label : undefined);
const dProb = (o?: Outcomes) => o?.rows?.find((r) => /^democrat/i.test(r.label))?.prob;

function Chambers({ state }: { state: ApiState<PoliticsBlob> }) {
  const m = state.data?.sections?.markets ?? {};
  const line = (name: string, o?: Outcomes, seats?: ReactNode, next?: Outcomes) => (
    <tr><td>{name}</td><td><b className={/^democrat/i.test(winnerOf(o) ?? "") ? "p-D-text" : "p-R-text"}>{winnerOf(o) ?? "—"}</b></td>
      <td className="num">{seats ?? "—"}</td><td className="num r">{dProb(next) != null ? `D ${pct(dProb(next))}` : "—"}</td></tr>
  );
  return (
    <Panel title="Control of Congress" source="Kalshi settled + open markets" status={chipOf(state)} asOf={state.asOf} error={state.error}>
      <table className="table"><thead><tr><th /><th>Won 2026</th><th>Seats</th><th className="r" title="Kalshi price for the 2028 election">2028 odds</th></tr></thead>
        <tbody>
          {line("House", m.control_house, m.house_won_d && m.house_won_r ? <>D ≥{m.house_won_d.at_least} · R ≥{m.house_won_r.at_least}</> : undefined, m.next_house)}
          {line("Senate", m.control_senate, m.senate_seats_d ? <>D ≥{m.senate_seats_d.at_least} of 100</> : undefined, m.next_senate)}
        </tbody></table>
      <p className="footnote">Seats are read off Kalshi's "at least N" ladders (media calls for the House; the Senate count settles when
        the new Senate convenes{m.senate_seats_d && !m.senate_seats_d.settled ? ", so it is still a market price" : ""}).</p>
    </Panel>
  );
}

function OutcomeList({ o, top = 6 }: { o?: Outcomes; top?: number }) {
  if (!o?.rows?.length) return <p className="muted small">No open market.</p>;
  return (
    <table className="table"><tbody>{o.rows.slice(0, top).map((r) => (
      <tr key={r.label}><td>{r.label}</td><td className="r" style={{ width: "45%" }}><span className="bar" style={{ width: `${Math.max(r.prob * 100, 1)}%` }} /></td>
        <td className="num r">{pct(r.prob)}</td></tr>))}</tbody></table>
  );
}

function Markets2028({ state }: { state: ApiState<PoliticsBlob> }) {
  const m = state.data?.sections?.markets ?? {};
  const p = dProb(m.president_party);
  return (
    <Panel title="2028 markets" source={MARKET} status={chipOf(state)} asOf={state.asOf} error={state.error}>
      {p != null && <p className="big-figure"><b className="num p-D-text">D {pct(p)}</b><span className="muted">to win the White House</span></p>}
      <h3 className="pol-h3">Democratic nominee</h3><OutcomeList o={m.nominee_d} />
      <h3 className="pol-h3">Republican nominee</h3><OutcomeList o={m.nominee_r} />
      <p className="footnote">Midpoint of Kalshi's bid and ask. Long-dated markets tie up money for years, so prices this far out
        are not clean probabilities.</p>
    </Panel>
  );
}

// ── polls ────────────────────────────────────────────────────────────────────────────────────
function Trend({ series, gaps }: { series: Avg[]; gaps: { from: string; to: string }[] }) {
  if (series.length < 2) return null;
  const w = 300, h = 44;
  const t = (d: string) => new Date(d).getTime();
  const t0 = t(series[0].date), t1 = t(series[series.length - 1].date);
  const nets = series.map((s) => s.net);
  const lo = Math.min(...nets, 0), hi = Math.max(...nets, 0);
  const x = (d: string) => ((t(d) - t0) / Math.max(t1 - t0, 1)) * w;
  const y = (v: number) => h - ((v - lo) / Math.max(hi - lo, 1)) * h;
  const breaks = new Set((gaps ?? []).map((g) => g.to));
  const segs: Avg[][] = [];
  for (const s of series) {
    if (!segs.length || breaks.has(s.date)) segs.push([]);
    segs[segs.length - 1].push(s);
  }
  return (
    <svg className="spark" viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" role="img" aria-label="net approval trend">
      <line x1={0} x2={w} y1={y(0)} y2={y(0)} stroke="var(--line-strong)" strokeDasharray="2 3" />
      {segs.map((seg, i) => (
        <polyline key={i} fill="none" stroke="var(--accent)" strokeWidth={1.5} vectorEffect="non-scaling-stroke"
          points={seg.map((s) => `${x(s.date).toFixed(1)},${y(s.net).toFixed(1)}`).join(" ")} />))}
    </svg>
  );
}

function GapNote({ s }: { s: PollSummary }) {
  if (!s.gaps?.length) return null;
  return <p className="footnote">Line breaks where {s.source} lists no polls: {s.gaps.map((g) => `${day(g.from)}–${day(g.to)}`).join(", ")}.</p>;
}

function Approval({ state }: { state: ApiState<PoliticsBlob> }) {
  const s = state.data?.sections?.approval;
  const mk = state.data?.sections?.markets?.approval_market;
  const cur = s?.current ?? s?.final;
  return (
    <Panel title="Presidential approval" source={`our average of ${s?.source ?? "VoteHub"} polls`} status={chipOf(state, state.data?.errors?.approval)}
      asOf={state.asOf} error={state.error}>
      {!s || !cur ? <p className="muted">{state.data?.errors?.approval ?? "No approval polls yet."}</p> : <>
        <p className="big-figure"><b className="num">{cur.a.toFixed(1)}%</b><span className="muted">approve · {cur.b.toFixed(1)}% disapprove</span></p>
        <p className="small">Net <b className={`num ${cur.net < 0 ? "verdict-bad" : "verdict-good"}`}>{signed(cur.net)}</b>
          {s.change_30d != null && <span className="muted"> · {signed(s.change_30d)} in 30 days</span>}
          <span className="muted"> · {cur.pollsters} pollsters, last {s.window_days} days{s.dormant ? ` · as of ${day(cur.date)}` : ""}</span></p>
        <Trend series={s.series} gaps={s.gaps} />
        {mk && <p className="small">Kalshi, VoteHub's own average on {mk.title.match(/on (.+?)\?/)?.[1] ?? "the next date"}:{" "}
          <b className="num">{mk.mode.label}</b> <span className="muted">({pct(mk.mode.prob)} likely)</span>
          <a className="mini-link" href={mk.url} target="_blank" rel="noreferrer"> ↗</a></p>}
        <p className="footnote">Latest poll per pollster in a {s.window_days}-day window, weighted by √sample and a 7-day half-life;
          partisan-sponsored polls dropped. It is our number, not VoteHub's, so it will not match what the Kalshi market settles on.</p>
        <GapNote s={s} />
      </>}
    </Panel>
  );
}

function Generic({ state }: { state: ApiState<PoliticsBlob> }) {
  const s = state.data?.sections?.generic;
  const cur = s?.current ?? s?.final;
  return (
    <Panel title="Generic ballot" source={`our average of ${s?.source ?? "VoteHub"} polls`} status={chipOf(state, state.data?.errors?.generic)}
      asOf={state.asOf} error={state.error}>
      {!s || !cur ? <p className="muted">{state.data?.errors?.generic ?? "No generic-ballot polls yet."}</p> : <>
        <p className="big-figure"><b className={`num ${cur.net >= 0 ? "p-D-text" : "p-R-text"}`}>{lead(cur.net, "D", "R")}</b>
          <span className="muted">{cur.a.toFixed(1)} D · {cur.b.toFixed(1)} R</span></p>
        <p className="small muted">{s.dormant
          ? `Final ${s.cycle ?? ""} average, as of the last poll on ${day(cur.date)}. No polls since, so this is not today's number.`
          : `${cur.pollsters} pollsters, last ${s.window_days} days`}</p>
        <Trend series={s.series} gaps={s.gaps} />
        <GapNote s={s} />
      </>}
    </Panel>
  );
}

function Watcher({ state }: { state: ApiState<PoliticsBlob> }) {
  const [all, setAll] = useState(false);
  const rows = state.data?.sections?.watch ?? [];
  const shown = all ? rows : rows.slice(0, 10);
  return (
    <Panel title="Poll watcher" source="VoteHub poll list · partisan polls excluded" status={chipOf(state)} asOf={state.asOf} error={state.error}>
      {rows.length === 0 ? <p className="muted">No recent polls.</p> : <>
        <table className="table"><thead><tr><th>Ended</th><th>Pollster</th><th>Poll</th><th className="r">Result</th><th className="r">n</th></tr></thead>
          <tbody>{shown.map((p) => {
            const net = p.a - p.b;
            const result = p.type === "approval" ? `${p.a}/${p.b}` : lead(net, "D", "R");
            return (
              <tr key={p.id}><td className="num muted small">{day(p.end)}</td>
                <td>{p.url ? <a href={p.url} target="_blank" rel="noreferrer">{p.pollster}</a> : p.pollster}</td>
                <td className="small muted">{p.type === "approval" ? "Approval" : "Generic"} · {(p.pop ?? "").toUpperCase()}</td>
                <td className="num r">{result}{p.type === "approval" && <span className={`small ${net < 0 ? "verdict-bad" : "verdict-good"}`}> {signed(net, 0)}</span>}</td>
                <td className="num r muted">{p.n ?? "—"}</td></tr>);
          })}</tbody></table>
        {rows.length > 10 && <button type="button" className="link-btn" onClick={() => setAll(!all)}>{all ? "Fewer" : `Show all ${rows.length}`}</button>}
      </>}
    </Panel>
  );
}

// ── track record ─────────────────────────────────────────────────────────────────────────────
function Record({ state }: { state: ApiState<PoliticsBlob> }) {
  const r = state.data?.sections?.races?.record;
  const row = (name: string, s: Stats) => (
    <tr><td>{name}</td><td className="num r">{s.n}</td><td className="num r">{pct(s.favorite_won)}</td>
      <td className="num r">{s.brier?.toFixed(3) ?? "—"}</td><td className="num r">{s.logloss?.toFixed(3) ?? "—"}</td></tr>
  );
  return (
    <Panel title="Market track record · 2026" source="Kalshi prices at 5am ET on election day vs results" status={chipOf(state, state.data?.errors?.races)}
      asOf={state.asOf} error={state.error}>
      {!r || r.all.n === 0 ? <p className="muted">No settled races scored yet.</p> : <>
        <table className="table"><thead><tr><th>Races</th><th className="r">n</th><th className="r">Favourite won</th>
          <th className="r" title="Lower is better">Brier</th><th className="r" title="Lower is better">Log loss</th></tr></thead>
          <tbody>{row("All", r.all)}{row("Competitive (fav < 85%)", r.competitive)}</tbody></table>
        <h3 className="pol-h3">Calibration</h3>
        <table className="table"><thead><tr><th>Favourite priced</th><th className="r">Races</th><th className="r">Avg price</th><th className="r">Won</th></tr></thead>
          <tbody>{r.buckets.map((b) => (
            <tr key={b.lo}><td className="num">{Math.round(b.lo * 100)}–{Math.round(Math.min(b.hi, 1) * 100)}%</td><td className="num r">{b.n}</td>
              <td className="num r">{pct(b.priced)}</td><td className={`num r ${b.n >= 10 && Math.abs(b.won - b.priced) > 0.1 ? "warn" : ""}`}>{pct(b.won)}</td></tr>))}
          </tbody></table>
        {r.upsets.length > 0 && <><h3 className="pol-h3">Upsets (winner priced under 50%)</h3>
          <table className="table"><tbody>{r.upsets.map((u) => (
            <tr key={u.series}><td className="num small">{u.state}{u.district ? `-${u.district}` : ""} <span className="muted">{u.kind}</span></td>
              <td><span className={`pol-dot p-${u.party}`} />{u.winner}</td><td className="num r">{pct(u.pre)}</td></tr>))}</tbody></table></>}
        <p className="footnote">Safe seats priced at 95–99% make any market look good; the competitive row is the honest one.
          Small samples: one cycle, {r.competitive.n} competitive races.</p>
      </>}
    </Panel>
  );
}

function House({ state }: { state: ApiState<PoliticsBlob> }) {
  const [all, setAll] = useState(false);
  const races = [...(state.data?.sections?.races?.house ?? [])]
    .sort((a, b) => Math.abs((a.candidates[0]?.pre ?? 1) - 0.5) - Math.abs((b.candidates[0]?.pre ?? 1) - 0.5));
  const shown = all ? races : races.slice(0, 12);
  return (
    <Panel title="Competitive House races" source="Kalshi district markets" status={chipOf(state)} asOf={state.asOf} error={state.error}>
      {races.length === 0 ? <p className="muted">No district markets loaded yet.</p> : <>
        <table className="table"><thead><tr><th>District</th><th>Winner</th><th className="r" title="Winner's Kalshi price at 5am ET on election day">Winner pre</th></tr></thead>
          <tbody>{shown.map((r) => {
            const w = r.candidates.find((c) => c.won);
            return (
              <tr key={r.event}><td className="num"><a href={r.url} target="_blank" rel="noreferrer">{r.state}-{r.district}</a></td>
                <td>{w ? <><span className={`pol-dot p-${w.party}`} />{w.name}</> : <span className="muted">not called</span>}</td>
                <td className={`num r ${w?.pre != null && w.pre < 0.5 ? "warn" : ""}`}>{pct(w?.pre)}</td></tr>);
          })}</tbody></table>
        {races.length > 12 && <button type="button" className="link-btn" onClick={() => setAll(!all)}>{all ? "Closest only" : `Show all ${races.length}`}</button>}
      </>}
    </Panel>
  );
}

export function Politics() {
  const state = useApi<PoliticsBlob>("/politics", { maxAgeSec: 3600, asOf: (d) => d.built_at ?? null, refreshSec: 600 });
  // A Senate state picked on the map also selects that race in the FEC panel (FEC has no governors).
  const [senatePick, setSenatePick] = useState<string | null>(null);
  if (state.data && !state.data.ready) {
    return <div className="grid"><Panel title="Politics" source="politics refresh job" status="STALE" asOf={null}>
      <p>No politics data yet. The refresh job builds it within a few minutes of a deploy.</p></Panel></div>;
  }
  return (
    <div className="grid politics-grid">
      <RaceMap state={state} onPick={(kind, st) => setSenatePick(kind === "senate" ? st : null)} />
      <Chambers state={state} />
      <Fundraising fec={state.data?.sections?.fec} status={state.status} pick={senatePick ? `S-${senatePick}` : null} />
      <Approval state={state} />
      <Generic state={state} />
      <Record state={state} />
      <Markets2028 state={state} />
      <House state={state} />
      <Watcher state={state} />
    </div>
  );
}
