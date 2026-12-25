import { describe, expect, it } from "vitest";
import { breakEven, check, legChance, sharedGames, toggle, type Leg } from "./parlay";

const leg = (key: string, chance = 0.6, game = key): Leg => ({ key, game, selection: key, chance, source: "you" });

describe("parlay check", () => {
  it("multiplies legs from different games and flags an overpriced quote", () => {
    // Four longshots quoted slightly above what their chances are worth.
    const c = check([leg("a", 0.29), leg("b", 0.45), leg("c", 0.28), leg("d", 0.36)], 0.014);
    expect(c.fair).toBeCloseTo(0.01315, 4);
    expect(c.verdict).toBe("OVERPAYING");
    expect(c.ret).toBeCloseTo(-0.121, 2);
  });
  it("break-even includes the fee: that price is OK, a tenth of a cent more is not", () => {
    const slip = [leg("a"), leg("b")];
    const p = breakEven(0.36);
    expect(check(slip, p).verdict).toBe("PRICE OK");
    expect(check(slip, p + 0.001).verdict).toBe("OVERPAYING");
    expect(breakEven(0.0005)).toBe(0);
  });
  it("refuses to judge legs from the same game, however the game is typed", () => {
    const c = check([leg("a", 0.5, "Lions at Vikings"), leg("b", 0.5, " lions  at vikings ")], 0.01);
    expect(c.shared).toEqual(["Lions at Vikings", "lions  at vikings"]);
    expect([c.verdict, c.max]).toEqual([null, null]);
    expect(sharedGames([leg("a"), leg("b")])).toEqual([]);
  });
  it("needs two legs and a real quote", () => {
    expect(check([leg("a")], 0.5).verdict).toBeNull();
    for (const q of [null, 0, 1, Number.NaN]) expect(check([leg("a"), leg("b")], q).verdict).toBeNull();
  });
  it("uses the lower opinion, never our model alone", () => {
    expect(legChance({ bid: 0.4, price: 0.42, model: 0.6, book: 0.5 })).toEqual({ chance: 0.5, source: "sportsbooks" });
    expect(legChance({ bid: 0.4, price: 0.42, model: 0.6, book: null })?.chance).toBeCloseTo(0.41);
    expect(legChance({ bid: null, price: 0.42, model: 0.6, book: null })).toBeNull();
  });
  it("toggles by leg", () => {
    expect(toggle(toggle([], leg("a")), leg("a"))).toEqual([]);
  });
});
