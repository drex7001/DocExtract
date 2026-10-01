import { CircleAlert, CircleCheck, Loader2 } from "lucide-react";

import type { TemplateCompileResult, TemplateProblem } from "@/api/client";

/** The live check of the definition being edited: problems with where they are, or that all is well. */
export function ProblemsSummary({
  result,
  checking,
}: {
  result: TemplateCompileResult | undefined;
  checking: boolean;
}) {
  if (!result) {
    return checking ? (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 aria-hidden className="size-4 animate-spin" />
        Checking…
      </p>
    ) : null;
  }
  if (result.valid) {
    return (
      <p
        className="flex items-center gap-2 text-sm text-emerald-700 dark:text-emerald-400"
        aria-live="polite"
      >
        <CircleCheck aria-hidden className="size-4" />
        Valid · {result.field_count} {result.field_count === 1 ? "field" : "fields"}
        {checking && <Loader2 aria-hidden className="size-3 animate-spin text-muted-foreground" />}
      </p>
    );
  }
  return (
    <div
      role="alert"
      className="rounded-md border border-destructive/30 bg-destructive/5 p-3 text-sm"
      aria-label="Template problems"
    >
      <p className="flex items-center gap-2 font-medium text-destructive">
        <CircleAlert aria-hidden className="size-4" />
        {result.problems.length} {result.problems.length === 1 ? "problem" : "problems"} — fix
        {result.problems.length === 1 ? " it" : " them"} to save or publish
      </p>
      <ProblemList problems={result.problems} />
    </div>
  );
}

function ProblemList({ problems }: { problems: TemplateProblem[] }) {
  return (
    <ul className="mt-1 list-disc pl-5">
      {problems.map((problem, index) => (
        <li key={`${problem.path}-${index}`}>
          {problem.path && <code className="text-xs">{problem.path}</code>}
          {problem.path && ": "}
          {problem.message}
        </li>
      ))}
    </ul>
  );
}

/** The portable JSON Schema (§10.2) the models receive, compiled by the server from the current edit. */
export function SchemaPreview({ result }: { result: TemplateCompileResult | undefined }) {
  if (!result) {
    return <p className="text-sm text-muted-foreground">Compiling…</p>;
  }
  if (!result.valid || !result.schema) {
    return (
      <p className="text-sm text-muted-foreground">
        The schema appears once the template is valid.
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-2">
      <p className="text-sm text-muted-foreground">
        Every field is nullable: a value that isn't on the document comes back as null, and required
        fields that are null are flagged <code>missing_required</code> rather than invented.
        Formats, patterns and amounts are checked by the rules afterwards. Provider-specific
        dialects are derived from this schema.
      </p>
      <pre
        aria-label="Portable schema"
        className="max-h-[32rem] overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs"
      >
        {JSON.stringify(result.schema, null, 2)}
      </pre>
    </div>
  );
}
