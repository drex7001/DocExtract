import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type SubmitEvent, useState } from "react";

import { api, type OrgSettings, orgHeader, type TemplateSummary, unwrap } from "@/api/client";
import { FormError, Notice } from "@/components/auth-page";
import { ErrorNotice, PlanNotice } from "@/components/billing/error-notice";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/select";
import { templatesQuery } from "@/hooks/use-documents";
import { useOrg } from "@/hooks/use-org";
import { orgSettingsQuery } from "@/hooks/use-org-settings";
import { errorMessage } from "@/lib/errors";
import { formText } from "@/lib/forms";
import { planAllows } from "@/lib/plan";

type Processing = OrgSettings["processing"];

function useSaveSettings() {
  const { slug } = useOrg();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: {
      processing?: Partial<Processing>;
      retention_days?: number | null;
    }) => unwrap(await api.PATCH("/api/internal/org/settings", { params: orgHeader(slug), body })),
    onSuccess: (settings) => {
      queryClient.setQueryData(orgSettingsQuery(slug).queryKey, settings);
      void queryClient.invalidateQueries({ queryKey: ["templates", slug] });
    },
  });
}

/** Which templates `template=auto` may pick (D-035): every published one, or a chosen few. */
function ClassifyCandidates({
  selected,
  templates,
  editable,
}: {
  selected: string[] | null;
  templates: TemplateSummary[];
  editable: boolean;
}) {
  const [some, setSome] = useState(selected !== null);
  return (
    <fieldset className="flex flex-col gap-2">
      <legend className="mb-1 text-sm font-medium">Automatic classification picks from</legend>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="radio"
          name="classify_scope"
          value="all"
          checked={!some}
          disabled={!editable}
          onChange={() => {
            setSome(false);
          }}
        />
        Every published template
      </label>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="radio"
          name="classify_scope"
          value="some"
          checked={some}
          disabled={!editable}
          onChange={() => {
            setSome(true);
          }}
        />
        Only these templates
      </label>
      {some && (
        <div
          className="ml-6 flex flex-col gap-1"
          role="group"
          aria-label="Classification candidates"
        >
          {templates.map((template) => (
            <label key={template.key} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                name="classify_template"
                value={template.key}
                defaultChecked={selected === null || selected.includes(template.key)}
                disabled={!editable}
              />
              {template.name} <code className="text-xs text-muted-foreground">{template.key}</code>
            </label>
          ))}
        </div>
      )}
      <p className="text-xs text-muted-foreground">
        Each template's description tells the classifier what it covers (Templates → Settings).
      </p>
    </fieldset>
  );
}

/** Processing settings the pipeline reads (Appendix D → Settings → processing). */
export function ProcessingCard() {
  const { org, slug, can } = useOrg();
  const autoAllowed = planAllows(org, "auto_classify");
  const settings = useQuery(orgSettingsQuery(slug));
  const templates = useQuery(templatesQuery(slug));
  const save = useSaveSettings();
  const editable = can("org:update");
  const processing = settings.data?.processing;

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const reviewMode = formText(form, "review_mode");
    const candidates = form.getAll("classify_template").filter((key) => typeof key === "string");
    save.mutate({
      processing: {
        default_template: formText(form, "default_template"),
        review_mode: reviewMode === "always" || reviewMode === "never" ? reviewMode : "auto",
        escalation: form.get("escalation") === "on",
        classify_fallback:
          formText(form, "classify_fallback") === "not_a_document"
            ? "not_a_document"
            : "default_template",
        classify_templates: formText(form, "classify_scope") === "some" ? candidates : null,
      },
    });
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Processing</CardTitle>
        <CardDescription>
          How new documents are extracted and when a person reviews them.
        </CardDescription>
      </CardHeader>
      <CardContent>
        {settings.isError && <FormError message={errorMessage(settings.error)} />}
        {processing && (
          <form
            key={JSON.stringify(processing)}
            className="flex max-w-lg flex-col gap-4"
            onSubmit={onSubmit}
            noValidate
          >
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="default_template">Default template</Label>
              <NativeSelect
                id="default_template"
                name="default_template"
                defaultValue={processing.default_template}
                disabled={!editable}
              >
                {(templates.data ?? []).map((template) => (
                  <option key={template.key} value={template.key}>
                    {template.name}
                  </option>
                ))}
                <option value="auto" disabled={!autoAllowed}>
                  Classify automatically{autoAllowed ? "" : " (not in your plan)"}
                </option>
              </NativeSelect>
              <p className="text-xs text-muted-foreground">
                Used when an upload names no template.
              </p>
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="review_mode">Review</Label>
              <NativeSelect
                id="review_mode"
                name="review_mode"
                defaultValue={processing.review_mode}
                disabled={!editable}
              >
                <option value="auto">When validation fails or a required field is missing</option>
                <option value="always">Always</option>
                <option value="never">Never</option>
              </NativeSelect>
            </div>
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                name="escalation"
                defaultChecked={processing.escalation}
                disabled={!editable}
                className="mt-1"
              />
              <span>
                Escalate to stronger models when an error rule fails
                <span className="block text-xs text-muted-foreground">
                  One more call on the escalate route with the failures explained; the better answer
                  is kept. Not charged.
                </span>
              </span>
            </label>
            <ClassifyCandidates
              key={JSON.stringify(processing.classify_templates)}
              selected={processing.classify_templates}
              templates={templates.data ?? []}
              editable={editable && autoAllowed}
            />
            {!autoAllowed && (
              <PlanNotice>Automatic classification comes with the Growth plan and up.</PlanNotice>
            )}
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="classify_fallback">Automatic classification finds no template</Label>
              <NativeSelect
                id="classify_fallback"
                name="classify_fallback"
                defaultValue={processing.classify_fallback}
                disabled={!editable}
              >
                <option value="default_template">Use the default template</option>
                <option value="not_a_document">Fail as not_a_document</option>
              </NativeSelect>
            </div>
            <ErrorNotice error={save.error} />
            {save.isSuccess && <Notice>Saved. New documents use these settings.</Notice>}
            {editable && (
              <Button type="submit" className="self-start" disabled={save.isPending}>
                Save
              </Button>
            )}
          </form>
        )}
      </CardContent>
    </Card>
  );
}

/** How long files and results are kept (§8.3, D-033). */
export function RetentionCard() {
  const { slug, can } = useOrg();
  const settings = useQuery(orgSettingsQuery(slug));
  const save = useSaveSettings();
  const editable = can("org:update");
  const retention = settings.data?.retention;
  const [forever, setForever] = useState<boolean | null>(null);
  const keepForever = forever ?? retention?.days === null;

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const days = Number.parseInt(formText(new FormData(event.currentTarget), "retention_days"), 10);
    save.mutate({ retention_days: keepForever ? null : Number.isFinite(days) ? days : 0 });
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Retention</CardTitle>
        <CardDescription>
          After this period the uploaded file, page images and extracted data are deleted; the
          document's status, dates and usage stay.
        </CardDescription>
      </CardHeader>
      <CardContent>
        {retention && (
          <form className="flex max-w-lg flex-col gap-4" onSubmit={onSubmit} noValidate>
            {retention.allow_forever && (
              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={keepForever}
                  disabled={!editable}
                  onChange={(event) => {
                    setForever(event.target.checked);
                  }}
                />
                Keep documents forever
              </label>
            )}
            {!keepForever && (
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="retention_days">Days after upload</Label>
                <Input
                  id="retention_days"
                  name="retention_days"
                  type="number"
                  min={1}
                  max={retention.max_days}
                  defaultValue={retention.days ?? retention.default_days}
                  disabled={!editable}
                  className="w-32"
                />
                <p className="text-xs text-muted-foreground">
                  1 to {retention.max_days} days; the default is {retention.default_days}. Purges
                  run every hour.
                </p>
              </div>
            )}
            <ErrorNotice error={save.error} />
            {save.isSuccess && <Notice>Saved.</Notice>}
            {editable && (
              <Button type="submit" className="self-start" disabled={save.isPending}>
                Save
              </Button>
            )}
          </form>
        )}
      </CardContent>
    </Card>
  );
}
