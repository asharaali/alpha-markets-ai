export type Kind = "print" | "market" | "quote" | "index" | "nowcast";
export interface Indicator { id: string; label: string; group: string; value: number; prev: number | null; change: number | null;
  mom: number | null; yoy: number | null; as_of: string; kind: Kind; source: string }
export interface Quote { symbol: string; label: string; price: number; prev_close: number | null; change_pct: number | null;
  as_of: number; market_open: boolean; kind: Kind; source: string }
export interface FedOdds { event: string; title: string; meeting_date: string; current_upper: number;
  outcomes: { label: string; prob: number }[]; url: string; kind: Kind; source: string }
export interface Odds { label: string; prob: number; url: string; kind: Kind; source: string }
export interface Sentiment { name: string; value: number; label: string; as_of: number; kind: Kind; source: string }
/** Slow feeds are fetched every few hours; `stale` = the last refetch failed and this is older data. */
interface SlowFeed { fetched_at?: number; stale?: boolean }
export interface BlsItem extends Indicator { period: string; units: string }
export interface BlsSection extends SlowFeed { items: BlsItem[]; source: string; kind: Kind }
export interface GdpNow extends Indicator { quarter: string; units: string; fetched_at?: number }
export interface InflationNowcast extends SlowFeed {
  source: string; as_of: string | null; units_month: string; units_quarter: string; errors?: Record<string, string>;
  period_month: string | null; cpi_mom: number | null; core_cpi_mom: number | null; pce_mom: number | null; core_pce_mom: number | null;
  period_quarter: string | null; cpi_qoq_ann: number | null; core_cpi_qoq_ann: number | null; pce_qoq_ann: number | null;
  core_pce_qoq_ann: number | null;
}
export interface Nowcasts { gdpnow?: GdpNow; inflation?: InflationNowcast }
export interface MacroBlob {
  ready: boolean; built_at?: number; errors?: Record<string, string>;
  sections?: {
    rates?: { items: Indicator[] }; inflation?: { items: Indicator[] }; jobs_growth?: { items: Indicator[] };
    fed?: FedOdds; recession?: Odds; markets?: { quotes: Quote[]; fallback: Indicator[] }; sentiment?: Sentiment;
    bls?: BlsSection; nowcasts?: Nowcasts;
  };
}
export const pct0 = (p: number) => `${Math.round(p * 100)}%`;
export const oddsPct = (p: number) => (p < 0.1 ? `${(p * 100).toFixed(1)}%` : pct0(p));
export const rate = (v: number, d = 2) => `${v.toFixed(d)}%`;
/** "+0.35" / "−0.10" with a real minus sign; unit appended as given. */
export const signed = (v: number, d = 2, unit = "") => `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(d)}${unit}`;
