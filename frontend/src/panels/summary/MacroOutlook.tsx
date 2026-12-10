import { Link } from "react-router";
import { Panel } from "../../components/Panel";
import { SumRows, type SumRow } from "../../components/SumRows";
import { isDemo } from "../../lib/api";
import { useFeeds } from "../../shell/feeds";
import { oddsPct, rate, signed } from "../macro/types";

const price = (v: number) => v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const chg = (v: number) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(2)}%`;
const meeting = (iso: string) => new Date(iso).toLocaleDateString([], { month: "short", day: "numeric" });

/**
 * Home summary of the /macro blob, read from the shared shell feed (no extra request).
 * Covers everything the old Home macro strip showed (10Y, Fed next, CPI YoY, recession, SPY) plus the rest of the quotes and sentiment.
 */
export function MacroOutlook() {
  const { macro: state } = useFeeds();
  const s = state.data?.sections;
  const notReady = state.data != null && !state.data.ready;
  const quotes: SumRow[] = (s?.markets?.quotes ?? []).map((q) => ({
    key: q.symbol, label: <>{q.symbol.replace(/^\^/, "")} <span className="muted small">{q.label}</span></>,
    value: <>{price(q.price)} <span className={q.change_pct == null ? "muted" : q.change_pct >= 0 ? "good" : "bad"}>
      {q.change_pct == null ? "—" : chg(q.change_pct)}</span></>,
  }));
  const fed: SumRow[] = (s?.fed?.outcomes ?? []).slice(0, 3).map((o) => ({ key: o.label, label: o.label, value: oddsPct(o.prob) }));
  const ten = s?.rates?.items.find((i) => i.id === "DGS10");
  const cpi = s?.inflation?.items.filter((i) => i.id === "CPIAUCSL" || i.id === "CPILFESL") ?? [];
  const econ: SumRow[] = [
    ...(s?.recession ? [{ label: "Recession odds", value: oddsPct(s.recession.prob) }] : []),
    ...cpi.map((i) => ({ key: i.id, label: `${i.label} YoY`, value: i.yoy != null ? rate(i.yoy) : "—" })),
    ...(ten ? [{ label: "10-Year", value: rate(ten.value) }] : []),
    ...(s?.sentiment ? [{ label: s.sentiment.name, value: <>{s.sentiment.value} <span className="muted">{s.sentiment.label}</span></> }] : []),
  ];
  const ready = state.data?.ready === true;
  // Official BLS prints, labelled as such and kept separate from the FRED rows above.
  const blsById = Object.fromEntries((s?.bls?.items ?? []).map((i) => [i.id, i]));
  const blsCpi = blsById["CUSR0000SA0"], blsCore = blsById["CUSR0000SA0L1E"];
  const blsU = blsById["LNS14000000"], blsNfp = blsById["CES0000000001"];
  const stale = s?.bls?.stale ? <span className="warn small"> stale</span> : null;
  const bls: SumRow[] = !s?.bls ? (ready ? [{ key: "bls-na", label: "BLS unavailable", value: "—" }] : []) : [
    ...(blsCpi ? [{ key: "bls-cpi", label: `BLS CPI YoY · ${blsCpi.period}`, value: <>{blsCpi.yoy != null ? rate(blsCpi.yoy) : "—"}{stale}</> }] : []),
    ...(blsCore ? [{ key: "bls-core", label: `BLS core CPI YoY · ${blsCore.period}`, value: <>{blsCore.yoy != null ? rate(blsCore.yoy) : "—"}{stale}</> }] : []),
    ...(blsU ? [{ key: "bls-u", label: `BLS unemployment · ${blsU.period}`, value: <>{rate(blsU.value, 1)}{stale}</> }] : []),
    ...(blsNfp ? [{ key: "bls-nfp", label: `BLS payrolls change · ${blsNfp.period}`,
      value: <>{blsNfp.change != null ? signed(blsNfp.change, 0, "k") : "—"}{stale}</> }] : []),
  ];
  const g = s?.nowcasts?.gdpnow, inf = s?.nowcasts?.inflation;
  const nowcasts: SumRow[] = !ready ? [] : [
    g ? { key: "gdpnow", label: `GDPNow ${g.quarter}`, value: <>{rate(g.value)} <span className="muted small">q/q ann.</span></> }
      : { key: "gdpnow", label: "GDPNow", value: "unavailable", tone: "muted" },
    inf?.cpi_mom != null
      ? { key: "cpi-nc", label: `CPI nowcast m/m · ${inf.period_month}`, value: <>{rate(inf.cpi_mom)}{inf.stale ? <span className="warn small"> stale</span> : null}</> }
      : { key: "cpi-nc", label: "CPI nowcast m/m", value: "unavailable", tone: "muted" },
  ];
  return (
    <Panel title="Macro outlook" source="FRED · BLS · Fed nowcasts · Kalshi · Yahoo" status={notReady ? "LOADING" : state.status}
      asOf={state.asOf} error={state.error} className="outlook"
      actions={<Link className="mini-link" to={`${isDemo() ? "/demo" : ""}/macro`}>All macro →</Link>}>
      <SumRows heading="Markets" rows={quotes} />
      <SumRows heading={s?.fed ? `Fed · ${meeting(s.fed.meeting_date)} meeting` : "Fed"} rows={fed} />
      <SumRows heading="Economy" rows={econ} />
      <SumRows heading="Latest BLS · official release" rows={bls} />
      <SumRows heading="Nowcasts · Atlanta Fed · Cleveland Fed" rows={nowcasts} />
      {!quotes.length && !fed.length && !econ.length && <p className="muted">No macro sections loaded.</p>}
    </Panel>
  );
}
