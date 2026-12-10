import type { ReactNode } from "react";

export interface SumRow { label: ReactNode; value: ReactNode; tone?: string; key?: string }

/** Dense ruled summary rows: label left, value right, a 1px rule under each row. */
export function SumRows({ rows, heading }: { rows: SumRow[]; heading?: string }) {
  if (rows.length === 0) return null;
  return (
    <>
      {heading && <h3 className="sum-h">{heading}</h3>}
      <dl className="sum-rows">
        {rows.map((r, i) => (
          <div key={r.key ?? (typeof r.label === "string" ? r.label : i)}>
            <dt>{r.label}</dt><dd className={`num ${r.tone ?? ""}`}>{r.value}</dd>
          </div>))}
      </dl>
    </>
  );
}
