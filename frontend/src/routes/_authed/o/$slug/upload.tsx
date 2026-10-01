import { useQuery } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import { FileUp, Loader2 } from "lucide-react";
import { type DragEvent, useId, useRef, useState } from "react";

import { api, orgHeader, unwrap } from "@/api/client";
import { FormError } from "@/components/auth-page";
import { ErrorNotice } from "@/components/billing/error-notice";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { documentQuery, RUNNING, templatesQuery } from "@/hooks/use-documents";
import { useOrg } from "@/hooks/use-org";
import { toApiJson } from "@/lib/data";
import { errorCode, errorMessage } from "@/lib/errors";
import { formatBytes } from "@/lib/format";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/_authed/o/$slug/upload")({
  component: UploadPage,
});

const ACCEPT =
  ".pdf,.jpg,.jpeg,.png,.webp,.heic,.heif,application/pdf,image/jpeg,image/png,image/webp,image/heic";
const MAX_BYTES = 20 * 1024 * 1024;

interface Upload {
  key: string;
  name: string;
  size: number;
  id?: string;
  error?: string;
  errorCode?: string | null;
}

/** Live status and result of one uploaded document (polls while it runs). */
function UploadResult({ upload }: { upload: Upload }) {
  const { slug } = useOrg();
  const document = useQuery({
    ...documentQuery(slug, upload.id ?? ""),
    enabled: Boolean(upload.id),
  });
  const detail = document.data;
  return (
    <li className="flex flex-col gap-2 rounded-lg border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 flex-1 truncate font-medium">{upload.name}</span>
        <span className="text-xs text-muted-foreground">{formatBytes(upload.size)}</span>
        {!upload.id && !upload.error && (
          <span className="flex items-center gap-1 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" aria-hidden /> Uploading…
          </span>
        )}
        {detail && <StatusBadge status={detail.status} />}
        {detail && RUNNING.includes(detail.status) && (
          <Loader2 className="size-4 animate-spin text-muted-foreground" aria-label="Processing" />
        )}
        {upload.id && (
          <Link
            to="/o/$slug/documents/$documentId"
            params={{ slug, documentId: upload.id }}
            className="text-sm underline underline-offset-4"
          >
            Open
          </Link>
        )}
      </div>
      <ErrorNotice message={upload.error} code={upload.errorCode} />
      {detail?.error && <FormError message={`${detail.error.message} (${detail.error.code})`} />}
      {detail?.result?.data && (
        <details className="text-sm">
          <summary className="cursor-pointer text-muted-foreground">
            Result · {detail.template.name ?? detail.template.key}
            {detail.result.validation?.passed ? " · all checks pass" : " · some checks fail"}
          </summary>
          <pre className="mt-2 max-h-80 overflow-auto rounded-md bg-muted/40 p-3 text-xs">
            {toApiJson(detail.template_detail?.definition, detail.result.data)}
          </pre>
        </details>
      )}
    </li>
  );
}

/** Drag-and-drop uploads with a template picker (Appendix D → Upload / playground). */
function UploadPage() {
  const { slug } = useOrg();
  const templates = useQuery(templatesQuery(slug));
  const [template, setTemplate] = useState("");
  const [metadata, setMetadata] = useState("");
  const [uploads, setUploads] = useState<Upload[]>([]);
  const [dragging, setDragging] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const metadataId = useId();
  const orgDefault = templates.data?.find((candidate) => candidate.is_org_default);

  function patch(key: string, changes: Partial<Upload>) {
    setUploads((current) =>
      current.map((item) => (item.key === key ? { ...item, ...changes } : item)),
    );
  }

  async function send(file: File) {
    const key = `${Date.now()}-${Math.random()}`;
    setUploads((current) => [{ key, name: file.name, size: file.size }, ...current]);
    if (file.size > MAX_BYTES) {
      patch(key, { error: "The file is larger than 20 MB." });
      return;
    }
    const form = new FormData();
    if (template) {
      form.append("template", template);
    }
    if (metadata.trim()) {
      form.append("metadata", metadata.trim());
    }
    form.append("file", file, file.name);
    try {
      const accepted = unwrap(
        await api.POST("/api/internal/extractions", {
          params: orgHeader(slug),
          body: form as never,
          bodySerializer: (body: unknown) => body as FormData,
        }),
      );
      patch(key, { id: accepted.id });
    } catch (error) {
      patch(key, { error: errorMessage(error), errorCode: errorCode(error) });
    }
  }

  function accept(files: FileList | null) {
    setProblem(null);
    if (metadata.trim()) {
      try {
        const parsed: unknown = JSON.parse(metadata);
        if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
          throw new Error("not an object");
        }
      } catch {
        setProblem('Metadata must be a JSON object, for example {"batch": "B-7"}.');
        return;
      }
    }
    for (const file of Array.from(files ?? [])) {
      void send(file);
    }
  }

  function onDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    accept(event.dataTransfer.files);
  }

  return (
    <div className="flex max-w-3xl flex-col gap-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Upload</h1>
        <p className="text-sm text-muted-foreground">
          Try documents here and watch them process. PDF, JPEG, PNG, WEBP or HEIC; up to 20 MB and
          10 pages. Uploads are live and charged like API uploads.
        </p>
      </div>
      <Card>
        <CardHeader>
          <CardTitle>Options</CardTitle>
          <CardDescription>Applied to the next files you drop.</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-4 sm:grid-cols-2">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="upload-template">Template</Label>
            <NativeSelect
              id="upload-template"
              value={template}
              onChange={(event) => {
                setTemplate(event.target.value);
              }}
            >
              <option value="">
                Organization default{orgDefault ? ` (${orgDefault.name})` : ""}
              </option>
              {(templates.data ?? []).map((candidate) => (
                <option key={candidate.key} value={candidate.key}>
                  {candidate.name}
                </option>
              ))}
              <option value="auto">Classify automatically</option>
            </NativeSelect>
          </div>
          <div className="flex flex-col gap-1.5 sm:col-span-2">
            <Label htmlFor={metadataId}>Metadata (optional JSON object)</Label>
            <Textarea
              id={metadataId}
              value={metadata}
              placeholder='{"batch": "B-7"}'
              onChange={(event) => {
                setMetadata(event.target.value);
              }}
            />
          </div>
        </CardContent>
      </Card>
      <FormError message={problem} />
      <div
        role="region"
        aria-label="Drop files to upload"
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => {
          setDragging(false);
        }}
        onDrop={onDrop}
        className={cn(
          "flex flex-col items-center justify-center gap-3 rounded-lg border-2 border-dashed p-10 text-center",
          dragging ? "border-ring bg-accent" : "border-input",
        )}
      >
        <FileUp className="size-8 text-muted-foreground" aria-hidden />
        <p className="text-sm text-muted-foreground">Drop files here, or</p>
        <Button
          type="button"
          variant="outline"
          onClick={() => {
            input.current?.click();
          }}
        >
          Choose files
        </Button>
        <input
          ref={input}
          type="file"
          accept={ACCEPT}
          multiple
          className="sr-only"
          aria-label="Files to upload"
          onChange={(event) => {
            accept(event.target.files);
            event.target.value = "";
          }}
        />
      </div>
      {uploads.length > 0 && (
        <section aria-label="Uploads" className="flex flex-col gap-2">
          <h2 className="text-sm font-medium">This session</h2>
          <ul className="flex flex-col gap-2">
            {uploads.map((upload) => (
              <UploadResult key={upload.key} upload={upload} />
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
