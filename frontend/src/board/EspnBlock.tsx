import { stamp } from "../components/Panel";
import type { CardInjuries, CardLive, InjuredPlayer } from "./types";

export const ESPN_NOTE = "display only, not in the model";
const PER_SIDE = 8;

/** "Bengals at Commanders" -> ["Bengals", "Commanders"]; falls back to the team codes. */
function sideNames(matchup: string, inj: CardInjuries): [string, string] {
  const parts = matchup.split(" at ");
  return parts.length === 2 ? [parts[0], parts[1]] : [inj.away_team, inj.home_team];
}

/** "Out — J. Doe (QB), A. Roe (WR); Questionable — B. Poe (S)", status groups in feed order (most severe first). */
function sideText(list: InjuredPlayer[] | null): string {
  if (list === null) return "no ESPN report (availability unknown, not assumed healthy)";
  if (list.length === 0) return "none listed by ESPN";
  const shown = list.slice(0, PER_SIDE);
  const groups = new Map<string, string[]>();
  for (const p of shown) {
    const name = p.pos ? `${p.short} (${p.pos})` : p.short;
    groups.set(p.status, [...(groups.get(p.status) ?? []), name]);
  }
  const text = [...groups].map(([status, names]) => `${status} — ${names.join(", ")}`).join("; ");
  return list.length > PER_SIDE ? `${text}; +${list.length - PER_SIDE} more` : text;
}

function sideTitle(list: InjuredPlayer[] | null): string | undefined {
  if (!list || list.length === 0) return undefined;
  return list.map((p) => `${p.player} (${p.pos || "?"}) ${p.status}${p.note ? `: ${p.note}` : ""}`).join("\n");
}

export function InjuriesBlock({ inj, matchup }: { inj: CardInjuries; matchup: string }) {
  const [away, home] = sideNames(matchup, inj);
  return (
    <section className={`inj${inj.stale ? " inj-is-stale" : ""}`} aria-label="Injuries">
      <p className="inj-head">
        <em>INJURIES</em>
        <span className="inj-src">{inj.source} as of <time>{stamp(inj.as_of)}</time></span>
        {inj.stale && <span className="inj-stale">STALE</span>}
        <span className="inj-note" title="ESPN's injury list is shown for context. It does not change the hit %, edge or stake.">{ESPN_NOTE}</span>
      </p>
      <p className="inj-side" title={sideTitle(inj.away)}><b>{away}:</b> {sideText(inj.away)}</p>
      <p className="inj-side" title={sideTitle(inj.home)}><b>{home}:</b> {sideText(inj.home)}</p>
    </section>
  );
}

/** Row chip: "LIVE Q3 4:12 17-21" / "FINAL 24-20" (away-home, in matchup order). Nothing pre-game: the kickoff cell covers it. */
export function LiveChip({ live }: { live: CardLive }) {
  if (live.state === "pre") return null;
  const score = live.away_score != null && live.home_score != null ? ` ${live.away_score}-${live.home_score}` : "";
  const label = live.state === "in" ? `LIVE ${live.detail}${score}` : `${(live.detail || "Final").toUpperCase()}${score}`;
  const title = `${live.source ?? "ESPN (unofficial)"} as of ${stamp(live.as_of)} · away-home · ${ESPN_NOTE}`;
  return (
    <span className={`live-chip live-${live.state}${live.stale ? " live-stale" : ""}`} title={title}>
      {label}{live.stale && " · STALE"}
    </span>
  );
}
