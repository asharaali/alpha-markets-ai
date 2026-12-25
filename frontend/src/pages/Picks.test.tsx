import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubFetch } from "../test-fetch";
import { Picks, type Sheet, type SheetRow } from "./Picks";

afterEach(() => vi.unstubAllGlobals());
const now = () => Date.now() / 1000;
const row = (o: Partial<SheetRow> = {}): SheetRow => ({ selection: "Bears to win", ticker: "T", side: "yes", market: "winner",
  price: 0.5, model: 0.62, book: 0.6, fair: 0.6, max_price: 0.56, edge_cents: 8, clears: true, why: "ok", ...o });
const sheet = (id: string, o: Partial<Sheet> = {}): Sheet => ({ id, sport: "nfl", league: "NFL", matchup: `${id} game`, start: now() + 9000,
  started: false, projected: null, rows: [row({ clears: false })], injuries: null, notes: [], verdict: "PASS", paper: false, pick: null,
  reason: "Too expensive", ...o });
const pick = (id: string, sel: string, o: Partial<Sheet> = {}) =>
  sheet(id, { paper: true, pick: row({ selection: sel }), rows: [row({ selection: sel })], ...o });
const show = (sheets: Sheet[]) => {
  stubFetch({ "/api/sheets": [200, { ready: true, built_at: now(), sheets, errors: [],
    record: { sports: { nfl: { picks: 3, settled: 2, won: 1, needed: 150, roi: -0.03, ci95: [-1, 0.9], state: "WATCHING" } } } }] });
  render(<Picks />);
};

describe("Picks page", () => {
  it("says no bets and no parlay when every game is a pass", async () => {
    show([sheet("A")]);
    expect(await screen.findByText("No bets today")).toBeInTheDocument();
    expect(screen.getByText(/No parlay today/)).toBeInTheDocument();
    expect(screen.getByText("PASS")).toBeInTheDocument();
    expect(screen.getByText("2/150")).toBeInTheDocument();
  });

  it("a paper pick is never shown as a bet", async () => {
    show([pick("A", "Bears to win")]);
    expect(await screen.findByText("PAPER PICK")).toBeInTheDocument();
    expect(screen.queryByText("BET")).toBeNull();
    expect(screen.getByText("No bets today")).toBeInTheDocument();
  });

  it("builds a parlay from two games with a max price, marked paper", async () => {
    show([pick("A", "Bears to win"), pick("B", "Rams to win", { verdict: "BET", paper: false })]);
    expect(await screen.findByText("1 bet today")).toBeInTheDocument();
    for (const b of screen.getAllByRole("button", { name: "Add to parlay" })) fireEvent.click(b);
    const slip = screen.getByRole("region", { name: "Parlay" });
    expect(within(slip).getByText("36%")).toBeInTheDocument();
    expect(within(slip).getByText("32¢")).toBeInTheDocument();
    expect(within(slip).getByText(/Paper only/)).toBeInTheDocument();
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
