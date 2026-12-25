/** Parlay maths. Legs come only from game-sheet picks, one per game, so they can be multiplied. */
export interface Leg { event: string; matchup: string; selection: string; price: number; fair: number; proven: boolean }
export const MAX_LEGS = 4;

const fee = (p: number) => 0.07 * p * (1 - p);          // Kalshi taker fee per contract

/** Highest whole-cent price that still leaves `edge` after the fee; null when none does. */
export function maxPrice(fair: number, edge = 0.02): number | null {
  for (let c = 99; c >= 1; c--) if (fair - c / 100 - fee(c / 100) >= edge - 1e-9) return c / 100;
  return null;
}

/** Tap a leg on or off. A second pick from the same game replaces the first: same-game legs move together. */
export function toggle(slip: Leg[], leg: Leg): Leg[] {
  if (slip.some((l) => l.event === leg.event && l.selection === leg.selection)) return slip.filter((l) => l.event !== leg.event);
  const rest = slip.filter((l) => l.event !== leg.event);
  return rest.length >= MAX_LEGS ? slip : [...rest, leg];
}

export function combine(slip: Leg[]) {
  const fair = slip.reduce((p, l) => p * l.fair, 1);
  const cost = slip.reduce((p, l) => p * l.price, 1);
  return { fair, cost, max: slip.length >= 2 ? maxPrice(fair) : null, proven: slip.length > 0 && slip.every((l) => l.proven) };
}
