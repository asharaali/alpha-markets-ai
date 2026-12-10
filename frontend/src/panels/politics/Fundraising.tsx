import { Fragment, useState } from "react";
import { Panel } from "../../components/Panel";
import type { PanelStatus } from "../../lib/api";

export interface FecCandidate { name: string; party: string | null; incumbent: boolean; receipts: number | null;
  disbursements: number | null; cash_on_hand: number | null; coverage_end_date: string | null; fec_id: string }
export interface FecRace { key: string; office: "H" | "S"; state: string; district: string | null; label: string;
  total_receipts: number; coverage_end_date: string | null; candidates: FecCandidate[] }
export interface FecSection { status: "ok" | "partial" | "rate_limited" | "error" | "key_missing" | null; message: string | null;
  source: string; cycle: number; fetched_at: number | null; completed_at: number | null; stale: boolean; races: FecRace[] }

const TITLE = "Fundraising (FEC)";
const SOURCE = "FEC (official filings, may lag)";
/** Filings are quarterly-ish; data last fetched more than 3 days ago is shown as STALE. */
export const FEC_STALE_SEC = 3 * 86400;
const TOP = 10;

/** $1.2M style: B / M / K with one decimal, whole dollars below $1K. */
export function money(x: number | null | undefined): string {
  if (x == null || !Number.isFinite(x)) return "—";
  const a = Math.abs(x), s = x < 0 ? "−" : "";
  if (a >= 1e9) return `${s}$${(a / 1e9).toFixed(1)}B`;
  if (a >= 1e6) return `${s}$${(a / 1e6).toFixed(1)}M`;
  if (a >= 1e3) return `${s}$${(a / 1e3).toFixed(a >= 1e5 ? 0 : 1)}K`;
  return `${s}$${Math.round(a)}`;
}

const dot = (party: string | null) => (party === "DEM" ? "D" : party === "REP" ? "R" : "I");
const asOfDay = (iso: string | null) =>
  iso ? new Date(`${iso}T12:00:00`).toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" }) : "—";

export function fecStatus(fec: FecSection | undefined, pageStatus: PanelStatus, nowSec = Date.now() / 1000): PanelStatus {
  if (!fec) return pageStatus === "LOADING" || pageStatus === "ERROR" ? pageStatus : "STALE";
  if (fec.status === "key_missing") return "OFF";
  if (pageStatus === "DEMO" || pageStatus === "LOADING" || pageStatus === "ERROR") return pageStatus;
  if (!fec.races.length) return "STALE";
  const old = fec.fetched_at == null || nowSec - fec.fetched_at > FEC_STALE_SEC;
  return fec.stale || old ? "STALE" : "LIVE";
}

function Candidates({ race }: { race: FecRace }) {
  return (
    <table className="table fec-cands"><thead><tr><th>Candidate</th><th className="r">Raised</th><th className="r">Spent</th>
      <th className="r" title="Cash on hand at the end of the coverage period">Cash</th></tr></thead>
      <tbody>{race.candidates.map((c) => (
        <tr key={c.fec_id}><td><span className={`pol-dot p-${dot(c.party)}`} />{c.name}{" "}
          <span className="muted small">{c.party ?? "—"}{c.incumbent ? " · inc." : ""}</span></td>
          <td className="num r">{money(c.receipts)}</td><td className="num r">{money(c.disbursements)}</td>
          <td className="num r">{money(c.cash_on_hand)}</td></tr>))}
      </tbody></table>
  );
}

export function Fundraising({ fec, status, pick }: { fec?: FecSection; status: PanelStatus; pick?: string | null }) {
  const [open, setOpen] = useState<string | null>(null);
  const chip = fecStatus(fec, status);
  const asOf = fec?.fetched_at ?? null;
  if (!fec || fec.status === "key_missing") {
    return (
      <Panel title={TITLE} source={SOURCE} status={chip} asOf={null}>
        {fec ? <p className="muted"><b>FEC key not set</b> — fundraising is switched off on this server, not broken.
          Set <code>FEC_API_KEY</code> to turn it on.</p>
          : <p className="muted">FEC fundraising unavailable. The FEC refresh job has not produced data yet.</p>}
      </Panel>
    );
  }
  const picked = pick ? fec.races.find((r) => r.key === pick) : undefined;
  const rows = [...fec.races].sort((a, b) => b.total_receipts - a.total_receipts).slice(0, TOP);
  const latest = fec.races.map((r) => r.coverage_end_date).filter((d): d is string => !!d).sort().pop() ?? null;
  return (
    <Panel title={TITLE} source={SOURCE} status={chip} asOf={asOf}>
      {fec.message && chip === "STALE" && <p className="small warn">{fec.message}</p>}
      {picked ? <>
        <h3 className="pol-h3">{picked.label} · selected on the map</h3>
        <Candidates race={picked} />
        <p className="footnote">As of the coverage end date {asOfDay(picked.coverage_end_date)}. Total raised by all filers:{" "}
          <span className="num">{money(picked.total_receipts)}</span>.</p>
      </> : rows.length === 0 ? <p className="muted">FEC fundraising unavailable for the tracked races yet.</p> : <>
        <table className="table"><thead><tr><th>Race</th><th>Top raiser</th>
          <th className="r" title="Total receipts of every active candidate in the race">Raised (all)</th></tr></thead>
          <tbody>{rows.map((r) => {
            const lead = r.candidates[0];
            const isOpen = open === r.key;
            return (
              <Fragment key={r.key}>
                <tr><td className="num"><button type="button" className="link-btn fec-race" aria-expanded={isOpen}
                  onClick={() => setOpen(isOpen ? null : r.key)}>{isOpen ? "▾" : "▸"} {r.label}</button></td>
                  <td>{lead ? <><span className={`pol-dot p-${dot(lead.party)}`} />{lead.name}</> : "—"}</td>
                  <td className="num r">{money(r.total_receipts)}</td></tr>
                {isOpen && <tr className="fec-open"><td colSpan={3}><Candidates race={r} /></td></tr>}
              </Fragment>);
          })}</tbody></table>
        <p className="footnote">Top {rows.length} tracked races by money raised; click one for its top 4 candidates.
          As of coverage end dates up to {asOfDay(latest)}. Matched to our races by state and district.</p>
      </>}
      {pick && !picked && <p className="footnote">No FEC filings matched for {pick.replace(/^S-/, "")} Senate.</p>}
    </Panel>
  );
}
