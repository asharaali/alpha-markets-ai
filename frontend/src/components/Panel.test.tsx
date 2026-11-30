import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Panel } from "./Panel";

describe("Panel", () => {
  it("shows only HH:MM for an as-of from today", () => {
    const now = new Date();
    const asOf = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 0, 5).getTime() / 1000;
    render(<Panel title="T" source="s" status="LIVE" asOf={asOf}>body</Panel>);
    expect(screen.getByRole("time")).toHaveTextContent(/^00:05$/);
  });

  it("shows title, source, status chip and as-of date and time", () => {
    const asOf = new Date(2026, 10, 23, 14, 5).getTime() / 1000;
    render(<Panel title="NFL Slate" source="nflverse" status="STALE" asOf={asOf}>body</Panel>);
    expect(screen.getByText("NFL Slate")).toBeInTheDocument();
    expect(screen.getByText("nflverse")).toBeInTheDocument();
    expect(screen.getByText("STALE")).toBeInTheDocument();
    expect(screen.getByText("Nov 23 14:05")).toBeInTheDocument();
    expect(screen.getByText("body")).toBeInTheDocument();
  });

  it("shows the error message instead of the body on ERROR", () => {
    render(<Panel title="Jobs" source="api" status="ERROR" asOf={null} error="timed out">body</Panel>);
    expect(screen.getByText("timed out")).toBeInTheDocument();
    expect(screen.queryByText("body")).not.toBeInTheDocument();
  });
});
