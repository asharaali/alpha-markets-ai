import { Link } from "react-router";
import { Panel } from "../../components/Panel";
import { SumRows, type SumRow } from "../../components/SumRows";
import { isDemo } from "../../lib/api";
import type { Outcomes, PoliticsBlob } from "../../pages/Politics";
import { useFeeds } from "../../shell/feeds";

const pct = (p: number) => `${Math.round(p * 100)}%`;
const signed = (x: number) => `${x > 0 ? "+" : x < 0 ? "−" : ""}${Math.abs(x).toFixed(1)}`;
const day = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString([], { month: "short", day: "numeric" });
const partyTone = (label: string) => (/^democrat/i.test(label) ? "p-D-text" : /^republican/i.test(label) ? "p-R-text" : "");

/** Settled → the winner, marked SETTLED. Open → the side the market leads, with its price. */
function control(name: string, o?: Outcomes): SumRow {
  const rows = o?.rows ?? [];
  if (!rows.length) return { label: name, value: "—" };
  const top = rows.reduce((a, b) => (b.prob > a.prob ? b : a));
  if (o?.settled) return { label: name, tone: partyTone(top.label), value: <>{top.label} <span className="sum-tag">SETTLED</span></> };
  return { label: name, tone: partyTone(top.label), value: `${top.label} ${pct(top.prob)}` };
}

/** Home summary of the /politics blob, read from the shared shell feed (no extra request). */
export function PoliticalOutlook() {
  const { politics: state } = useFeeds();
  const notReady = state.data != null && !state.data.ready;
  const s: NonNullable<PoliticsBlob["sections"]> = state.data?.sections ?? {};
  const appr = s.approval?.current ?? s.approval?.final;
  const gen = s.generic?.current ?? s.generic?.final ?? null;
  const races = s.races;
  const approval: SumRow[] = appr ? [
    { label: "Approve", value: `${appr.a.toFixed(1)}%` },
    { label: "Disapprove", value: `${appr.b.toFixed(1)}%` },
    { label: "Net", value: signed(appr.net), tone: appr.net < 0 ? "bad" : "good" },
  ] : [{ label: "Approval", value: <span className="muted">{state.data?.errors?.approval ? "unavailable" : "no polls yet"}</span> }];
  const generic: SumRow = gen
    ? { label: s.generic?.current ? "Generic ballot" : `Generic ballot (final, ${day(gen.date)})`,
        tone: gen.net >= 0 ? "p-D-text" : "p-R-text",
        value: gen.net >= 0 ? `D+${gen.net.toFixed(1)}` : `R+${(-gen.net).toFixed(1)}` }
    : { label: "Generic ballot", value: <span className="muted">no current average</span> };
  const status = state.status === "LIVE" && state.data?.errors && Object.keys(state.data.errors).length ? "STALE" : state.status;
  return (
    <Panel title="Political outlook" source="VoteHub polls (our average) · Kalshi" status={notReady ? "STALE" : status}
      asOf={state.asOf} error={state.error} className="outlook"
      actions={<Link className="mini-link" to={`${isDemo() ? "/demo" : ""}/politics`}>All politics →</Link>}>
      {notReady ? <p className="muted">No politics data yet. The refresh job builds it within a few minutes of a deploy.</p> : <>
        <SumRows heading="Presidential approval" rows={approval} />
        <SumRows heading="Congress" rows={[
          generic,
          control("House control", s.markets?.control_house),
          control("Senate control", s.markets?.control_senate),
        ]} />
        <SumRows heading={`Races${races?.cycle ? ` · ${races.cycle}` : ""}`} rows={races ? [
          { label: "Tracked", value: races.total },
          { label: "Settled", value: races.settled },
          { label: "Pending", value: races.pending ?? "—" },
        ] : [{ label: "Races", value: <span className="muted">not loaded</span> }]} />
      </>}
    </Panel>
  );
}
