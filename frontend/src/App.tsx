import type { ReactElement } from "react";
import { Route, Routes } from "react-router";
import { SessionProvider, useSession } from "./auth";
import { isDemo } from "./lib/api";
import { ComingSoon } from "./pages/ComingSoon";
import { Board } from "./pages/Board";
import { Home } from "./pages/Home";
import { Macro } from "./pages/Macro";
import { Picks } from "./pages/Picks";
import { Pnl } from "./pages/Pnl";
import { Markets } from "./pages/Markets";
import { Research } from "./pages/Research";
import { Sports } from "./pages/Sports";
import { Politics } from "./pages/Politics";
import { SECTIONS } from "./sections";
import { DemoBanner } from "./shell/DemoBanner";
import { LoginScreen } from "./shell/LoginScreen";
import { FeedsContext, useShellFeeds } from "./shell/feeds";
import { StatusStrip } from "./shell/StatusStrip";
import { Ticker } from "./shell/Ticker";
import { TopBar } from "./shell/TopBar";

const BUILT: Record<string, ReactElement> = { picks: <Picks />, board: <Board />, markets: <Markets />, macro: <Macro />, pnl: <Pnl />, research: <Research />, sports: <Sports />, politics: <Politics /> };

function Terminal() {
  const { user, loading } = useSession();
  const demo = isDemo();
  const base = demo ? "/demo" : "";
  if (loading) return <div className="boot mono">ALPHA MARKETS TERMINAL</div>;
  if (!user) return <LoginScreen />;
  return <Shell demo={demo} base={base} />;
}

/** Mounted only once signed in (or in demo), so the shell feeds never fire from the login screen. */
function Shell({ demo, base }: { demo: boolean; base: string }) {
  const feeds = useShellFeeds();
  return (
    <FeedsContext.Provider value={feeds}>
      <div className="terminal">
        {demo && <DemoBanner />}
        <TopBar base={base} />
        <Ticker />
        <main className="content">
          <Routes>
            {SECTIONS.map((s) => (
              <Route key={s.path} path={`${base}/${s.path}`}
                element={s.module === null ? (BUILT[s.path] ?? <Home />) : <ComingSoon section={s} />} />
            ))}
            <Route path="*" element={<Home />} />
          </Routes>
        </main>
        <StatusStrip />
      </div>
    </FeedsContext.Provider>
  );
}

export function App() {
  return <SessionProvider><Terminal /></SessionProvider>;
}
