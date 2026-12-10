export type EvidenceState = "PROVEN" | "WATCHING" | "FAILING";

export interface CardEvidence {
  state: EvidenceState; calls: number; clusters: number; reason: string;
  model_log_loss: number | null; market_log_loss: number | null; roi_after_fees: number | null;
}

export interface BoardCard {
  id: string; venue: "kalshi"; ticker: string; series: string; game_id: string; matchup: string;
  kickoff: string | null; selection: string; side: "yes" | "no"; market_type: string; settlement: string;
  price: number; hit: number; raw_hit: number; market_prob: number | null; edge_cents: number;
  max_entry_price: number; robust: boolean; reasons: string[]; missing: string[]; warnings: string[];
  evidence: CardEvidence; stake: number; contracts: number; model_version: string | null;
  /** Which limit bound the stake ("per-trade cap", "daily cap", ...), or null if Kelly alone. */
  capped_by: string | null;
  /** How the stake was sized, or why it is zero. */
  sizing_note: string;
  trade: { url: string; in_app: boolean };
  /** The game's stored X research. Display context only: never changes hit, edge or stake. */
  x_context?: XContext;
  /** Separate "model + X" family. WATCHING / stake 0 until PROVEN. Does not replace ensemble numbers. */
  model_x?: ModelXView;
  /** ESPN (unofficial) injury report for both teams. Display only, NOT in the model. Absent when ESPN has nothing for this game. */
  injuries?: CardInjuries;
  /** ESPN (unofficial) game status / score. Display only. Absent when ESPN has no row for this game. */
  live?: CardLive;
}

export interface InjuredPlayer {
  player: string; short: string; pos: string; status: string; note: string;
  date: string | null; injury: string | null;
}

export interface CardInjuries {
  /** When the ESPN feed was fetched (UNIX seconds). */
  as_of: number;
  /** Older than 12h: shown, but marked STALE and never read as current. */
  stale: boolean;
  source: string;
  note: string;
  away_team: string; home_team: string;
  /** null: ESPN has no report for this team (availability unknown). []: ESPN lists nobody injured. */
  away: InjuredPlayer[] | null;
  home: InjuredPlayer[] | null;
}

export interface CardLive {
  state: "pre" | "in" | "post";
  completed: boolean;
  detail: string;
  away_score: number | null;
  home_score: number | null;
  as_of: number;
  stale: boolean;
  source?: string;
}

export interface ModelXView {
  strategy: "model_x";
  applied: boolean;
  hit: number | null;
  raw_hit: number | null;
  edge_cents: number | null;
  evidence: CardEvidence;
  stake: number;
  contracts: number;
  adjustment: string | null;
  reasons?: string[];
  shift?: number;
  x_as_of?: number;
  capped_by?: string | null;
  sizing_note?: string;
}


/** LIVE: as_of within 45 min. STALE: older, still shown but marked. OFF: no research stored. */
export type XContextStatus = "LIVE" | "STALE" | "OFF";

export interface XContext {
  status: XContextStatus;
  /** When the research was current (UNIX seconds); null when OFF. */
  as_of: number | null;
  summary: string;
  posts: { url: string; posted_at?: string }[];
  features: Record<string, unknown>;
  hard_news: boolean;
  hard_news_text: string;
  stale: boolean;
}

export interface BoardResponse {
  season: number; week: number; built_at: number; cards: BoardCard[];
  counts: Record<EvidenceState, number>; thresholds: { min_calls: number; min_clusters: number };
  empty_reason: string | null;
  /** The analysis's own warnings, e.g. that a failed refresh is serving an older build. */
  warnings?: string[];
}
