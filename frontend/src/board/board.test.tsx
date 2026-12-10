import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Board } from "../pages/Board";
import { stubFetch } from "../test-fetch";
import { board, card, watching } from "./fixtures";

afterEach(() => vi.unstubAllGlobals());

const renderBoard = (path = "/board") =>
  render(<MemoryRouter initialEntries={[path]}><Board /></MemoryRouter>);

describe("Trade Board", () => {
  it("defaults to All when nothing is proven, so the watching cards show", async () => {
    stubFetch({ "/api/board": [200, board([watching("w1", "Jets at Bills"), watching("w2", "Rams at Seahawks")])] });
    renderBoard();
    expect(await screen.findByText("Jets at Bills")).toBeInTheDocument();
    expect(screen.getByText("Rams at Seahawks")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "All" })).toHaveClass("on");
    expect(screen.getByRole("button", { name: "Proven" })).not.toHaveClass("on");
    expect(screen.queryByText(/No proven trades right now/)).not.toBeInTheDocument();
  });

  it("defaults to Proven once at least one pick is proven", async () => {
    stubFetch({ "/api/board": [200, board([card(), watching("w1", "Jets at Bills")])] });
    renderBoard();
    expect(await screen.findByText("Bengals at Commanders")).toBeInTheDocument();
    expect(screen.queryByText("Jets at Bills")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Proven" })).toHaveClass("on");
  });

  it("respects the user's toggle: Proven with 0 proven shows the empty state, and a refresh does not override it", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const { calls } = stubFetch({ "/api/board": [200, board([watching("w1", "Jets at Bills"), watching("w2", "Rams at Seahawks")])] });
      const user = userEvent.setup({ advanceTimers: (ms) => vi.advanceTimersByTime(ms) });
      renderBoard();
      await screen.findByText("Jets at Bills");
      await user.click(screen.getByRole("button", { name: "Proven" }));
      expect(screen.getByText("No proven trades right now. 2 ideas are being watched.")).toBeInTheDocument();
      expect(screen.queryByText("Jets at Bills")).not.toBeInTheDocument();
      // A background refresh (refreshSec 300) must keep the user's choice.
      const before = calls.filter((c) => c === "/api/board").length;
      await act(async () => { await vi.advanceTimersByTimeAsync(301_000); });
      await waitFor(() => expect(calls.filter((c) => c === "/api/board").length).toBeGreaterThan(before));
      expect(screen.getByText("No proven trades right now. 2 ideas are being watched.")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Proven" })).toHaveClass("on");
      await user.click(screen.getByRole("button", { name: "Show all" }));
      expect(screen.getByText("Jets at Bills")).toBeInTheDocument();
      expect(screen.getAllByText(/WATCHING/).length).toBeGreaterThan(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("respects the user's toggle to All when picks are proven", async () => {
    stubFetch({ "/api/board": [200, board([card(), watching("w1", "Jets at Bills")])] });
    renderBoard();
    await screen.findByText("Bengals at Commanders");
    await userEvent.click(screen.getByRole("button", { name: "All" }));
    expect(screen.getByText("Jets at Bills")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Proven" }));
    expect(screen.queryByText("Jets at Bills")).not.toBeInTheDocument();
  });

  it("shows the calibrated hit next to price and edge, with the raw estimate on hover", async () => {
    stubFetch({ "/api/board": [200, board([card()])] });
    renderBoard();
    const hit = await screen.findByText("31%");
    expect(hit.closest("[title]")).toHaveAttribute("title", "Model's raw estimate: 40%. Shown: what calls like this have actually hit.");
    expect(screen.getByText("25¢")).toBeInTheDocument();
    expect(screen.getByText("+4.6¢")).toBeInTheDocument();
    expect(screen.getByText("QB injury not priced · line moved 2 pts our way")).toBeInTheDocument();
  });

  it("shows the stake with its contracts and the cap that bound it, or why a proven card has none", async () => {
    stubFetch({ "/api/board": [200, board([card(), card({ id: "c2", ticker: "KX-2", matchup: "Jets at Bills", stake: 0, contracts: 0,
      capped_by: null, sizing_note: "Kelly at the calibrated hit % says not to bet this." })])] });
    renderBoard();
    expect(await screen.findByText(/stake \$25\.00 \(100 contracts\) · per-trade cap/)).toBeInTheDocument();
    expect(screen.getByText(/no stake: Kelly at the calibrated hit % says not to bet this\./)).toBeInTheDocument();
  });

  it("hosted: TRADE opens the venue and offers to log the trade in the journal", async () => {
    const open = vi.fn();
    vi.stubGlobal("open", open);
    const { fn } = stubFetch({ "/api/board": [200, board([card()])], "POST /api/journal": [200, { id: "j1" }] });
    renderBoard();
    await userEvent.click(await screen.findByRole("button", { name: "TRADE" }));
    expect(open).toHaveBeenCalledWith("https://kalshi.com/markets/kxnflgame", "_blank", "noopener");
    await userEvent.click(screen.getByRole("button", { name: "Log trade" }));
    await waitFor(() => {
      const post = fn.mock.calls.find(([url, init]) => url === "/api/journal" && init?.method === "POST");
      expect(post).toBeTruthy();
      expect(JSON.parse(post![1]!.body as string)).toMatchObject({ price: 0.25, card: { id: "c1" } });
    });
  });

  it("in-app: confirm stays disabled until the live preflight passes", async () => {
    let release: () => void = () => {};
    const held = new Promise<void>((r) => { release = r; });
    const inApp = board([card({ trade: { url: "x", in_app: true } })]);
    const fn = vi.fn(async (url: string) => {
      if (url === "/api/orders/preflight") {
        await held;
        return new Response(JSON.stringify({ ok: true, cost: 0.25, contracts: 10, estimated_fee: 0.18, ev_after_fees: 0.4, message: "" }));
      }
      return new Response(JSON.stringify(inApp));
    });
    vi.stubGlobal("fetch", fn);
    renderBoard();
    await userEvent.click(await screen.findByRole("button", { name: "TRADE" }));
    const confirm = screen.getByRole("button", { name: /confirm/i });
    expect(confirm).toBeDisabled();
    release();
    await waitFor(() => expect(confirm).toBeEnabled());
  });

  it("marks an old analysis STALE and shows its warnings", async () => {
    const warning = "Showing the last successful analysis — the live refresh failed.";
    stubFetch({ "/api/board": [200, { ...board([card()]), built_at: Date.now() / 1000 - 3600, warnings: [warning] }] });
    renderBoard();
    expect(await screen.findByText(warning)).toBeInTheDocument();
    expect(screen.getByText("STALE")).toBeInTheDocument();
    expect(screen.queryByText("LIVE")).not.toBeInTheDocument();
  });

  it("filters by the team abbreviation in ?q= from search", async () => {
    stubFetch({ "/api/board": [200, board([card(), card({ id: "c2", ticker: "KX-2", matchup: "Jets at Bills", selection: "Jets", game_id: "2026_11_NYJ_BUF" })])] });
    renderBoard("/board?q=CIN");
    expect(await screen.findByText("Bengals at Commanders")).toBeInTheDocument();
    expect(screen.queryByText("Jets at Bills")).not.toBeInTheDocument();
  });
});
