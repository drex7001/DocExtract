import { useState } from "react";

import type { DocumentDetail, TemplateSummary } from "@/api/client";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/select";

export interface RerunChoice {
  template: string;
  version: number | null;
  route: "extract" | "escalate";
}

/** Re-run in place (D-033): template / version / LLM route; the pages are charged again (§14.4). */
export function RerunDialog({
  open,
  onOpenChange,
  document,
  templates,
  escalateAvailable,
  pending,
  error,
  errorCode,
  onSubmit,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  document: DocumentDetail;
  templates: TemplateSummary[];
  escalateAvailable: boolean;
  pending: boolean;
  error: string | null;
  errorCode?: string | null;
  onSubmit: (choice: RerunChoice) => void;
}) {
  const [template, setTemplate] = useState(document.template.key);
  const [version, setVersion] = useState<string>(
    document.template.version ? String(document.template.version) : "",
  );
  const [route, setRoute] = useState<"extract" | "escalate">("extract");
  const versions = templates.find((candidate) => candidate.key === template)?.versions ?? [];

  return (
    <ConfirmDialog
      open={open}
      onOpenChange={onOpenChange}
      title="Re-run extraction"
      description={
        <>
          The document is processed again as run {document.run + 1}. Its {document.pages ?? 1}{" "}
          {document.pages === 1 ? "page is" : "pages are"} charged again; the current result and
          approval are replaced by the new run's (they stay in the history), and webhooks fire
          again.
        </>
      }
      confirmLabel="Re-run"
      pending={pending}
      error={error}
      errorCode={errorCode}
      onConfirm={() => {
        onSubmit({
          template,
          version: template === "auto" || version === "" ? null : Number(version),
          route,
        });
      }}
    >
      <div className="flex flex-col gap-4">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="rerun-template">Template</Label>
          <NativeSelect
            id="rerun-template"
            value={template}
            onChange={(event) => {
              setTemplate(event.target.value);
              setVersion("");
            }}
          >
            {templates.map((candidate) => (
              <option key={candidate.key} value={candidate.key}>
                {candidate.name}
              </option>
            ))}
            <option value="auto">Classify automatically</option>
          </NativeSelect>
        </div>
        {template !== "auto" && (
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="rerun-version">Version</Label>
            <NativeSelect
              id="rerun-version"
              value={version}
              onChange={(event) => {
                setVersion(event.target.value);
              }}
            >
              <option value="">Latest</option>
              {versions.map((number) => (
                <option key={number} value={String(number)}>
                  v{number}
                </option>
              ))}
            </NativeSelect>
          </div>
        )}
        <fieldset className="flex flex-col gap-2">
          <legend className="mb-1 text-sm font-medium">Model route</legend>
          <label className="flex items-start gap-2 text-sm">
            <input
              type="radio"
              name="route"
              checked={route === "extract"}
              onChange={() => {
                setRoute("extract");
              }}
            />
            <span>
              Standard (<code>extract</code>) — escalates by itself when a check fails
            </span>
          </label>
          <label className="flex items-start gap-2 text-sm">
            <input
              type="radio"
              name="route"
              disabled={!escalateAvailable}
              checked={route === "escalate"}
              onChange={() => {
                setRoute("escalate");
              }}
            />
            <span className={escalateAvailable ? undefined : "text-muted-foreground"}>
              Stronger models (<code>escalate</code>)
              {!escalateAvailable && " — no escalate route is configured"}
            </span>
          </label>
        </fieldset>
      </div>
    </ConfirmDialog>
  );
}
