import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubFetch } from "../test-fetch";
import { Picks, type Sheet, type SheetRow } from "./Picks";

afterEach(() => vi.unstubAllGlobals());
const now = () => Date.now() / 1000;
const row = (o: Partial<SheetRow> = {}): SheetRow => ({ selection: "Bears to win", ticker: "T", side: "yes", market: "winner",
  bid: 0.49, price: 0.5, model: 0.62, book: 0.6, fair: 0.6, max_price: 0.56, edge_cents: 8, clears: true, why: "ok", ...o });
const sheet = (id: string, o: Partial<Sheet> = {}): Sheet => ({ id, sport: "nfl", league: "NFL", matchup: `${id} game`, start: now() + 9000,
  started: false, projected: null, rows: [row({ clears: false })], injuries: null, notes: [], verdict: "PASS", paper: false, pick: null,
  reason: "Too expensive", ...o });
const pick = (id: string, sel: string, o: Partial<Sheet> = {}) =>
  sheet(id, { paper: true, pick: row({ selection: sel }), rows: [row({ selection: sel })], ...o });
const show = (sheets: Sheet[], extra: object = {}) => {
  stubFetch({ "/api/sheets": [200, { ready: true, built_at: now(), sheets, errors: [], ...extra,
    record: { sports: { nfl: { picks: 3, settled: 2, won: 1, needed: 150, roi: -0.03, ci95: [-1, 0.9], state: "WATCHING" } } } }] });
  render(<Picks />);
};

describe("Picks page", () => {
  it("says no bets when every game is a pass", async () => {
    show([sheet("A")]);
    expect(await screen.findByText("No bets today")).toBeInTheDocument();
    expect(screen.getByText("PASS")).toBeInTheDocument();
    expect(screen.getByText("2/150")).toBeInTheDocument();
  });

  it("a paper pick is never shown as a bet", async () => {
    show([pick("A", "Bears to win")]);
    expect(await screen.findByText("PAPER PICK")).toBeInTheDocument();
    expect(screen.queryByText("BET")).toBeNull();
    expect(screen.getByText("No bets today")).toBeInTheDocument();
  });

  const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
  const manual = (bet: string, game: string, chance: string) => {
    type("Bet", bet); type("Game", game); type("Chance %", chance);
    fireEvent.click(screen.getByRole("button", { name: "Add leg" }));
  };

  it("checks a parlay of sheet legs against Kalshi's quote", async () => {
    show([pick("A", "Bears to win"), pick("B", "Rams to win", { verdict: "BET", paper: false })]);
    expect(await screen.findByText("1 bet today")).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: "Add Bears to win, A game" })[0]);
    fireEvent.click(screen.getAllByRole("button", { name: "Add Rams to win, B game" })[0]);
    const slip = screen.getByRole("region", { name: "Parlay checker" });
    expect(within(slip).getByText("36%")).toBeInTheDocument();
    type("Kalshi's quote, in cents", "40");
    expect(within(slip).getByText("OVERPAYING")).toBeInTheDocument();
    type("Kalshi's quote, in cents", "30");
    expect(within(slip).getByText("PRICE OK")).toBeInTheDocument();
    type("Kalshi's quote, in cents", "abc");
    expect(within(slip).getByText(/between 0 and 100/)).toBeInTheDocument();
  });

  it("takes typed-in legs, and will not judge two legs from one game", async () => {
    show([sheet("A")]);
    await screen.findByText("No bets today");
    manual("Gibbs TD", "Lions at Vikings", "61");
    manual("Waddle TD", "Broncos at Raiders", "28");
    expect(screen.getByText("17%")).toBeInTheDocument();
    manual("Jefferson TD", "lions at vikings", "54");
    expect(screen.getByText(/Can't check this one/)).toBeInTheDocument();
    expect(screen.queryByText("17%")).toBeNull();
    manual("Bad", "X", "150");
    expect(screen.getByText(/Chance must be between/)).toBeInTheDocument();
  });

  it("adds player props from two games as legs at Kalshi's price", async () => {
    const prop = (t: string, name: string, kind = "Touchdowns") => ({ ticker: t, kind, name, bid: 0.49, price: 0.51 });
    show([sheet("A", { props: [prop("1", "Jacobs: 1+"), prop("2", "Love: 250+", "Passing yards")] }), sheet("B", { props: [prop("3", "Allen: 1+")] })]);
    await screen.findByText("No bets today");
    screen.getAllByRole("button", { expanded: false }).forEach((b) => fireEvent.click(b));
    expect(screen.queryByText("Love: 250+")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Add Jacobs: 1+ touchdowns, A game" }));
    fireEvent.click(screen.getByRole("button", { name: "Add Allen: 1+ touchdowns, B game" }));
    expect(within(screen.getByRole("region", { name: "Parlay checker" })).getByText("25%")).toBeInTheDocument();
    const a = screen.getByRole("region", { name: "Player props, A game" });
    fireEvent.change(within(a).getByLabelText("Prop type"), { target: { value: "Passing yards" } });
    expect(within(a).getByText("Love: 250+")).toBeInTheDocument();
  });

  it("labels an unproven value parlay as paper and shows whether alerts are on", async () => {
    show([sheet("A")], { alerts_on: true, parlay: { legs: [{ matchup: "A", selection: "Bears to win" }, { matchup: "B", selection: "Rams to win" }], fair: 0.36, max_quote: 0.311, proven: false } });
    const box = await screen.findByRole("region", { name: "Value parlay" });
    expect(await within(box).findByText("31.1¢")).toBeInTheDocument();
    expect(within(box).getByText("PAPER PICK")).toBeInTheDocument();
    expect(within(box).getByText(/alerts are on/)).toBeInTheDocument();
  });

  it("filters by sport and hides started games", async () => {
    show([sheet("A"), sheet("S", { sport: "soccer" }), sheet("Z", { started: true })]);
    await screen.findByText("A game");
    expect(screen.queryByText("Z game")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Soccer" }));
    expect(screen.queryByText("A game")).toBeNull();
    expect(screen.getByText("S game")).toBeInTheDocument();
  });
});
