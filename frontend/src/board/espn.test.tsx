import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Board } from "../pages/Board";
import { stubFetch } from "../test-fetch";
import { board, card } from "./fixtures";
import demoBoard from "../../public/demo/board.json";
import type { BoardCard, BoardResponse, CardInjuries, CardLive } from "./types";

afterEach(() => vi.unstubAllGlobals());

const AS_OF = Date.UTC(2026, 10, 20, 17, 5) / 1000;

const inj = (over: Partial<CardInjuries> = {}): CardInjuries => ({
  as_of: AS_OF, stale: false, source: "ESPN (unofficial)", note: "Display only, not in the model.",
  away_team: "CIN", home_team: "WAS",
  away: [
    { player: "Example QB", short: "E. QB", pos: "QB", status: "Out", note: "out", date: null, injury: "Ankle" },
    { player: "Example WR", short: "E. WR", pos: "WR", status: "Questionable", note: "limited", date: null, injury: null },
  ],
  home: [],
  ...over,
});

const live = (over: Partial<CardLive> = {}): CardLive => ({
  state: "in", completed: false, detail: "Q3 4:12", away_score: 17, home_score: 21,
  as_of: AS_OF, stale: false, source: "ESPN (unofficial)", ...over,
});

const renderCards = async (cards: BoardCard[]) => {
  stubFetch({ "/api/board": [200, board(cards)] });
  const view = render(<MemoryRouter initialEntries={["/board"]}><Board /></MemoryRouter>);
  await screen.findAllByText("Bengals at Commanders");
  return view;
};

describe("Trade Board ESPN injuries + live chip", () => {
  it("shows an INJURIES line per side with source, as-of and the not-in-model note", async () => {
    await renderCards([card({ injuries: inj() })]);
    const block = screen.getByRole("region", { name: "Injuries" });
    const b = within(block);
    expect(b.getByText("INJURIES")).toBeInTheDocument();
    expect(b.getByText(/ESPN \(unofficial\) as of/)).toHaveTextContent(/as of Nov 20 \d\d:\d\d/);
    expect(b.getByText("display only, not in the model")).toBeInTheDocument();
    expect(b.getByText("Bengals:").parentElement).toHaveTextContent("Bengals: Out — E. QB (QB); Questionable — E. WR (WR)");
    expect(b.getByText("Commanders:").parentElement).toHaveTextContent("Commanders: none listed by ESPN");
    expect(b.queryByText("STALE")).toBeNull();
  });

  it("a side ESPN has no report for reads unknown, never healthy; stale is marked", async () => {
    await renderCards([card({ injuries: inj({ home: null, stale: true }) })]);
    const b = within(screen.getByRole("region", { name: "Injuries" }));
    expect(b.getByText("Commanders:").parentElement).toHaveTextContent("availability unknown, not assumed healthy");
    expect(b.getByText("STALE")).toBeInTheDocument();
  });

  it("live chip: LIVE with clock and score, FINAL after, nothing extra pre-game", async () => {
    const { container, unmount } = await renderCards([card({ live: live() })]);
    expect(container.querySelector(".live-chip")).toHaveTextContent("LIVE Q3 4:12 17-21");
    expect(container.querySelector(".live-chip")?.getAttribute("title")).toContain("not in the model");
    unmount();
    const post = await renderCards([card({ live: live({ state: "post", completed: true, detail: "Final", away_score: 24, home_score: 20 }) })]);
    expect(post.container.querySelector(".live-chip")).toHaveTextContent("FINAL 24-20");
    post.unmount();
    const pre = await renderCards([card({ live: live({ state: "pre", away_score: null, home_score: null, detail: "12/13 - 1:00 PM EST" }) })]);
    expect(pre.container.querySelector(".live-chip")).toBeNull();
    expect(pre.container.querySelector(".tr-kick")).not.toHaveTextContent("—");
    pre.unmount();
    const stale = await renderCards([card({ live: live({ stale: true }) })]);
    expect(stale.container.querySelector(".live-chip")).toHaveTextContent("STALE");
  });

  it("cards without the fields render exactly as before", async () => {
    const plain = await renderCards([card()]);
    const before = plain.container.innerHTML;
    expect(screen.queryByRole("region", { name: "Injuries" })).toBeNull();
    expect(plain.container.querySelector(".live-chip")).toBeNull();
    plain.unmount();
    const explicit = await renderCards([card({ injuries: undefined, live: undefined })]);
    expect(explicit.container.innerHTML).toBe(before);
  });

  it("the demo board carries example injuries + live fields with generic names", () => {
    const cards = (demoBoard as unknown as BoardResponse).cards;
    const withInj = cards.filter((c) => c.injuries);
    expect(withInj.length).toBeGreaterThan(0);
    expect(cards.some((c) => c.live)).toBe(true);
    for (const c of withInj) {
      for (const p of [...(c.injuries!.away ?? []), ...(c.injuries!.home ?? [])]) expect(p.player).toMatch(/^Example /);
    }
  });
});
