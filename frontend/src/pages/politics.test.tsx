import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import fx from "../panels/politics/fixture.json";
import { stubFetch } from "../test-fetch";
import { Politics, type PoliticsBlob } from "./Politics";

afterEach(() => vi.unstubAllGlobals());
const blob = (): PoliticsBlob => ({ ...(fx as unknown as PoliticsBlob), built_at: Date.now() / 1000 });
const page = () => render(<MemoryRouter><Politics /></MemoryRouter>);

describe("Politics page", () => {
  it("maps 2026 races and opens a state's candidates with pre-election odds", async () => {
    stubFetch({ "/api/politics": [200, blob()] });
    page();
    const map = await screen.findByRole("region", { name: "2026 race map" });
    const ne = within(map).getByRole("button", { name: "NE" });
    expect(ne).toHaveClass("p-R");
    expect(within(map).getByRole("button", { name: "WY" })).not.toBeDisabled();
    fireEvent.click(ne);
    expect(within(map).getByText("Dan Osborn")).toBeInTheDocument();
    expect(within(map).getByText("WON")).toBeInTheDocument();
    // Governor view swaps the map; a state with no governor race is disabled.
    fireEvent.click(within(map).getByRole("button", { name: "Governor" }));
    expect(within(map).getByRole("button", { name: "Governor", pressed: true })).toBeInTheDocument();
    expect(within(map).getByRole("button", { name: "MI" })).toHaveClass("p-D");
    expect(within(map).getByRole("button", { name: "WA" })).toBeDisabled();
  });

  it("an upset is outlined on the map and listed in the track record", async () => {
    stubFetch({ "/api/politics": [200, blob()] });
    page();
    const map = await screen.findByRole("region", { name: "2026 race map" });
    expect(within(map).getByRole("button", { name: "MS" })).toHaveClass("upset");
    const rec = screen.getByRole("region", { name: "Market track record · 2026" });
    expect(within(rec).getByText("Scott Colom")).toBeInTheDocument();
    expect(within(rec).getByText("Competitive (fav < 85%)")).toBeInTheDocument();
    expect(within(rec).getByText(/the competitive row is the honest one/)).toBeInTheDocument();
  });

  it("approval is labelled as our average, and a dormant generic ballot is not passed off as current", async () => {
    stubFetch({ "/api/politics": [200, blob()] });
    page();
    const appr = await screen.findByRole("region", { name: "Presidential approval" });
    expect(within(appr).getByText(/approve ·/)).toBeInTheDocument();
    expect(within(appr).getByText(/will not match what the Kalshi market settles on/)).toBeInTheDocument();
    expect(within(appr).getByText(/Line breaks where VoteHub lists no polls/)).toBeInTheDocument();
    const gen = screen.getByRole("region", { name: "Generic ballot" });
    expect(within(gen).getByText(/not today's number/)).toBeInTheDocument();
  });

  it("congress control, 2028 markets and the poll watcher", async () => {
    stubFetch({ "/api/politics": [200, blob()] });
    page();
    const ctl = await screen.findByRole("region", { name: "Control of Congress" });
    expect(within(ctl).getAllByText("Democratic Party")).toHaveLength(2);
    const m = screen.getByRole("region", { name: "2028 markets" });
    expect(within(m).getByText("J.D. Vance")).toBeInTheDocument();
    const w = screen.getByRole("region", { name: "Poll watcher" });
    expect(within(w).getAllByRole("row")).toHaveLength(11);         // header + 10
    fireEvent.click(within(w).getByRole("button", { name: /Show all/ }));
    expect(within(w).getAllByRole("row").length).toBeGreaterThan(11);
  });

  it("a failed source marks only its own panel stale", async () => {
    const b = blob();
    b.errors = { generic: "HTTPStatusError: VoteHub 503" };
    stubFetch({ "/api/politics": [200, b] });
    page();
    const gen = await screen.findByRole("region", { name: "Generic ballot" });
    expect(within(gen).getByText("STALE")).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Presidential approval" })).getByText("LIVE")).toBeInTheDocument();
  });

  it("before the first build it explains instead of erroring", async () => {
    stubFetch({ "/api/politics": [200, { ready: false }] });
    page();
    expect(await screen.findByText(/No politics data yet/)).toBeInTheDocument();
  });
});
