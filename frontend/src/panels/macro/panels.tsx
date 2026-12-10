import type { ReactNode } from "react";
import { Panel } from "../../components/Panel";
import type { ApiState, PanelStatus } from "../../lib/api";
import { oddsPct, pct0, rate, signed, type BlsItem, type Indicator, type Kind, type MacroBlob, type Nowcasts } from "./types";

export const KindChip = ({ kind }: { kind: Kind }) => <span className={`kind kind-${kind}`}>{kind.toUpperCase()}</span>;

type SectionKey = keyof NonNullable<MacroBlob["sections"]>;

/** One Macro panel: its own LOADING / ERROR, independent of the other sections. */
function Section({ state, section, title, source, unavailable, children }: {
  state: ApiState<MacroBlob>; section: SectionKey; title: string; source: string;
  /** Slow feeds: say "<feed> unavailable" (plus the reason) when absent, rather than a bare error. */
  unavailable?: string; children: (b: MacroBlob) => ReactNode;
}) {
  const { data, status, asOf, error } = state;
  let st: PanelStatus = status, err = error;
  const present = data?.sections?.[section];
  if (data && !data.ready) st = "LOADING";
  else if (data?.ready && !present) {
    st = "ERROR";
    const why = data.errors?.[section];
    err = unavailable ? (why ? `${unavailable}: ${why}` : unavailable) : (why ?? "No data for this section.");
  } else if (present && typeof present === "object" && "stale" in present && present.stale && st === "LIVE") st = "STALE";
  return (
    <Panel title={title} source={source} status={st} asOf={asOf} error={err}>
      {data?.ready && data.sections?.[section] && children(data)}
      {data?.ready && data.sections?.[section] && data.errors?.[section] && <p className="footnote bad">{data.errors[section]}</p>}
    </Panel>
  );
}

const IndicatorTable = ({ items, yoy }: { items: Indicator[]; yoy?: boolean }) => (
  <table className="table"><thead><tr><th>Series</th><th className="r">{yoy ? "YoY" : "Level"}</th>
    <th className="r">{yoy ? "MoM" : "Chg"}</th><th className="r">As of</th><th /></tr></thead>
    <tbody>{items.map((i) => (
      <tr key={i.id}><td>{i.label}</td>
        <td className="num r">{yoy && i.yoy != null ? rate(i.yoy) : rate(i.value, i.value < 10 ? 2 : 1)}</td>
        <td className="num r">{yoy ? (i.mom != null ? `${i.mom >= 0 ? "+" : ""}${i.mom.toFixed(2)}%` : "—")
          : (i.change != null ? `${i.change >= 0 ? "+" : ""}${i.change.toFixed(2)}` : "—")}</td>
        <td className="num r muted">{i.as_of}</td><td><KindChip kind={i.kind} /></td></tr>
    ))}</tbody></table>
);

const blsLatest = (i: BlsItem) =>
  i.units === "thousands" ? `${i.value.toLocaleString()}k` : i.units === "%" ? rate(i.value, 1) : i.value.toFixed(3);
const blsChange = (i: BlsItem) =>
  i.units === "index" ? (i.mom != null ? `${signed(i.mom, 2, "%")} m/m` : "—")
    : i.change == null ? "—" : i.units === "thousands" ? `${signed(i.change, 0, "k")} m/m` : `${signed(i.change, 1)} pts`;

const BlsTable = ({ items }: { items: BlsItem[] }) => (
  <table className="table"><thead><tr><th>Series</th><th className="r">Latest</th><th className="r">Change</th>
    <th className="r">YoY</th><th className="r">Release</th><th /></tr></thead>
    <tbody>{items.map((i) => (
      <tr key={i.id}><td>{i.label}</td><td className="num r">{blsLatest(i)}</td><td className="num r">{blsChange(i)}</td>
        <td className="num r">{i.yoy != null ? rate(i.yoy) : "—"}</td><td className="num r muted">{i.period}</td>
        <td><KindChip kind={i.kind} /></td></tr>))}</tbody></table>
);

const fetched = (ts?: number) => (ts ? new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—");
const nc = (v: number | null | undefined) => (v == null ? "—" : rate(v));
const NOWCAST_ROWS = [["CPI", "cpi"], ["Core CPI", "core_cpi"], ["PCE", "pce"], ["Core PCE", "core_pce"]] as const;

function NowcastBody({ n }: { n: Nowcasts }) {
  const g = n.gdpnow, inf = n.inflation;
  return (<>
    {g ? <p className="big-figure"><b className="num">{rate(g.value)}</b> <span>{g.label}</span> <KindChip kind={g.kind} />
      <span className="muted small"> · {g.source}</span></p>
      : <p className="muted">GDPNow unavailable</p>}
    {inf ? (<>
      <table className="table"><thead><tr><th>Inflation nowcast</th>
        <th className="r">{inf.period_month ? `${inf.period_month} · m/m %` : "Monthly unavailable"}</th>
        <th className="r">{inf.period_quarter ? `${inf.period_quarter} · q/q ann. %` : "Quarterly unavailable"}</th></tr></thead>
        <tbody>{NOWCAST_ROWS.map(([label, k]) => (
          <tr key={k}><td>{label}</td><td className="num r">{nc(inf[`${k}_mom`])}</td><td className="num r">{nc(inf[`${k}_qoq_ann`])}</td></tr>))}</tbody></table>
      <p className="footnote">{inf.source} · updated {inf.as_of ?? "—"} · fetched {fetched(inf.fetched_at)}{inf.stale ? " · STALE (last refetch failed)" : ""}</p>
    </>) : <p className="muted">Cleveland Fed inflation nowcast unavailable</p>}
  </>);
}

export function MacroPanels({ state }: { state: ApiState<MacroBlob> }) {
  return (
    <>
      <Section state={state} section="rates" title="Treasury yields" source="FRED (St. Louis Fed)">
        {(b) => <IndicatorTable items={b.sections!.rates!.items} />}
      </Section>
      <Section state={state} section="fed" title="Fed decision odds" source="Kalshi · market prices, not our forecast">
        {(b) => { const f = b.sections!.fed!; return (<>
          <p className="muted">{f.title} · today's upper bound {rate(f.current_upper)} <KindChip kind={f.kind} /></p>
          <table className="table"><tbody>{f.outcomes.map((o) => (
            <tr key={o.label}><td>{o.label}</td><td className="num r">{pct0(o.prob)}</td>
              <td><span className="bar" style={{ width: `${Math.round(o.prob * 100)}%` }} /></td></tr>))}</tbody></table>
          <a className="footnote" href={f.url} target="_blank" rel="noopener">Open on Kalshi →</a></>); }}
      </Section>
      <Section state={state} section="inflation" title="Inflation" source="FRED · BLS / BEA releases">
        {(b) => <IndicatorTable items={b.sections!.inflation!.items} yoy />}
      </Section>
      <Section state={state} section="jobs_growth" title="Jobs & growth" source="FRED · BLS / BEA releases">
        {(b) => <IndicatorTable items={b.sections!.jobs_growth!.items} />}
      </Section>
      <Section state={state} section="bls" title="BLS releases" source="BLS (official release)" unavailable="BLS unavailable">
        {(b) => { const s = b.sections!.bls!; return (<>
          <BlsTable items={s.items} />
          <p className="footnote">Official BLS prints (seasonally adjusted) · fetched {fetched(s.fetched_at)}
            {s.stale ? " · STALE (last refetch failed)" : ""}</p></>); }}
      </Section>
      <Section state={state} section="nowcasts" title="Nowcasts" source="Atlanta Fed GDPNow via FRED · Cleveland Fed" unavailable="Nowcasts unavailable">
        {(b) => <NowcastBody n={b.sections!.nowcasts!} />}
      </Section>
      <Section state={state} section="recession" title="Recession odds" source="Kalshi · market price">
        {(b) => { const r = b.sections!.recession!; return (
          <p className="big-figure"><b className="num">{oddsPct(r.prob)}</b> <span className="muted">{r.label}</span> <KindChip kind={r.kind} /></p>); }}
      </Section>
      <Section state={state} section="markets" title="Markets" source="Yahoo (unofficial, delayed) · Coinbase">
        {(b) => { const m = b.sections!.markets!; return (<>
          <table className="table"><tbody>{m.quotes.map((q) => (
            <tr key={q.symbol}><td>{q.label}</td><td className="num r">{q.price.toLocaleString(undefined, { maximumFractionDigits: 2 })}</td>
              <td className={`num r ${q.change_pct != null && q.change_pct < 0 ? "bad" : "good"}`}>
                {q.change_pct != null ? `${q.change_pct >= 0 ? "+" : ""}${q.change_pct.toFixed(2)}%` : ""}</td>
              <td className="muted small">{q.market_open ? "open" : "closed"}</td><td><KindChip kind={q.kind} /></td></tr>))}</tbody></table>
          {m.fallback.length > 0 && <p className="footnote">FRED daily close: {m.fallback.map((f) => `${f.label} ${f.value}`).join(" · ")}</p>}</>); }}
      </Section>
      <Section state={state} section="sentiment" title="Fear gauge" source="alternative.me · VIX in Markets">
        {(b) => { const s = b.sections!.sentiment!; return (
          <p className="big-figure"><b className="num">{s.value}</b> <span>{s.label}</span> <span className="muted">· {s.name}</span></p>); }}
      </Section>
    </>
  );
}
