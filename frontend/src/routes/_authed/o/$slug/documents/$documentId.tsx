import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { ArrowLeft, Download, Loader2, RefreshCw, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import { api, type DocumentDetail, orgHeader, unwrap, type ValidationOut } from "@/api/client";
import { FormError, Notice } from "@/components/auth-page";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { ActivityLog } from "@/components/review/activity-log";
import { ChecksPanel } from "@/components/review/checks-panel";
import { DataForm, type FieldProblems } from "@/components/review/data-form";
import { DiffView } from "@/components/review/diff-view";
import { PageViewer } from "@/components/review/page-viewer";
import { type RerunChoice, RerunDialog } from "@/components/review/rerun-dialog";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  canReview,
  documentFilesQuery,
  documentQuery,
  documentsQuery,
  RUNNING,
  templatesQuery,
} from "@/hooks/use-documents";
import { useMeta } from "@/hooks/use-meta";
import { useOrg } from "@/hooks/use-org";
import { type DataObject, fieldId, inDefinitionOrder, toApiJson } from "@/lib/data";
import { errorCode, errorMessage } from "@/lib/errors";
import { formatDateTime } from "@/lib/format";

interface ReviewSearch {
  queue?: boolean;
}

export const Route = createFileRoute("/_authed/o/$slug/documents/$documentId")({
  validateSearch: (search: Record<string, unknown>): ReviewSearch => ({
    queue:
      search.queue === true || search.queue === "true" || search.queue === 1 ? true : undefined,
  }),
  component: ReviewPage,
});

const REVIEW_QUEUE_PAGE = 100;

function ReviewPage() {
  const { documentId } = Route.useParams();
  const { slug } = useOrg();
  const document = useQuery(documentQuery(slug, documentId));

  if (document.isError) {
    return (
      <div className="flex flex-col gap-4">
        <FormError message={errorMessage(document.error)} />
        <Link to="/o/$slug/documents" params={{ slug }} className="text-sm underline">
          Back to documents
        </Link>
      </div>
    );
  }
  if (!document.data) {
    return <p className="text-sm text-muted-foreground">Loading…</p>;
  }
  const detail = document.data;
  // A new result (saved, approved, re-run, processed) resets the editor to it.
  return (
    <ReviewWorkspace
      key={`${detail.id}:${detail.run}:${detail.result?.id ?? "none"}:${detail.status}`}
      document={detail}
    />
  );
}

/** The rules engine on the server (§11) for the edits, 400 ms after typing stops; nothing before an edit. */
function useLiveValidation(document: DocumentDetail, draft: DataObject, dirty: boolean) {
  const { slug } = useOrg();
  const [debounced, setDebounced] = useState<DataObject | null>(null);
  useEffect(() => {
    if (!dirty) {
      return;
    }
    const timer = setTimeout(() => {
      setDebounced(draft);
    }, 400);
    return () => {
      clearTimeout(timer);
    };
  }, [draft, dirty]);
  const template = document.template_detail;
  return useQuery({
    queryKey: ["validate", slug, template?.key, template?.version, debounced],
    queryFn: async () =>
      unwrap(
        await api.POST("/api/internal/validate", {
          params: orgHeader(slug),
          body: {
            template: template?.key ?? "",
            version: template?.version ?? null,
            data: debounced ?? {},
          },
        }),
      ),
    enabled: debounced !== null && template !== null,
    placeholderData: keepPreviousData,
    staleTime: Infinity,
  });
}

function problemMap(checks: ValidationOut | null | undefined, structural: string[]): FieldProblems {
  const map: FieldProblems = new Map();
  const add = (path: string, message: string) => {
    map.set(path, [...(map.get(path) ?? []), message]);
  };
  for (const problem of structural) {
    const [path = "", ...rest] = problem.split(": ");
    add(path, rest.join(": "));
  }
  if (checks) {
    for (const check of checks.checks) {
      if (!check.passed && check.field) {
        add(check.field, check.detail ?? check.rule);
      }
    }
    for (const path of checks.missing_required) {
      add(path, "required");
    }
  }
  return map;
}

function focusField(path: string): boolean {
  let candidate = path;
  for (;;) {
    const element = globalThis.document.getElementById(fieldId([candidate]));
    if (element) {
      element.focus();
      element.scrollIntoView({ block: "center" });
      return true;
    }
    const cut = Math.max(candidate.lastIndexOf("."), candidate.lastIndexOf("["));
    if (cut <= 0) {
      return false;
    }
    candidate = candidate.slice(0, cut);
  }
}

function isTyping(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) {
    return false;
  }
  return (
    target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(target.tagName)
  );
}

function ReviewWorkspace({ document }: { document: DocumentDetail }) {
  const { slug, can } = useOrg();
  const { queue } = Route.useSearch();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const meta = useMeta();
  const definition = document.template_detail?.definition;
  const reviewable = canReview(document) && definition !== undefined;
  const running = RUNNING.includes(document.status);

  const initial = useMemo<DataObject>(() => {
    const data = document.result?.data ?? {};
    return definition ? inDefinitionOrder(definition.fields, data) : data;
  }, [document.result?.data, definition]);
  const [draft, setDraft] = useState<DataObject>(initial);
  const [dirty, setDirty] = useState(false);
  const [tab, setTab] = useState("data");
  const [rerunOpen, setRerunOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);

  const live = useLiveValidation(document, draft, dirty);
  const liveData = dirty ? live.data : undefined;
  const validation = liveData ? liveData.validation : document.result?.validation;
  const structural = useMemo(() => liveData?.problems ?? [], [liveData]);
  const problems = useMemo(() => problemMap(validation, structural), [validation, structural]);
  const failingPaths = useMemo(() => [...problems.keys()], [problems]);

  const files = useQuery({
    ...documentFilesQuery(slug, document.id, document.run, document.rendered_pages),
    enabled: document.rendered_pages > 0 || (!document.purged_at && document.status !== "queued"),
  });
  const templates = useQuery(templatesQuery(slug));
  const reviewQueue = useInfiniteQuery({
    ...documentsQuery(slug, { status: ["needs_review"] }, "oldest", REVIEW_QUEUE_PAGE),
    enabled: queue === true,
  });
  const queueIds =
    reviewQueue.data?.pages.flatMap((page) => page.data.map((item) => item.id)) ?? [];
  const position = queueIds.indexOf(document.id);
  const nextId = position >= 0 ? queueIds[position + 1] : queueIds[0];
  const previousId = position > 0 ? queueIds[position - 1] : undefined;

  const goTo = useCallback(
    (id: string | undefined) => {
      if (id) {
        void navigate({
          to: "/o/$slug/documents/$documentId",
          params: { slug, documentId: id },
          search: { queue: true },
        });
      } else {
        void navigate({ to: "/o/$slug/review", params: { slug } });
      }
    },
    [navigate, slug],
  );

  const settle = (detail: DocumentDetail) => {
    queryClient.setQueryData(documentQuery(slug, document.id).queryKey, detail);
    void queryClient.invalidateQueries({ queryKey: ["documents", slug] });
    void queryClient.invalidateQueries({ queryKey: ["overview", slug] });
  };
  const params = { ...orgHeader(slug), path: { extraction_id: document.id } };

  const save = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.PUT("/api/internal/extractions/{extraction_id}/correction", {
          params,
          body: { data: draft },
        }),
      ),
    onSuccess: settle,
  });
  const approve = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/internal/extractions/{extraction_id}/approve", {
          params,
          body: { data: dirty ? draft : null },
        }),
      ),
    onSuccess: (detail) => {
      settle(detail);
      if (queue) {
        goTo(nextId);
      }
    },
  });
  const rerun = useMutation({
    mutationFn: async (choice: RerunChoice) =>
      unwrap(
        await api.POST("/api/internal/extractions/{extraction_id}/rerun", { params, body: choice }),
      ),
    onSuccess: (detail) => {
      setRerunOpen(false);
      settle(detail);
    },
  });
  const remove = useMutation({
    mutationFn: async () =>
      unwrap(await api.DELETE("/api/internal/extractions/{extraction_id}", { params })),
    onSuccess: () => {
      queryClient.removeQueries({ queryKey: documentQuery(slug, document.id).queryKey });
      void queryClient.invalidateQueries({ queryKey: ["documents", slug] });
      void navigate({ to: "/o/$slug/documents", params: { slug } });
    },
  });

  const canApprove = reviewable && !approve.isPending;
  const onKey = useCallback(
    (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) {
        return;
      }
      if (event.key === "Escape" && isTyping(event.target) && !rerunOpen && !deleteOpen) {
        (event.target as HTMLElement).blur(); // leave the field: the shortcuts work again
        return;
      }
      if (isTyping(event.target) || rerunOpen || deleteOpen) {
        return;
      }
      const key = event.key.toLowerCase();
      if (key === "j" && queue) {
        event.preventDefault();
        goTo(nextId === document.id ? undefined : nextId);
      } else if (key === "k" && queue && previousId) {
        event.preventDefault();
        goTo(previousId);
      } else if (key === "a" && canApprove) {
        event.preventDefault();
        approve.mutate();
      } else if (key === "e") {
        const first = failingPaths[0];
        if (first) {
          event.preventDefault();
          setTab("data");
          setTimeout(() => {
            focusField(first);
          }, 0);
        }
      }
    },
    [
      queue,
      goTo,
      nextId,
      previousId,
      document.id,
      canApprove,
      approve,
      failingPaths,
      rerunOpen,
      deleteOpen,
    ],
  );
  useEffect(() => {
    globalThis.addEventListener("keydown", onKey);
    return () => {
      globalThis.removeEventListener("keydown", onKey);
    };
  }, [onKey]);

  const actionError = save.error ?? approve.error ?? remove.error;
  const back = queue ? (
    <Link
      to="/o/$slug/review"
      params={{ slug }}
      className="flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
    >
      <ArrowLeft className="size-4" aria-hidden /> Review queue
      {position >= 0 && ` · ${position + 1} of ${queueIds.length}`}
    </Link>
  ) : (
    <Link
      to="/o/$slug/documents"
      params={{ slug }}
      className="flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
    >
      <ArrowLeft className="size-4" aria-hidden /> Documents
    </Link>
  );

  return (
    <div className="flex flex-col gap-4">
      {back}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h1 className="truncate text-xl font-semibold tracking-tight">
            {document.file_name ?? document.id}
          </h1>
          <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-muted-foreground">
            <StatusBadge status={document.status} />
            <span>
              {document.template.name ?? document.template.key}
              {document.template.version && ` v${document.template.version}`}
            </span>
            <span>
              {document.pages ?? "?"} {document.pages === 1 ? "page" : "pages"}
            </span>
            {document.machine?.provider && (
              <span>
                {document.machine.provider} / {document.machine.model}
                {(document.machine.fallback_depth ?? 0) > 0 && " (fallback)"}
              </span>
            )}
            {document.run > 1 && <span>run {document.run}</span>}
            <span className="font-mono text-xs">{document.id}</span>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          {reviewable && (
            <>
              <Button
                variant="outline"
                disabled={!dirty || save.isPending}
                onClick={() => {
                  save.mutate();
                }}
              >
                Save
              </Button>
              <Button
                disabled={!canApprove}
                onClick={() => {
                  approve.mutate();
                }}
                title="Approve (A)"
              >
                {dirty ? "Save and approve" : "Approve"}
              </Button>
            </>
          )}
          {!running && !document.purged_at && (
            <Button
              variant="outline"
              onClick={() => {
                rerun.reset();
                setRerunOpen(true);
              }}
            >
              <RefreshCw aria-hidden />
              Re-run
            </Button>
          )}
          {files.data?.original && (
            <Button asChild variant="outline" size="icon" aria-label="Download original">
              <a href={files.data.original.url} download={document.file_name ?? true}>
                <Download aria-hidden />
              </a>
            </Button>
          )}
          {can("documents:delete") && (
            <Button
              variant="outline"
              size="icon"
              aria-label="Delete document"
              onClick={() => {
                remove.reset();
                setDeleteOpen(true);
              }}
            >
              <Trash2 aria-hidden />
            </Button>
          )}
        </div>
      </div>

      {running && (
        <Notice>
          <Loader2 className="mr-1 inline size-4 animate-spin" aria-hidden />
          {document.status === "queued" ? "Queued" : "Processing"}… this page updates by itself.
          {document.waiting_for_provider_since &&
            ` Waiting for an LLM provider since ${formatDateTime(document.waiting_for_provider_since)}.`}
        </Notice>
      )}
      {document.error && (
        <FormError message={`Failed: ${document.error.message} (${document.error.code})`} />
      )}
      {document.purged_at && (
        <Notice>
          The files and extracted data were removed on {formatDateTime(document.purged_at)} by the
          organization's retention period.
        </Notice>
      )}
      {document.status === "approved" && (
        <Notice>
          Approved{document.approved_by ? ` by ${document.approved_by}` : ""} on{" "}
          {formatDateTime(document.approved_at)}. Re-run to process it again.
        </Notice>
      )}
      <FormError message={actionError ? errorMessage(actionError) : null} />
      {document.result?.kind === "corrected" && document.status !== "approved" && (
        <Notice>
          Corrections saved{document.result.created_by ? ` by ${document.result.created_by}` : ""}{" "}
          on {formatDateTime(document.result.created_at)} — not approved yet.
        </Notice>
      )}

      <div className="grid gap-6 xl:grid-cols-2">
        <PageViewer
          files={files.data}
          loading={files.isPending && files.fetchStatus !== "idle"}
          emptyMessage={
            document.purged_at
              ? "The page images were removed by the retention period."
              : running
                ? "Page images appear once processing has rendered them."
                : "No page images are available for this document."
          }
        />
        <Tabs value={tab} onValueChange={setTab}>
          <TabsList>
            <TabsTrigger value="data">Data</TabsTrigger>
            <TabsTrigger value="diff">Changes</TabsTrigger>
            <TabsTrigger value="json">JSON</TabsTrigger>
            <TabsTrigger value="activity">Activity</TabsTrigger>
          </TabsList>
          <TabsContent value="data" className="flex flex-col gap-4">
            {definition && document.result ? (
              <>
                <ChecksPanel
                  validation={validation}
                  problems={structural}
                  live={dirty}
                  onFocus={(path) => {
                    focusField(path);
                  }}
                />
                <DataForm
                  definition={definition}
                  data={draft}
                  problems={problems}
                  readOnly={!reviewable}
                  onChange={(next) => {
                    setDraft(next);
                    setDirty(true);
                  }}
                />
              </>
            ) : (
              <p className="text-sm text-muted-foreground">
                {running ? "The result appears here when processing finishes." : "No result."}
              </p>
            )}
            {reviewable && (
              <p className="text-xs text-muted-foreground">
                Shortcuts: <kbd>A</kbd> approve · <kbd>E</kbd> first failing field
                {queue && (
                  <>
                    {" "}
                    · <kbd>J</kbd>/<kbd>K</kbd> next / previous in the queue
                  </>
                )}
              </p>
            )}
          </TabsContent>
          <TabsContent value="diff">
            <DiffView history={document.history} run={document.run} draft={draft} dirty={dirty} />
          </TabsContent>
          <TabsContent value="json">
            <pre className="max-h-[70svh] overflow-auto rounded-md border bg-muted/40 p-3 text-xs">
              {document.result ? toApiJson(definition, draft) : "null"}
            </pre>
            <p className="mt-2 text-xs text-muted-foreground">
              As <code>GET /v1/extractions/{document.id}</code> returns <code>data</code>
              {dirty && " — including your unsaved edits"}.
            </p>
          </TabsContent>
          <TabsContent value="activity">
            <ActivityLog
              slug={slug}
              id={document.id}
              version={`${document.status}:${document.run}:${document.result?.id ?? ""}`}
            />
          </TabsContent>
        </Tabs>
      </div>

      {rerunOpen && (
        <RerunDialog
          open={rerunOpen}
          onOpenChange={setRerunOpen}
          document={document}
          templates={templates.data ?? []}
          escalateAvailable={meta.data?.llm.escalate ?? false}
          pending={rerun.isPending}
          error={rerun.error ? errorMessage(rerun.error) : null}
          errorCode={errorCode(rerun.error)}
          onSubmit={(choice) => {
            rerun.mutate(choice);
          }}
        />
      )}
      <ConfirmDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        title="Delete document"
        description="The file, page images and every result are deleted now. The API then reports the document as not found. This can't be undone."
        confirmLabel="Delete"
        destructive
        pending={remove.isPending}
        error={remove.error ? errorMessage(remove.error) : null}
        onConfirm={() => {
          remove.mutate();
        }}
      />
    </div>
  );
}
