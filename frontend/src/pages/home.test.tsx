import { act, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import live from "../panels/macro/fixture.json";
import { SLATE, stubFetch } from "../test-fetch";

afterEach(() => { vi.unstubAllGlobals(); window.history.pushState({}, "", "/"); });

const now = () => Math.floor(Date.now() / 1000);
const avg = (a: number, b: number) => ({ date: "2026-12-01", a, b, net: +(a - b).toFixed(1), pollsters: 9 });
const summary = (cur: ReturnType<typeof avg> | null, final: ReturnType<typeof avg> | null = null) => ({
  current: cur, final, dormant: cur == null, change_30d: null, series: [], last_poll: null, n_polls: 0, window_days: 30, gaps: [], source: "VoteHub" });
const politics = (generic: ReturnType<typeof summary>) => ({
  ready: true, built_at: now() - 60, sections: {
    approval: summary(avg(42.3, 54.1)), generic,
    markets: {
      control_house: { settled: true, rows: [{ label: "Democrats", prob: 1 }, { label: "Republicans", prob: 0 }] },
      control_senate: { settled: false, rows: [{ label: "Democrats", prob: 0.38 }, { label: "Republicans", prob: 0.62 }] },
    },
    races: { cycle: 2026, total: 503, settled: 470, series_known: 503, pending: 33, map: { senate: {}, governor: {} }, house: [], record: {} },
  } });
const PNL = { ready: true, received_at: now(), history: [], venues: [],
  totals: { equity: 51500.5, day_pnl: -7.5, venues_counted: ["kalshi", "public"], venues_missing: ["topstep"] } };

const renderAt = (path: string) => {
  window.history.pushState({}, "", path);
  return render(<MemoryRouter initialEntries={[path]}><App /></MemoryRouter>);
};
const live$ = (extra: Record<string, [number, unknown]> = {}) => stubFetch({
  "/api/me": [200, { user: "ashar" }], "/api/slate": [200, { ...SLATE, built_at: now() }],
  "/api/macro": [200, { ...live, built_at: now() }], "/api/politics": [200, politics(summary(avg(47.0, 44.5)))],
  "/api/pnl": [200, PNL], ...extra,
});
const rowValue = (panel: HTMLElement, label: string) =>
  within(panel).getByText(label, { selector: "dt" }).nextElementSibling as HTMLElement;

describe("Home order", () => {
  it("puts the outlooks first, then the game, model vs market, slate, P&L and jobs", async () => {
    live$();
    renderAt("/");
    await screen.findByRole("region", { name: "Political outlook" });
    const titles = [...document.querySelectorAll(".home-grid > .panel")].map((p) => p.getAttribute("aria-label"));
    expect(titles.slice(0, 2)).toEqual(["Political outlook", "Macro outlook"]);
    expect(titles[2]).toBe("Game of the day");
    expect(titles[3]).toBe("Model vs market");
    expect(titles[4]).toMatch(/^NFL/);
    expect(titles.slice(5)).toEqual(["P&L summary", "Background jobs"]);
  });

  it("reuses the shell feeds: one /macro and one /politics request for ticker, strip and Home", async () => {
    const { calls } = live$();
    renderAt("/");
    await screen.findByText("Hike 25bp", { selector: "dt" });
    expect(calls.filter((c) => c === "/api/macro")).toHaveLength(1);
    expect(calls.filter((c) => c === "/api/politics")).toHaveLength(1);
  });
});

describe("Political outlook", () => {
  it("shows approval, generic ballot, chamber control and race counts", async () => {
    live$();
    renderAt("/");
    const p = await screen.findByRole("region", { name: "Political outlook" });
    await within(p).findByText("Approve", { selector: "dt" });
    expect(rowValue(p, "Approve")).toHaveTextContent("42.3%");
    expect(rowValue(p, "Disapprove")).toHaveTextContent("54.1%");
    expect(rowValue(p, "Net")).toHaveTextContent("−11.8");
    expect(rowValue(p, "Generic ballot")).toHaveTextContent("D+2.5");
    expect(rowValue(p, "House control")).toHaveTextContent("Democrats SETTLED");
    expect(rowValue(p, "Senate control")).toHaveTextContent("Republicans 62%");
    expect(rowValue(p, "Tracked")).toHaveTextContent("503");
    expect(rowValue(p, "Settled")).toHaveTextContent("470");
    expect(rowValue(p, "Pending")).toHaveTextContent("33");
    expect(within(p).getByText("LIVE", { selector: ".chip" })).toBeInTheDocument();
    expect(within(p).getByRole("link", { name: /All politics/ })).toHaveAttribute("href", "/politics");
    expect(p.querySelector(".panel-foot time")).not.toBeNull();
  });

  it("handles a null generic ballot without breaking the rest", async () => {
    live$({ "/api/politics": [200, politics(summary(null))] });
    renderAt("/");
    const p = await screen.findByRole("region", { name: "Political outlook" });
    await within(p).findByText("Generic ballot", { selector: "dt" });
    expect(rowValue(p, "Generic ballot")).toHaveTextContent("no current average");
    expect(rowValue(p, "Approve")).toHaveTextContent("42.3%");
  });

  it("falls back to the final generic average, labelled as such, when there is no current one", async () => {
    live$({ "/api/politics": [200, politics(summary(null, avg(45, 47)))] });
    renderAt("/");
    const p = await screen.findByRole("region", { name: "Political outlook" });
    const dt = await within(p).findByText(/Generic ballot \(final/, { selector: "dt" });
    expect(dt.nextElementSibling).toHaveTextContent("R+2.0");
  });

  it("errors in its own panel when /politics fails", async () => {
    live$({ "/api/politics": [500, { message: "politics down" }] });
    renderAt("/");
    const p = await screen.findByRole("region", { name: "Political outlook" });
    expect(await within(p).findByText("politics down")).toBeInTheDocument();
    expect(within(p).getByText("ERROR", { selector: ".chip" })).toBeInTheDocument();
  });
});

describe("Macro outlook", () => {
  it("covers quotes, Fed odds, recession, CPI, the 10Y and sentiment", async () => {
    live$();
    renderAt("/");
    const m = await screen.findByRole("region", { name: "Macro outlook" });
    await within(m).findByText("Hike 25bp", { selector: "dt" });
    expect(rowValue(m, "Hike 25bp")).toHaveTextContent("92%");
    expect(rowValue(m, "Hike 50bp+")).toHaveTextContent("4.5%");
    expect(rowValue(m, "Hold")).toHaveTextContent("3.0%");
    expect(rowValue(m, "Recession odds")).toHaveTextContent("2.5%");
    expect(rowValue(m, "CPI YoY")).toHaveTextContent("4.08%");
    expect(rowValue(m, "10-Year")).toHaveTextContent("4.92%");
    expect(rowValue(m, "Crypto Fear & Greed")).toHaveTextContent("11 Extreme Fear");
    const spy = within(m).getByText("SPY", { exact: false, selector: "dt" }).nextElementSibling!;
    expect(spy).toHaveTextContent("722.29 +4.71%");
    const uso = within(m).getByText("USO", { exact: false, selector: "dt" }).nextElementSibling!;
    expect(uso).toHaveTextContent("133.36 −4.49%");
    expect(within(m).getByRole("link", { name: /All macro/ })).toHaveAttribute("href", "/macro");
  });

  it("adds Latest BLS and nowcast rows, labelled by source, next to the FRED rows", async () => {
    live$();
    renderAt("/");
    const m = await screen.findByRole("region", { name: "Macro outlook" });
    await within(m).findByText("Latest BLS · official release");
    expect(rowValue(m, "CPI YoY")).toHaveTextContent("4.08%");                 // the FRED row is kept
    expect(rowValue(m, "BLS CPI YoY · Oct 2026")).toHaveTextContent("—");      // Oct 2025 missing at BLS: no fake YoY
    expect(rowValue(m, "BLS core CPI YoY · Oct 2026")).toHaveTextContent("—");
    expect(rowValue(m, "BLS unemployment · Nov 2026")).toHaveTextContent("4.0%");
    expect(rowValue(m, "BLS payrolls change · Nov 2026")).toHaveTextContent("−6k");
    expect(rowValue(m, "GDPNow Q4 2026")).toHaveTextContent("1.51% q/q ann.");
    expect(rowValue(m, "CPI nowcast m/m · 2026-12")).toHaveTextContent("0.09%");
  });

  it("survives missing BLS and nowcast sections", async () => {
    const { bls: _b, nowcasts: _n, ...rest } = live.sections;
    live$({ "/api/macro": [200, { ...live, built_at: now(), sections: rest, errors: { bls: "BlsError: quota" } }] });
    renderAt("/");
    const m = await screen.findByRole("region", { name: "Macro outlook" });
    await within(m).findByText("BLS unavailable", { selector: "dt" });
    expect(rowValue(m, "GDPNow")).toHaveTextContent("unavailable");
    expect(rowValue(m, "CPI nowcast m/m")).toHaveTextContent("unavailable");
    expect(rowValue(m, "CPI YoY")).toHaveTextContent("4.08%");
    expect(rowValue(m, "Hike 25bp")).toHaveTextContent("92%");
  });

  it("shows LOADING before the first macro refresh has run", async () => {
    live$({ "/api/macro": [200, { ready: false }] });
    renderAt("/");
    const m = await screen.findByRole("region", { name: "Macro outlook" });
    expect(await within(m).findByText("LOADING", { selector: ".chip" })).toBeInTheDocument();
  });
});

describe("P&L summary", () => {
  it("shows equity, today, counted and missing venues", async () => {
    live$();
    renderAt("/");
    const p = await screen.findByRole("region", { name: "P&L summary" });
    await within(p).findByText("Equity", { selector: "dt" });
    expect(rowValue(p, "Equity")).toHaveTextContent("$51,500.50");
    expect(rowValue(p, "Today")).toHaveTextContent("−$7.50");
    expect(rowValue(p, "Counted")).toHaveTextContent("Kalshi, Public");
    expect(rowValue(p, "Missing")).toHaveTextContent("Topstep 50K Combine");
    expect(within(p).getByRole("link", { name: /All P&L/ })).toHaveAttribute("href", "/pnl");
  });

  it("says no snapshot yet before the Mac job has pushed", async () => {
    live$({ "/api/pnl": [200, { ready: false, venues: [], history: [] }] });
    renderAt("/");
    const p = await screen.findByRole("region", { name: "P&L summary" });
    expect(await within(p).findByText(/No snapshot yet/)).toBeInTheDocument();
    expect(within(p).getByText("STALE", { selector: ".chip" })).toBeInTheDocument();
  });

  it("errors in its own panel when /pnl fails", async () => {
    live$({ "/api/pnl": [500, { message: "pnl down" }] });
    renderAt("/");
    const p = await screen.findByRole("region", { name: "P&L summary" });
    expect(await within(p).findByText("pnl down")).toBeInTheDocument();
  });

  it("demo mode never fetches P&L and shows the private notice", async () => {
    const { calls } = stubFetch({
      "/static/terminal/demo/me.json": [200, { user: "demo" }],
      "/static/terminal/demo/slate.json": [200, SLATE],
      "/static/terminal/demo/macro.json": [200, live],
    });
    renderAt("/demo");
    const p = await screen.findByRole("region", { name: "P&L summary" });
    expect(within(p).getByText(/Balances and positions are private, so they are not in the demo/)).toBeInTheDocument();
    expect(within(p).getByText("DEMO", { selector: ".chip" })).toBeInTheDocument();
    expect(within(p).getByRole("link", { name: /All P&L/ })).toHaveAttribute("href", "/demo/pnl");
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    expect(calls.filter((c) => c.includes("pnl"))).toEqual([]);
    expect(calls.filter((c) => c.startsWith("/api/"))).toEqual([]);
  });
});
