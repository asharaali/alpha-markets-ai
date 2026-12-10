import { Link } from "react-router";
import { Panel } from "../../components/Panel";
import { SumRows, type SumRow } from "../../components/SumRows";
import { isDemo } from "../../lib/api";
import { useFeeds } from "../../shell/feeds";
import { oddsPct, rate } from "../macro/types";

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
  return (
    <Panel title="Macro outlook" source="FRED · Kalshi · Yahoo" status={notReady ? "LOADING" : state.status}
      asOf={state.asOf} error={state.error} className="outlook"
      actions={<Link className="mini-link" to={`${isDemo() ? "/demo" : ""}/macro`}>All macro →</Link>}>
      <SumRows heading="Markets" rows={quotes} />
      <SumRows heading={s?.fed ? `Fed · ${meeting(s.fed.meeting_date)} meeting` : "Fed"} rows={fed} />
      <SumRows heading="Economy" rows={econ} />
      {!quotes.length && !fed.length && !econ.length && <p className="muted">No macro sections loaded.</p>}
    </Panel>
  );
}
