import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { FlaskConical, Loader2 } from "lucide-react";
import { useState } from "react";

import {
  api,
  orgHeader,
  type TemplateDefinition,
  type TemplateTestRun,
  unwrap,
} from "@/api/client";
import { FormError } from "@/components/auth-page";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { ChecksPanel } from "@/components/review/checks-panel";
import { DataForm } from "@/components/review/data-form";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { documentsQuery } from "@/hooks/use-documents";
import { useOrg } from "@/hooks/use-org";
import { isTestRunning, templateTestsQuery } from "@/hooks/use-templates";
import { inDefinitionOrder } from "@/lib/data";
import { errorCode, errorMessage } from "@/lib/errors";
import { formatDateTime, plural } from "@/lib/format";
import { cn } from "@/lib/utils";

function SamplePicker({
  selected,
  onSelect,
}: {
  selected: string | null;
  onSelect: (id: string, pages: number) => void;
}) {
  const { slug } = useOrg();
  const [search, setSearch] = useState("");
  const documents = useInfiniteQuery(documentsQuery(slug, { q: search }, "newest", 8));
  const rows = (documents.data?.pages[0]?.data ?? []).filter((row) => !row.purged_at);
  return (
    <div className="flex flex-col gap-2">
      <Input
        type="search"
        aria-label="Search sample documents"
        placeholder="Search documents by file name or values"
        value={search}
        onChange={(event) => {
          setSearch(event.target.value);
        }}
      />
      {documents.data && rows.length === 0 && (
        <p className="text-sm text-muted-foreground">
          No documents found. Upload a sample first (Upload page), then test on it here.
        </p>
      )}
      <ul className="flex flex-col divide-y rounded-md border" aria-label="Sample documents">
        {rows.map((row) => (
          <li key={row.id}>
            <label
              className={cn(
                "flex cursor-pointer items-center gap-3 px-3 py-2 text-sm hover:bg-accent",
                selected === row.id && "bg-accent",
              )}
            >
              <input
                type="radio"
                name="sample"
                checked={selected === row.id}
                onChange={() => {
                  onSelect(row.id, row.pages ?? 1);
                }}
              />
              <span className="min-w-0 flex-1 truncate">{row.file_name ?? row.id}</span>
              <span className="hidden text-xs text-muted-foreground sm:inline">
                {row.template.name ?? row.template.key} · {plural(row.pages ?? 1, "page")}
              </span>
              <StatusBadge status={row.status} />
            </label>
          </li>
        ))}
      </ul>
    </div>
  );
}

function TestResult({ test }: { test: TemplateTestRun }) {
  const { slug } = useOrg();
  const data =
    test.data && test.definition ? inDefinitionOrder(test.definition.fields, test.data) : null;
  return (
    <div className="flex flex-col gap-4" aria-label="Test result">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <StatusBadge status={test.status} />
        <span className="text-muted-foreground">
          on{" "}
          <Link
            to="/o/$slug/documents/$documentId"
            params={{ slug, documentId: test.document.id }}
            className="underline underline-offset-4"
          >
            {test.document.file_name ?? test.document.id}
          </Link>{" "}
          · {formatDateTime(test.created_at)}
          {test.created_by ? ` by ${test.created_by}` : ""}
        </span>
      </div>
      {isTestRunning(test) && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 aria-hidden className="size-4 animate-spin" />
          Extracting with the tested definition…
        </p>
      )}
      {test.error && <FormError message={`${test.error.code}: ${test.error.message}`} />}
      {test.purged && (
        <p className="text-sm text-muted-foreground">
          The result is no longer kept (test results are kept 24 hours, and go with their document).
        </p>
      )}
      {test.provider && (
        <p className="text-xs text-muted-foreground">
          {test.provider} · {test.model}
          {test.fallback_depth ? ` · fallback ${test.fallback_depth}` : ""}
          {test.escalated ? " · escalated" : ""} · {plural(test.billed_pages, "page")} charged
          {test.review_reasons.length > 0 &&
            ` · would need review: ${test.review_reasons.join(", ")}`}
        </p>
      )}
      {test.validation && (
        <ChecksPanel
          validation={test.validation}
          problems={[]}
          onFocus={() => undefined}
          live={false}
        />
      )}
      {data && test.definition && (
        <DataForm
          definition={test.definition}
          data={data}
          onChange={() => undefined}
          problems={new Map()}
          readOnly
        />
      )}
    </div>
  );
}

/** Test on sample (D-035): run what is in the editor — saved or not — on one of the organization's
 * documents. Charged like a re-run; the document itself is not changed. */
export function TestPanel({
  templateKey,
  definition,
  valid,
  canRun,
}: {
  templateKey: string;
  definition: TemplateDefinition;
  valid: boolean;
  canRun: boolean;
}) {
  const { slug } = useOrg();
  const queryClient = useQueryClient();
  const tests = useQuery(templateTestsQuery(slug, templateKey));
  const [sample, setSample] = useState<{ id: string; pages: number } | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [shown, setShown] = useState<string | null>(null);
  const start = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/internal/org/templates/{key}/tests", {
          params: { ...orgHeader(slug), path: { key: templateKey } },
          body: { document: sample?.id ?? "", definition },
        }),
      ),
    onSuccess: (test) => {
      setConfirming(false);
      setShown(test.id);
      queryClient.setQueryData(templateTestsQuery(slug, templateKey).queryKey, (current) => [
        test,
        ...(current ?? []),
      ]);
    },
  });
  const runs = tests.data ?? [];
  const current = runs.find((test) => test.id === shown) ?? runs[0];

  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
      <div className="flex flex-col gap-4">
        {canRun ? (
          <>
            <p className="text-sm text-muted-foreground">
              Runs the definition in the editor — saved or not — on a document of yours. The result
              shows here only; the document, its results and webhooks are untouched.
            </p>
            <SamplePicker
              selected={sample?.id ?? null}
              onSelect={(id, pages) => {
                setSample({ id, pages });
              }}
            />
            <Button
              type="button"
              className="self-start"
              disabled={!sample || !valid || start.isPending}
              onClick={() => {
                setConfirming(true);
              }}
            >
              <FlaskConical aria-hidden />
              Run test
            </Button>
            {!valid && (
              <p className="text-xs text-destructive">Fix the template's problems to run a test.</p>
            )}
          </>
        ) : (
          <p className="text-sm text-muted-foreground">
            Members who build templates can test them on sample documents.
          </p>
        )}
        {runs.length > 0 && (
          <div className="flex flex-col gap-1">
            <h3 className="text-sm font-medium">Recent tests</h3>
            <ul className="flex flex-col divide-y rounded-md border text-sm">
              {runs.map((test) => (
                <li key={test.id}>
                  <button
                    type="button"
                    className={cn(
                      "flex w-full items-center gap-2 px-3 py-2 text-left hover:bg-accent",
                      current?.id === test.id && "bg-accent",
                    )}
                    onClick={() => {
                      setShown(test.id);
                    }}
                  >
                    <StatusBadge status={test.status} />
                    <span className="min-w-0 flex-1 truncate">
                      {test.document.file_name ?? test.document.id}
                    </span>
                    <span className="text-xs text-muted-foreground">
                      {formatDateTime(test.created_at)}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
      <div className="min-w-0">
        {current ? (
          <TestResult test={current} />
        ) : (
          <p className="rounded-lg border border-dashed p-6 text-sm text-muted-foreground">
            No tests yet. Pick a document and run one.
          </p>
        )}
      </div>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Run a test"
        description={
          <>
            The document's {plural(sample?.pages ?? 1, "page")}{" "}
            {(sample?.pages ?? 1) === 1 ? "is" : "are"} charged like a re-run (not when the test
            fails). The result is kept for 24 hours.
          </>
        }
        confirmLabel="Run test"
        pending={start.isPending}
        error={start.error ? errorMessage(start.error) : null}
        errorCode={errorCode(start.error)}
        onConfirm={() => {
          start.mutate();
        }}
      />
    </div>
  );
}
