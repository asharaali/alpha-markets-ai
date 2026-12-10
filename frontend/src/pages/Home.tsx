import { GameOfTheDay } from "../panels/GameOfTheDay";
import { JobsHealth } from "../panels/JobsHealth";
import { ModelVsMarket } from "../panels/ModelVsMarket";
import { NflSlate } from "../panels/NflSlate";
import { MacroOutlook } from "../panels/summary/MacroOutlook";
import { PnlSummary } from "../panels/summary/PnlSummary";
import { PoliticalOutlook } from "../panels/summary/PoliticalOutlook";

/** Outlooks first (side by side on wide screens), then sports, then money, then plumbing. */
export function Home() {
  return (
    <div className="grid home-grid">
      <PoliticalOutlook />
      <MacroOutlook />
      <GameOfTheDay />
      <ModelVsMarket />
      <NflSlate />
      <PnlSummary />
      <JobsHealth />
    </div>
  );
}
