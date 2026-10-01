import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createFileRoute, Link, useBlocker } from "@tanstack/react-router";
import { Archive, ArrowLeft, Copy, RotateCcw, Save, Star, Upload } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { api, type LibraryTemplateDetail, orgHeader, unwrap } from "@/api/client";
import { FormError, Notice } from "@/components/auth-page";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { CreateTemplateDialog } from "@/components/templates/create-template-dialog";
import { FieldEditor } from "@/components/templates/field-editor";
import { RuleEditor } from "@/components/templates/rule-editor";
import { ProblemsSummary, SchemaPreview } from "@/components/templates/schema-preview";
import { TemplateBadges } from "@/components/templates/template-badges";
import { TemplateSettings } from "@/components/templates/template-settings";
import { TestPanel } from "@/components/templates/test-panel";
import { VersionHistory } from "@/components/templates/version-history";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useOrg } from "@/hooks/use-org";
import { templateDetailQuery, templateLibraryQuery } from "@/hooks/use-templates";
import { errorCode, errorMessage } from "@/lib/errors";
import { formatDateTime } from "@/lib/format";
import {
  cleanDefinition,
  countFields,
  type Definition,
  fieldProblems,
  MAX_FIELDS,
  ruleProblems,
  sameDefinition,
  startFromOf,
} from "@/lib/template-builder";

const TABS = ["fields", "rules", "settings", "schema", "test", "versions"] as const;
type Tab = (typeof TABS)[number];

interface BuilderSearch {
  builtIn?: boolean;
  tab?: Tab;
}

export const Route = createFileRoute("/_authed/o/$slug/templates/$key")({
  validateSearch: (search: Record<string, unknown>): BuilderSearch => ({
    builtIn:
      search.builtIn === true || search.builtIn === "true" || search.builtIn === 1
        ? true
        : undefined,
    tab: TABS.find((tab) => tab === search.tab),
  }),
  component: TemplatePage,
});

function TemplatePage() {
  const { key } = Route.useParams();
  const { builtIn = false } = Route.useSearch();
  const { slug } = useOrg();
  const detail = useQuery({
    ...templateDetailQuery(slug, key, builtIn),
    refetchOnWindowFocus: false, // never swap the definition under someone's edits
  });
  if (detail.isError) {
    return (
      <div className="flex flex-col gap-4">
        <FormError message={errorMessage(detail.error)} />
        <Link to="/o/$slug/templates" params={{ slug }} className="text-sm underline">
          Back to templates
        </Link>
      </div>
    );
  }
  if (!detail.data) {
    return <p className="text-sm text-muted-foreground">Loading…</p>;
  }
  return <Builder key={`${key}:${String(builtIn)}`} latest={detail.data} />;
}

/** What the editor starts from: the draft, else the latest published version. */
function editable(template: LibraryTemplateDetail): Definition {
  const source = template.draft?.definition ?? template.published?.definition;
  if (!source) {
    throw new Error("a template has a draft or a published version");
  }
  return cleanDefinition(source);
}

/** The server's check and portable schema of the definition, 400 ms after editing stops (§11). */
function useCompile(definition: Definition) {
  const { slug } = useOrg();
  const [debounced, setDebounced] = useState(definition);
  useEffect(() => {
    const timer = setTimeout(() => {
      setDebounced(definition);
    }, 400);
    return () => {
      clearTimeout(timer);
    };
  }, [definition]);
  const compile = useQuery({
    queryKey: ["template-compile", slug, debounced],
    queryFn: async () =>
      unwrap(
        await api.POST("/api/internal/org/templates/compile", {
          params: orgHeader(slug),
          body: { definition: debounced },
        }),
      ),
    placeholderData: keepPreviousData,
    staleTime: Infinity,
  });
  return { ...compile, checking: debounced !== definition || compile.isFetching };
}

function Builder({ latest }: { latest: LibraryTemplateDetail }) {
  const { slug, can } = useOrg();
  const { tab = "fields" } = Route.useSearch();
  const navigate = Route.useNavigate();
  const queryClient = useQueryClient();

  // `baseline` is the server state the edits started from; `definition` is what is being edited.
  const [baseline, setBaseline] = useState(latest);
  const [definition, setDefinition] = useState(() => editable(latest));
  const dirty = !sameDefinition(definition, editable(baseline));
  if (latest !== baseline && !dirty) {
    setBaseline(latest); // someone else's change, and nothing of ours to lose
    setDefinition(editable(latest));
  }
  const template = baseline;
  const readOnly = template.built_in || template.archived || !can("templates:manage");
  const [confirm, setConfirm] = useState<"publish" | "discard" | "archive" | null>(null);
  const [duplicating, setDuplicating] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const compile = useCompile(definition);
  const result = compile.data;
  const problems = useMemo(() => result?.problems ?? [], [result]);
  const valid = result?.valid === true && !compile.checking;
  const byField = useMemo(() => fieldProblems(problems), [problems]);
  const byRule = useMemo(
    () => ruleProblems(problems, definition.rules),
    [problems, definition.rules],
  );
  const library = useQuery({ ...templateLibraryQuery(slug), enabled: duplicating });

  const blocker = useBlocker({
    shouldBlockFn: ({ next }) =>
      dirty && !readOnly && next.pathname !== globalThis.location.pathname,
    enableBeforeUnload: () => dirty && !readOnly,
    withResolver: true,
  });

  const adopt = (next: LibraryTemplateDetail, message: string | null = null) => {
    queryClient.setQueryData(templateDetailQuery(slug, next.key, next.built_in).queryKey, next);
    void queryClient.invalidateQueries({ queryKey: ["template-library", slug] });
    void queryClient.invalidateQueries({ queryKey: ["templates", slug] });
    setBaseline(next);
    setDefinition(editable(next));
    setNotice(message);
  };
  const path = { key: template.key };
  const params = { ...orgHeader(slug), path };

  const saveDraft = async (): Promise<LibraryTemplateDetail> =>
    unwrap(
      await api.PUT("/api/internal/org/templates/{key}/draft", {
        params,
        body: { definition, revision: template.draft?.revision ?? null },
      }),
    );
  const save = useMutation({
    mutationFn: saveDraft,
    onSuccess: (next) => {
      adopt(next, `Draft saved (v${next.draft?.version ?? ""}). Publish it to use it.`);
    },
  });
  const publish = useMutation({
    mutationFn: async () => {
      const saved = dirty || !template.draft ? await saveDraft() : template;
      return unwrap(
        await api.POST("/api/internal/org/templates/{key}/publish", {
          params,
          body: { revision: saved.draft?.revision ?? 0 },
        }),
      );
    },
    onSuccess: (next) => {
      setConfirm(null);
      adopt(
        next,
        `Version ${next.version ?? ""} published. Uploads naming ${next.key} use it now.`,
      );
    },
  });
  const discard = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.DELETE("/api/internal/org/templates/{key}/draft", {
          params: { ...params, query: { revision: template.draft?.revision ?? 0 } },
        }),
      ),
    onSuccess: (next) => {
      setConfirm(null);
      adopt(next, "Draft discarded.");
    },
  });
  const archive = useMutation({
    mutationFn: async (restore: boolean) =>
      unwrap(
        restore
          ? await api.POST("/api/internal/org/templates/{key}/restore", { params })
          : await api.POST("/api/internal/org/templates/{key}/archive", { params }),
      ),
    onSuccess: (next) => {
      setConfirm(null);
      adopt(next, next.archived ? "Archived." : "Restored.");
    },
  });
  const makeDefault = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.PATCH("/api/internal/org/settings", {
          params: orgHeader(slug),
          body: { processing: { default_template: template.key } },
        }),
      ),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["org-settings", slug] });
      const next = await queryClient.query({
        ...templateDetailQuery(slug, template.key, template.built_in),
        staleTime: 0,
      });
      adopt(next, `${next.name} is now the default template.`);
    },
  });

  const conflict = [save.error, publish.error, discard.error].some(
    (error) => errorCode(error) === "draft_conflict",
  );
  const actionError =
    save.error ?? publish.error ?? discard.error ?? archive.error ?? makeDefault.error;
  const nextVersion = template.draft?.version ?? (template.version ?? 0) + 1;
  const fieldTotal = countFields(definition.fields);

  return (
    <div className="flex max-w-6xl flex-col gap-4">
      <Link
        to="/o/$slug/templates"
        params={{ slug }}
        className="flex w-fit items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft aria-hidden className="size-4" />
        Templates
      </Link>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-1">
          <h1 className="text-2xl font-semibold tracking-tight">
            {definition.name || template.name}
          </h1>
          <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
            <code>{template.key}</code>
            {template.built_in && <Badge variant="secondary">Built-in</Badge>}
            {template.version !== null && <span>published v{template.version}</span>}
            {template.draft && (
              <span>
                · draft v{template.draft.version} saved {formatDateTime(template.draft.updated_at)}
                {template.draft.updated_by ? ` by ${template.draft.updated_by}` : ""}
              </span>
            )}
            {dirty && !readOnly && <Badge variant="outline">Unsaved changes</Badge>}
          </div>
          <TemplateBadges template={template} />
        </div>
        <div className="flex flex-wrap gap-2">
          {!readOnly && (
            <>
              <Button
                variant="outline"
                disabled={!dirty || !valid || save.isPending}
                onClick={() => {
                  save.mutate();
                }}
              >
                <Save aria-hidden />
                Save draft
              </Button>
              <Button
                disabled={(!dirty && !template.draft) || !valid || publish.isPending}
                onClick={() => {
                  setConfirm("publish");
                }}
              >
                <Upload aria-hidden />
                Publish
              </Button>
            </>
          )}
          {can("org:update") &&
            template.version !== null &&
            !template.archived &&
            !template.replaced &&
            !template.is_org_default && (
              <Button
                variant="outline"
                disabled={makeDefault.isPending}
                onClick={() => {
                  makeDefault.mutate();
                }}
              >
                <Star aria-hidden />
                Make default
              </Button>
            )}
          {can("templates:manage") && template.version !== null && (
            <Button
              variant="outline"
              onClick={() => {
                setDuplicating(true);
              }}
            >
              <Copy aria-hidden />
              {template.built_in ? "Duplicate to customize" : "Duplicate"}
            </Button>
          )}
          {!template.built_in &&
            can("templates:manage") &&
            !template.archived &&
            template.draft &&
            template.version !== null && (
              <Button
                variant="ghost"
                onClick={() => {
                  setConfirm("discard");
                }}
              >
                <RotateCcw aria-hidden />
                Discard draft
              </Button>
            )}
          {!template.built_in && can("templates:manage") && (
            <Button
              variant="ghost"
              onClick={() => {
                if (template.archived) {
                  archive.mutate(true);
                } else {
                  setConfirm("archive");
                }
              }}
            >
              <Archive aria-hidden />
              {template.archived ? "Restore" : "Archive"}
            </Button>
          )}
        </div>
      </div>

      {template.built_in && (
        <Notice>
          Built-in templates are read-only and updated with DocExtract. Duplicate one to change its
          fields, rules or instructions.
        </Notice>
      )}
      {template.archived && (
        <Notice>
          This template is archived: uploads can't use it. Restore it to edit or test it.
        </Notice>
      )}
      {notice && <Notice>{notice}</Notice>}
      {conflict ? (
        <div
          role="alert"
          className="flex flex-wrap items-center gap-3 rounded-md border border-destructive/30 bg-destructive/5 p-3 text-sm"
        >
          <span className="text-destructive">
            The draft changed since you opened it — someone else saved, published or discarded it.
          </span>
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              void queryClient
                .query({ ...templateDetailQuery(slug, template.key, false), staleTime: 0 })
                .then((next) => {
                  save.reset();
                  publish.reset();
                  discard.reset();
                  adopt(next, "Reloaded the latest draft. Your unsaved changes were dropped.");
                });
            }}
          >
            Reload
          </Button>
        </div>
      ) : (
        <FormError message={actionError ? errorMessage(actionError) : null} />
      )}
      {!readOnly && <ProblemsSummary result={result} checking={compile.checking} />}

      <Tabs
        value={tab}
        onValueChange={(value) => {
          void navigate({
            search: (previous) => ({ ...previous, tab: value as Tab }),
            replace: true,
          });
        }}
      >
        <TabsList className="flex-wrap">
          <TabsTrigger value="fields">
            Fields ({fieldTotal}/{MAX_FIELDS})
          </TabsTrigger>
          <TabsTrigger value="rules">Rules ({definition.rules.length})</TabsTrigger>
          <TabsTrigger value="settings">Settings</TabsTrigger>
          <TabsTrigger value="schema">Schema</TabsTrigger>
          {!template.built_in && <TabsTrigger value="test">Test on sample</TabsTrigger>}
          <TabsTrigger value="versions">Versions</TabsTrigger>
        </TabsList>
        <TabsContent value="fields" className="pt-2">
          <FieldEditor
            root={definition.fields}
            onChange={(fields) => {
              setDefinition({ ...definition, fields });
            }}
            problems={byField}
            readOnly={readOnly}
          />
        </TabsContent>
        <TabsContent value="rules" className="pt-2">
          <RuleEditor
            definition={definition}
            onChange={(rules) => {
              setDefinition({ ...definition, rules });
            }}
            problems={byRule}
            readOnly={readOnly}
          />
        </TabsContent>
        <TabsContent value="settings" className="pt-2">
          <TemplateSettings definition={definition} onChange={setDefinition} readOnly={readOnly} />
        </TabsContent>
        <TabsContent value="schema" className="pt-2">
          <SchemaPreview result={result} />
        </TabsContent>
        {!template.built_in && (
          <TabsContent value="test" className="pt-2">
            <TestPanel
              templateKey={template.key}
              definition={definition}
              valid={valid}
              canRun={can("templates:manage") && !template.archived}
            />
          </TabsContent>
        )}
        <TabsContent value="versions" className="pt-2">
          <VersionHistory
            template={template}
            canLoad={!readOnly}
            onLoad={(loaded) => {
              setDefinition(cleanDefinition(loaded));
              setNotice("Loaded into the editor. Save the draft to keep it.");
              void navigate({
                search: (previous) => ({ ...previous, tab: "fields" }),
                replace: true,
              });
            }}
          />
        </TabsContent>
      </Tabs>

      <ConfirmDialog
        open={confirm === "publish"}
        onOpenChange={(open) => {
          setConfirm(open ? "publish" : null);
        }}
        title={`Publish version ${nextVersion}`}
        description={
          <>
            Version {nextVersion} becomes what uploads naming <code>{template.key}</code> extract
            with{dirty ? " (your unsaved changes are saved first)" : ""}. Published versions can't
            be changed; documents already extracted keep their version.
          </>
        }
        confirmLabel="Publish"
        pending={publish.isPending}
        error={publish.error ? errorMessage(publish.error) : null}
        onConfirm={() => {
          publish.mutate();
        }}
      />
      <ConfirmDialog
        open={confirm === "discard"}
        onOpenChange={(open) => {
          setConfirm(open ? "discard" : null);
        }}
        title="Discard the draft"
        description={`The unpublished draft v${nextVersion} is deleted; the template stays at v${template.version ?? ""}.`}
        confirmLabel="Discard draft"
        destructive
        pending={discard.isPending}
        error={discard.error ? errorMessage(discard.error) : null}
        onConfirm={() => {
          discard.mutate();
        }}
      />
      <ConfirmDialog
        open={confirm === "archive"}
        onOpenChange={(open) => {
          setConfirm(open ? "archive" : null);
        }}
        title="Archive the template"
        description={
          template.replaces_built_in
            ? `Uploads naming ${template.key} go back to the built-in template. You can restore it later.`
            : `Uploads naming ${template.key} are refused until it is restored. Documents already extracted keep their results.`
        }
        confirmLabel="Archive"
        destructive
        pending={archive.isPending}
        error={archive.error ? errorMessage(archive.error) : null}
        onConfirm={() => {
          archive.mutate(false);
        }}
      />
      <ConfirmDialog
        open={blocker.status === "blocked"}
        onOpenChange={(open) => {
          if (!open) {
            blocker.reset?.();
          }
        }}
        title="Leave without saving?"
        description="Your changes to this template haven't been saved."
        confirmLabel="Leave"
        destructive
        onConfirm={() => {
          blocker.proceed?.();
        }}
      />
      {duplicating && library.data && (
        <CreateTemplateDialog
          open
          onOpenChange={setDuplicating}
          library={library.data}
          initial={startFromOf(template)}
        />
      )}
    </div>
  );
}
