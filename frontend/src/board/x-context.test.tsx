import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Board } from "../pages/Board";
import { stubFetch } from "../test-fetch";
import { board, card } from "./fixtures";
import demoBoard from "../../public/demo/board.json";
import type { BoardCard, BoardResponse, ModelXView, XContext } from "./types";

afterEach(() => vi.unstubAllGlobals());

const DISCLAIMER = "Context only. Not a recommendation until this signal is PROVEN.";
const POST = "https://x.com/beatwriter/status/1863000000000000001";
const AS_OF = Date.UTC(2026, 10, 20, 17, 5) / 1000; // a past day → "Nov 20 HH:MM"

const xc = (over: Partial<XContext> = {}): XContext => ({
  status: "LIVE", as_of: AS_OF, summary: "Burrow limited Thursday, expected to start.",
  posts: [{ url: POST, posted_at: "2026-11-20T16:40:00Z" }], features: {},
  hard_news: false, hard_news_text: "", stale: false, ...over,
});

const mx = (over: Partial<ModelXView> = {}): ModelXView => ({
  strategy: "model_x", applied: true, hit: 0.36, raw_hit: 0.44, edge_cents: 9.2,
  evidence: { state: "WATCHING", calls: 12, clusters: 12, reason: "Only 12 games settled (needs 40).",
    model_log_loss: null, market_log_loss: null, roi_after_fees: null },
  stake: 0, contracts: 0, adjustment: "QB upgraded to probable (+3.0%)", reasons: ["QB upgraded to probable (+3.0%)"],
  shift: 0.03, x_as_of: AS_OF, capped_by: null, sizing_note: "No stake until model + X is PROVEN for this kind of bet.",
  ...over,
});

const renderCard = async (over: Partial<BoardCard>) => {
  stubFetch({ "/api/board": [200, board([card(over)])] });
  render(<MemoryRouter initialEntries={["/board"]}><Board /></MemoryRouter>);
  await screen.findByText("Bengals at Commanders");
  return screen.queryByRole("region", { name: "X context" });
};

/** The ensemble's primary figures must be the fixture's, whatever model + X says. */
const expectEnsembleFigures = () => {
  const hit = screen.getByText("31%");
  expect(hit.closest(".fig")).toHaveTextContent("HIT");
  expect(screen.getByText("25¢").closest(".fig")).toHaveTextContent("PRICE");
  expect(screen.getByText("+4.6¢").closest(".fig")).toHaveTextContent("EDGE");
};

describe("Trade Board X context", () => {
  it("LIVE: summary, X as-of, a safe post link and the disclaimer", async () => {
    const block = (await renderCard({ x_context: xc() }))!;
    const x = within(block);
    expect(x.getByText("LIVE")).toBeInTheDocument();
    expect(x.getByText("Burrow limited Thursday, expected to start.")).toBeInTheDocument();
    expect(x.getByText(/X research as of/)).toHaveTextContent(/X research as of Nov 20 \d\d:\d\d/);
    const link = x.getByRole("link", { name: "x.com/1863000000000000001" });
    expect(link).toHaveAttribute("href", POST);
    expect(link).toHaveAttribute("target", "_blank");
    expect(link.getAttribute("rel")).toContain("noopener");
    expect(x.getByText(DISCLAIMER)).toBeInTheDocument();
  });

  it("STALE: summary still shown, marked STALE and not live", async () => {
    const block = (await renderCard({ x_context: xc({ status: "STALE", stale: true }) }))!;
    const x = within(block);
    expect(x.getByText("Burrow limited Thursday, expected to start.")).toBeInTheDocument();
    expect(x.getByText("STALE")).toHaveClass("chip-x-stale");
    expect(x.getByText("not live")).toBeInTheDocument();
    expect(x.queryByText("LIVE")).not.toBeInTheDocument();
  });

  it("OFF: says OFF and invents no summary, as-of or links", async () => {
    const block = (await renderCard({ x_context: xc({ status: "OFF", as_of: null, summary: "", posts: [] }) }))!;
    const x = within(block);
    expect(x.getByText("OFF")).toHaveClass("chip-x-off");
    expect(x.queryByText(/X research as of/)).not.toBeInTheDocument();
    expect(x.queryByRole("link")).not.toBeInTheDocument();
    expect(block.querySelector(".x-summary")).toBeNull();
    expect(x.getByText(DISCLAIMER)).toBeInTheDocument();
  });

  it("hard news: shows the warning banner with its text", async () => {
    const block = (await renderCard({ x_context: xc({ hard_news: true, hard_news_text: "Burrow ruled OUT (ankle)." }) }))!;
    expect(within(block).getByRole("alert")).toHaveTextContent("Burrow ruled OUT (ankle).");
  });

  it("hard news with no text falls back to a generic warning", async () => {
    const block = (await renderCard({ x_context: xc({ hard_news: true, hard_news_text: "" }) }))!;
    expect(within(block).getByRole("alert")).toHaveTextContent("Hard news on this game.");
  });

  it("no x_context: no block, no banner, no crash", async () => {
    const block = await renderCard({});
    expect(block).toBeNull();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByText(DISCLAIMER)).not.toBeInTheDocument();
    expectEnsembleFigures();
  });

  it("model + X not applied: no model + X numbers", async () => {
    const block = (await renderCard({ x_context: xc({ status: "OFF", as_of: null, summary: "", posts: [] }),
      model_x: mx({ applied: false, hit: null, raw_hit: null, edge_cents: null, adjustment: null }) }))!;
    expect(within(block).queryByLabelText("Model + X")).not.toBeInTheDocument();
  });

  it("model + X WATCHING: adjustment shown, no stake until proven, ensemble figures unchanged", async () => {
    const block = (await renderCard({ x_context: xc(), model_x: mx() }))!;
    const m = within(within(block).getByLabelText("Model + X"));
    expect(m.getByText(/WATCHING/)).toBeInTheDocument();
    expect(m.getByText("hit 36%")).toBeInTheDocument();
    expect(m.getByText("edge +9.2¢ after fees")).toBeInTheDocument();
    expect(m.getByText("QB upgraded to probable (+3.0%)")).toBeInTheDocument();
    expect(m.getByText("no stake until proven")).toBeInTheDocument();
    expect(m.queryByText(/stake \$/)).not.toBeInTheDocument();
    expectEnsembleFigures();
    expect(screen.queryByText("36%")).not.toBeInTheDocument();
  });

  it("model + X PROVEN: its stake shows, the ensemble figures stay primary", async () => {
    const proven = mx({ stake: 12.5, contracts: 50, capped_by: null, sizing_note: "25% Kelly",
      evidence: { ...mx().evidence, state: "PROVEN", calls: 210, clusters: 55, reason: "Beats the market on 55 games." } });
    const block = (await renderCard({ x_context: xc(), model_x: proven }))!;
    const m = within(within(block).getByLabelText("Model + X"));
    expect(m.getByText(/PROVEN \(210 calls\)/)).toBeInTheDocument();
    expect(m.getByText("stake $12.50 (50 contracts)")).toBeInTheDocument();
    expectEnsembleFigures();
    expect(screen.getByText(/stake \$25\.00 \(100 contracts\) · per-trade cap/)).toBeInTheDocument();
  });

  it("drops a non-http post URL instead of linking it", async () => {
    const block = (await renderCard({ x_context: xc({ posts: [{ url: "javascript:alert(1)" }] }) }))!;
    expect(within(block).queryByRole("link")).not.toBeInTheDocument();
  });
});

describe("Demo board X context sample data", () => {
  const demo = demoBoard as unknown as BoardResponse;
  const withX = demo.cards.filter((c) => c.x_context);

  it("has several cards with well-formed x_context, mixing LIVE, STALE and hard news", () => {
    expect(withX.length).toBeGreaterThanOrEqual(3);
    for (const c of withX) {
      const x = c.x_context!;
      expect(["LIVE", "STALE", "OFF"]).toContain(x.status);
      expect(x.stale).toBe(x.status === "STALE");
      expect(typeof x.summary).toBe("string");
      expect(typeof x.hard_news).toBe("boolean");
      expect(typeof x.hard_news_text).toBe("string");
      expect(x.features).toBeTypeOf("object");
      for (const p of x.posts) expect(p.url).toMatch(/^https:\/\/x\.com\/example_[a-z]+\/status\/\d+$/);
    }
    const statuses = new Set(withX.map((c) => c.x_context!.status));
    expect(statuses).toContain("LIVE");
    expect(statuses).toContain("STALE");
    expect(withX.some((c) => c.x_context!.hard_news)).toBe(true);
    expect(withX.some((c) => c.model_x?.applied)).toBe(true);
    expect(demo.counts.PROVEN).toBe(0); // the demo board still has nothing proven
  });

  it("renders the X context block for a demo card under /demo/board", async () => {
    const first = withX.find((c) => c.model_x?.applied)!;
    stubFetch({ "/static/terminal/demo/board.json": [200, { ...demo, cards: [first] }], "/api/board": [200, board([first])] });
    window.history.pushState({}, "", "/demo/board");
    try {
      render(<MemoryRouter initialEntries={["/demo/board"]}><Board /></MemoryRouter>);
      await screen.findByText(first.matchup);
      const block = screen.getByRole("region", { name: "X context" });
      expect(within(block).getByText(first.x_context!.summary)).toBeInTheDocument();
      expect(within(block).getByLabelText("Model + X")).toBeInTheDocument();
    } finally {
      window.history.pushState({}, "", "/");
    }
  });
});
