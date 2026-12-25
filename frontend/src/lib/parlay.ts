/** Parlay price check. Chances multiply only when the legs come from different games. */
export interface Leg { key: string; game: string; selection: string; chance: number; source: string }
export interface Chance { bid: number | null; price: number | null; model: number | null; book: number | null }

const fee = (p: number) => 0.07 * p * (1 - p);          // Kalshi taker fee per contract

/** The chance we use for a side we have on a sheet: the lower of our two opinions, else whichever
 *  independent price exists. Our model alone is never used: it is the weakest of the three. */
export function legChance(r: Chance): { chance: number; source: string } | null {
  if (r.book != null && r.model != null) return { chance: Math.min(r.book, r.model), source: r.book <= r.model ? "sportsbooks" : "our model" };
  if (r.book != null) return { chance: r.book, source: "sportsbooks" };
  if (r.bid != null && r.price != null) return { chance: (r.bid + r.price) / 2, source: "Kalshi price" };
  return null;
}

/** Add a leg, or remove it when it is already there. */
export const toggle = (slip: Leg[], leg: Leg): Leg[] =>
  slip.some((l) => l.key === leg.key) ? slip.filter((l) => l.key !== leg.key) : [...slip, leg];

const norm = (g: string) => g.trim().toLowerCase().replace(/\s+/g, " ");
/** Games that appear on more than one leg. */
export function sharedGames(slip: Leg[]): string[] {
  const n = new Map<string, number>();
  for (const l of slip) n.set(norm(l.game), (n.get(norm(l.game)) ?? 0) + 1);
  return [...new Set(slip.filter((l) => n.get(norm(l.game))! > 1).map((l) => l.game.trim()))];
}

/** Highest price (to a tenth of a cent) that at least breaks even after the fee. */
export function breakEven(fair: number): number {
  let p = Math.floor(fair * 1000) / 1000;
  while (p > 0 && p + fee(p) > fair + 1e-12) p = Math.round((p - 0.001) * 1000) / 1000;
  return Math.max(p, 0);
}

/** `quote` is the price of one contract in dollars (0-1). `ret` is the average result per $1 spent. */
export function check(slip: Leg[], quote: number | null) {
  const fair = slip.reduce((p, l) => p * l.chance, 1);
  const shared = sharedGames(slip);
  const ready = slip.length >= 2 && shared.length === 0;
  const ok = ready && quote != null && quote > 0 && quote < 1;
  const ret = ok ? fair / (quote + fee(quote)) - 1 : null;
  return { fair, shared, ready, ret, max: ready ? breakEven(fair) : null,
    verdict: ret == null ? null : ret < 0 ? ("OVERPAYING" as const) : ("PRICE OK" as const) };
}
