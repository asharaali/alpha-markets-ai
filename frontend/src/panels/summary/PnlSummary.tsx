import { Link } from "react-router";
import { Panel } from "../../components/Panel";
import { SumRows } from "../../components/SumRows";
import { isDemo, useApi } from "../../lib/api";
import { LABEL, PnlDemoNote, tone, usd, type PnlBlob } from "../../pages/Pnl";

const link = (base: string) => <Link className="mini-link" to={`${base}/pnl`}>All P&amp;L →</Link>;

/** Demo never fetches /pnl (there is no demo snapshot): it shows the same private notice as the P&L page. */
export function PnlSummary() {
  return isDemo()
    ? <Panel title="P&L summary" source="private" status="DEMO" asOf={null} className="outlook" actions={link("/demo")}><PnlDemoNote /></Panel>
    : <LivePnlSummary />;
}

function LivePnlSummary() {
  const state = useApi<PnlBlob>("/pnl", { maxAgeSec: 1800, asOf: (d) => d.received_at ?? null, refreshSec: 120 });
  const { data } = state;
  if (state.status === "ERROR" && !data) {
    return <Panel title="P&L summary" source="/api/pnl" status="ERROR" asOf={null} error={state.error} className="outlook" actions={link("")} />;
  }
  if (!data || !data.ready || !data.totals) {
    return (
      <Panel title="P&L summary" source="Mac push job" status={data ? "STALE" : "LOADING"} asOf={null} className="outlook" actions={link("")}>
        <p>No snapshot yet. The Mac job (<code>mac/pnl_push.py</code>) has not pushed one to this server.</p>
      </Panel>
    );
  }
  const t = data.totals;
  return (
    <Panel title="P&L summary" source="sum of venues that reported" status={state.status} asOf={state.asOf}
      error={state.error} className="outlook" actions={link("")}>
      <SumRows rows={[
        { label: "Equity", value: usd(t.equity) },
        { label: "Today", value: usd(t.day_pnl, true), tone: tone(t.day_pnl) },
        { label: "Counted", value: t.venues_counted.map((v) => LABEL[v]).join(", ") || "none" },
        ...(t.venues_missing.length ? [{ label: "Missing", value: t.venues_missing.map((v) => LABEL[v]).join(", "), tone: "bad" }] : []),
      ]} />
    </Panel>
  );
}
