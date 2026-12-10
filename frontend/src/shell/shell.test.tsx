import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { SLATE, stubFetch } from "../test-fetch";
import { rollUp } from "./feeds";

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); window.history.pushState({}, "", "/"); });

const now = Math.floor(Date.now() / 1000);
const MACRO = { ready: true, built_at: now - 60, sections: { markets: { fallback: [], quotes: [
  { symbol: "SPY", label: "S&P 500", price: 601.25, prev_close: 600, change_pct: 0.21, as_of: now, market_open: true, kind: "quote", source: "x" },
  { symbol: "TLT", label: "20y", price: 88.1, prev_close: 89, change_pct: -1.01, as_of: now, market_open: true, kind: "quote", source: "x" },
] } } };
const POLITICS = { ready: true, built_at: now - 120, sections: { markets: {
  control_house: { settled: true, rows: [{ label: "Democrats", prob: 1 }, { label: "Republicans", prob: 0 }] },
  control_senate: { settled: false, rows: [{ label: "Democrats", prob: 0.38 }, { label: "Republicans", prob: 0.62 }] },
} } };
const FRESH_SLATE = { ...SLATE, built_at: now - 30 };

const renderShell = (path = "/sports") => {
  window.history.pushState({}, "", path);
  return render(<MemoryRouter initialEntries={[path]}><App /></MemoryRouter>);
};

describe("multi-market ticker", () => {
  it("groups NFL, MACRO and POLITICS items under market tags", async () => {
    stubFetch({ "/api/me": [200, { user: "ashar" }], "/api/slate": [200, FRESH_SLATE], "/api/macro": [200, MACRO], "/api/politics": [200, POLITICS] });
    renderShell();
    const ticker = await screen.findByLabelText("Ticker");
    expect(await within(ticker).findByText("POLITICS")).toBeInTheDocument();
    expect(within(ticker).getByText("NFL")).toBeInTheDocument();
    expect(within(ticker).getByText("MACRO")).toBeInTheDocument();
    expect(ticker).toHaveTextContent("NFL WK 11");
    expect(ticker).toHaveTextContent("IND 3 @ HOU 26");
    expect(ticker).toHaveTextContent("SPY 601.25 +0.21%");
    expect(ticker).toHaveTextContent("TLT 88.1 -1.01%");
    expect(ticker).toHaveTextContent("HOUSE Democrats WON");
    expect(ticker).toHaveTextContent("SENATE Republicans 62%");
  });

  it("omits a group whose endpoint fails and keeps the rest", async () => {
    stubFetch({ "/api/me": [200, { user: "ashar" }], "/api/slate": [200, FRESH_SLATE], "/api/macro": [500, { message: "boom" }], "/api/politics": [200, { ready: false }] });
    renderShell();
    const ticker = await screen.findByLabelText("Ticker");
    expect(await within(ticker).findByText("IND 3 @ HOU 26", { exact: false })).toBeInTheDocument();
    expect(within(ticker).queryByText("MACRO")).toBeNull();
    expect(within(ticker).queryByText("POLITICS")).toBeNull();
  });
});

describe("status strip", () => {
  it("reads LIVE only when every feed is fresh, with the newest as-of and the session", async () => {
    stubFetch({ "/api/me": [200, { user: "ashar" }], "/api/slate": [200, FRESH_SLATE], "/api/macro": [200, MACRO], "/api/politics": [200, POLITICS] });
    renderShell();
    const strip = await screen.findByRole("status", { name: "Terminal status" });
    expect(await within(strip).findByText("LIVE", { selector: ".chip" })).toBeInTheDocument();
    expect(strip).toHaveTextContent("SIGNED IN · ashar");
    const time = strip.querySelector(".status-asof time");
    expect(time?.getAttribute("dateTime")).toBe(new Date((now - 30) * 1000).toISOString());
  });

  it("does not claim LIVE when a feed fails", async () => {
    stubFetch({ "/api/me": [200, { user: "ashar" }], "/api/slate": [200, FRESH_SLATE], "/api/macro": [500, {}], "/api/politics": [200, POLITICS] });
    renderShell();
    const strip = await screen.findByRole("status", { name: "Terminal status" });
    expect(await within(strip).findByText("STALE", { selector: ".chip" })).toBeInTheDocument();
    expect(strip).toHaveTextContent("MACRO ERR");
  });

  it("shows DEMO and a demo session in demo mode", async () => {
    stubFetch({ "/static/terminal/demo/slate.json": [200, SLATE] });
    renderShell("/demo/sports");
    const strip = await screen.findByRole("status", { name: "Terminal status" });
    expect(await within(strip).findByText("DEMO", { selector: ".chip" })).toBeInTheDocument();
    expect(strip).toHaveTextContent("DEMO SESSION");
  });
});

describe("rollUp", () => {
  it("is honest about mixed and failed feeds", () => {
    expect(rollUp(["LIVE", "LIVE", "LIVE"])).toBe("LIVE");
    expect(rollUp(["LIVE", "STALE", "LIVE"])).toBe("STALE");
    expect(rollUp(["LIVE", "ERROR", "LIVE"])).toBe("STALE");
    expect(rollUp(["ERROR", "ERROR", "ERROR"])).toBe("ERROR");
    expect(rollUp(["LOADING", "LOADING", "LOADING"])).toBe("LOADING");
    expect(rollUp(["DEMO", "ERROR", "DEMO"])).toBe("DEMO");
  });
});
