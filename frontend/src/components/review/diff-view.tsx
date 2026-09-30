import { useState } from "react";

import type { ResultOut } from "@/api/client";
import { type DataObject, flatten } from "@/lib/data";
import { cn } from "@/lib/utils";

interface Column {
  label: string;
  values: Map<string, string>;
}

/** Raw model output vs validated result vs saved correction vs unsaved edits, per field (Appendix D). */
export function DiffView({
  history,
  run,
  draft,
  dirty,
}: {
  history: ResultOut[];
  run: number;
  draft: DataObject;
  dirty: boolean;
}) {
  const [showAll, setShowAll] = useState(false);
  const ofRun = history.filter((result) => result.run === run);
  const latest = (kind: ResultOut["kind"]) => ofRun.find((result) => result.kind === kind); // newest first
  const columns: Column[] = [];
  for (const [kind, label] of [
    ["raw", "Model output"],
    ["validated", "Validated"],
    ["corrected", "Corrected"],
  ] as const) {
    const result = latest(kind);
    if (result?.data) {
      columns.push({ label, values: flatten(result.data) });
    }
  }
  if (dirty) {
    columns.push({ label: "Unsaved edits", values: flatten(draft) });
  }
  if (columns.length === 0) {
    return <p className="text-sm text-muted-foreground">No results in this run yet.</p>;
  }
  const paths = [...new Set(columns.flatMap((column) => [...column.values.keys()]))];
  const changed = (path: string) =>
    new Set(columns.map((column) => column.values.get(path) ?? "null")).size > 1;
  const shown = showAll ? paths : paths.filter(changed);

  return (
    <div className="flex flex-col gap-2">
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={showAll}
          onChange={() => {
            setShowAll((value) => !value);
          }}
        />
        Show unchanged fields
      </label>
      {shown.length === 0 ? (
        <p className="text-sm text-muted-foreground">No differences between the versions.</p>
      ) : (
        <div className="overflow-x-auto rounded-md border">
          <table className="w-full text-sm">
            <thead className="bg-muted/50 text-left text-xs text-muted-foreground">
              <tr>
                <th className="px-2 py-1.5 font-medium">Field</th>
                {columns.map((column) => (
                  <th key={column.label} className="px-2 py-1.5 font-medium">
                    {column.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {shown.map((path) => (
                <tr key={path} className="border-t">
                  <td className="px-2 py-1.5 font-mono text-xs">{path}</td>
                  {columns.map((column, index) => {
                    const value = column.values.get(path) ?? "null";
                    const previous =
                      index > 0 ? (columns[index - 1]?.values.get(path) ?? "null") : value;
                    return (
                      <td
                        key={column.label}
                        className={cn(
                          "px-2 py-1.5 break-all",
                          value !== previous && "bg-amber-100/70 dark:bg-amber-950/60",
                          value === "null" && "text-muted-foreground",
                        )}
                      >
                        {value}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
