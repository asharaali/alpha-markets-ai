import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import fx from "../panels/politics/fixture.json";
import { fecStatus, money, type FecSection } from "../panels/politics/Fundraising";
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

  const cand = (name: string, party: string, receipts: number, inc = false) => ({ name, party, incumbent: inc, receipts,
    disbursements: receipts * 0.9, cash_on_hand: receipts * 0.1, coverage_end_date: "2026-11-23", fec_id: name });
  const fecSection = (over: Partial<FecSection> = {}): FecSection => ({
    status: "ok", message: null, source: "FEC (official filings, may lag)", cycle: 2026, fetched_at: Date.now() / 1000,
    completed_at: Date.now() / 1000, stale: false,
    races: [
      { key: "S-NE", office: "S", state: "NE", district: null, label: "NE Senate", total_receipts: 41_500_000, coverage_end_date: "2026-11-23",
        candidates: [cand("Sample Senator", "REP", 25_000_000, true), cand("Sample Challenger", "IND", 16_500_000)] },
      ...Array.from({ length: 11 }, (_, i) => ({ key: `H-AK-${i}`, office: "H" as const, state: "AK", district: String(i).padStart(2, "0"),
        label: `AK-${i}`, total_receipts: 1_000_000 + i * 1000, coverage_end_date: "2026-11-23",
        candidates: [cand(`House Example ${i}`, "DEM", 1_000_000 + i * 1000)] })),
    ], ...over });
  const withFec = (fec?: FecSection) => { const b = blob(); b.sections = { ...b.sections, fec }; return b; };

  it("FEC panel: top races by money, $1.2M formatting, expandable candidates", async () => {
    stubFetch({ "/api/politics": [200, withFec(fecSection())] });
    page();
    const p = await screen.findByRole("region", { name: "Fundraising (FEC)" });
    expect(within(p).getByText("LIVE")).toBeInTheDocument();
    expect(within(p).getAllByRole("row")).toHaveLength(11);               // header + top 10 of 12
    const ne = within(p).getByRole("button", { name: /NE Senate/ });
    expect(within(p).getByText("$41.5M")).toBeInTheDocument();
    fireEvent.click(ne);
    expect(within(p).getByText("Sample Challenger")).toBeInTheDocument();
    expect(within(p).getByText("$16.5M")).toBeInTheDocument();            // raised
    expect(within(p).getByText("$1.6M")).toBeInTheDocument();             // cash on hand
    expect(within(p).getByText("FEC (official filings, may lag)")).toBeInTheDocument();
    expect(within(p).getByText(/As of coverage end dates/)).toBeInTheDocument();
  });

  it("FEC panel follows a Senate state picked on the map", async () => {
    stubFetch({ "/api/politics": [200, withFec(fecSection())] });
    page();
    const map = await screen.findByRole("region", { name: "2026 race map" });
    fireEvent.click(within(map).getByRole("button", { name: "NE" }));
    const p = screen.getByRole("region", { name: "Fundraising (FEC)" });
    expect(within(p).getByText(/NE Senate · selected on the map/)).toBeInTheDocument();
    expect(within(p).getByText("Sample Senator")).toBeInTheDocument();
  });

  it("FEC panel: key not set reads OFF, not broken", async () => {
    stubFetch({ "/api/politics": [200, withFec(fecSection({ status: "key_missing", message: "FEC_API_KEY not set", races: [] }))] });
    page();
    const p = await screen.findByRole("region", { name: "Fundraising (FEC)" });
    expect(within(p).getByText("OFF")).toBeInTheDocument();
    expect(within(p).getByText("FEC key not set")).toBeInTheDocument();
    expect(within(p).getByText(/switched off on this server, not broken/)).toBeInTheDocument();
  });

  it("FEC panel: older than 3 days or a failed refresh is STALE", async () => {
    stubFetch({ "/api/politics": [200, withFec(fecSection({ fetched_at: Date.now() / 1000 - 4 * 86400 }))] });
    page();
    const p = await screen.findByRole("region", { name: "Fundraising (FEC)" });
    expect(within(p).getByText("STALE")).toBeInTheDocument();
    expect(fecStatus(fecSection({ stale: true, status: "rate_limited" }), "LIVE")).toBe("STALE");
    expect(fecStatus(fecSection(), "LIVE")).toBe("LIVE");
  });

  it("page still renders with no fec section; the panel says unavailable", async () => {
    stubFetch({ "/api/politics": [200, blob()] });
    page();
    const p = await screen.findByRole("region", { name: "Fundraising (FEC)" });
    expect(within(p).getByText(/FEC fundraising unavailable/)).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Control of Congress" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "2026 race map" })).toBeInTheDocument();
  });

  it("money formatting", () => {
    expect(money(1_234_567)).toBe("$1.2M");
    expect(money(2_500_000_000)).toBe("$2.5B");
    expect(money(133_267.15)).toBe("$133K");
    expect(money(4_500)).toBe("$4.5K");
    expect(money(512.4)).toBe("$512");
    expect(money(null)).toBe("—");
  });

  it("before the first build it explains instead of erroring", async () => {
    stubFetch({ "/api/politics": [200, { ready: false }] });
    page();
    expect(await screen.findByText(/No politics data yet/)).toBeInTheDocument();
  });
});
