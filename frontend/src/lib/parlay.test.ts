import { describe, expect, it } from "vitest";
import { combine, maxPrice, toggle, type Leg } from "./parlay";

const leg = (event: string, o: Partial<Leg> = {}): Leg =>
  ({ event, matchup: event, selection: `${event} win`, price: 0.5, fair: 0.6, proven: true, ...o });

describe("parlay", () => {
  it("max price leaves two cents after the fee, matching the backend rule", () => {
    expect(maxPrice(0.6)).toBe(0.56);
    expect(maxPrice(0.02)).toBeNull();
  });
  it("keeps one leg per game and at most four", () => {
    let s = toggle(toggle([], leg("A")), leg("A", { selection: "A over" }));
    expect(s.map((l) => l.selection)).toEqual(["A over"]);
    for (const e of ["B", "C", "D", "E"]) s = toggle(s, leg(e));
    expect(s.map((l) => l.event)).toEqual(["A", "B", "C", "D"]);
    expect(toggle(s, leg("B")).map((l) => l.event)).toEqual(["A", "C", "D"]);
  });
  it("multiplies the chances, needs two legs, and one unproven leg makes it unproven", () => {
    expect(combine([leg("A")]).max).toBeNull();
    const c = combine([leg("A"), leg("B", { proven: false })]);
    expect(c.fair).toBeCloseTo(0.36);
    expect(c.max).toBe(0.32);
    expect(c.proven).toBe(false);
  });
});
