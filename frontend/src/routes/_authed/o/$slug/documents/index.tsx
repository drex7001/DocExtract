import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { Search, Upload } from "lucide-react";
import { type SubmitEvent, useState } from "react";

import type { DocumentStatus } from "@/api/client";
import { FormError } from "@/components/auth-page";
import { ExportButtons } from "@/components/documents/export-buttons";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { type DocumentFilters, documentsQuery, templatesQuery } from "@/hooks/use-documents";
import { useOrg } from "@/hooks/use-org";
import { errorMessage } from "@/lib/errors";
import { formatDateTime } from "@/lib/format";
import { formText } from "@/lib/forms";
import { STATUS_LABELS, STATUSES } from "@/lib/status";

const DAY = /^\d{4}-\d{2}-\d{2}$/;

interface DocumentsSearch {
  status?: DocumentStatus;
  template?: string;
  source?: "api" | "dashboard";
  q?: string;
  from?: string;
  to?: string;
}

function text(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

export const Route = createFileRoute("/_authed/o/$slug/documents/")({
  validateSearch: (search: Record<string, unknown>): DocumentsSearch => ({
    status: STATUSES.find((status) => status === search.status),
    template: text(search.template),
    source: search.source === "api" || search.source === "dashboard" ? search.source : undefined,
    q: text(search.q),
    from: typeof search.from === "string" && DAY.test(search.from) ? search.from : undefined,
    to: typeof search.to === "string" && DAY.test(search.to) ? search.to : undefined,
  }),
  component: DocumentsPage,
});

function DocumentsPage() {
  const { slug, can } = useOrg();
  const search = Route.useSearch();
  const navigate = useNavigate({ from: Route.fullPath });
  const filters: DocumentFilters = {
    status: search.status ? [search.status] : undefined,
    template: search.template,
    source: search.source,
    q: search.q,
    from: search.from,
    to: search.to,
  };
  const documents = useInfiniteQuery(documentsQuery(slug, filters));
  const templates = useQuery(templatesQuery(slug));
  const [selected, setSelected] = useState<string[]>([]);
  const rows = documents.data?.pages.flatMap((page) => page.data) ?? [];
  const allSelected = rows.length > 0 && rows.every((row) => selected.includes(row.id));

  function update(changes: Partial<DocumentsSearch>) {
    setSelected([]);
    void navigate({ search: (previous) => ({ ...previous, ...changes }) });
  }

  function onSearch(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    update({ q: text(formText(new FormData(event.currentTarget), "q")) });
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Documents</h1>
          <p className="text-sm text-muted-foreground">
            Every document uploaded through the API or the dashboard.
          </p>
        </div>
        <div className="flex items-start gap-2">
          <ExportButtons slug={slug} filters={filters} selected={selected} />
          {can("documents:work") && (
            <Button asChild size="sm">
              <Link to="/o/$slug/upload" params={{ slug }}>
                <Upload aria-hidden />
                Upload
              </Link>
            </Button>
          )}
        </div>
      </div>

      <div className="flex flex-wrap items-end gap-3 rounded-lg border p-3">
        <form onSubmit={onSearch} className="flex min-w-60 flex-1 flex-col gap-1.5" role="search">
          <Label htmlFor="q">Search</Label>
          <div className="flex gap-2">
            <Input
              id="q"
              name="q"
              key={search.q ?? ""}
              defaultValue={search.q ?? ""}
              placeholder="File name, invoice number, vendor, total or ext_…"
            />
            <Button type="submit" variant="outline" size="icon" aria-label="Search">
              <Search aria-hidden />
            </Button>
          </div>
        </form>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="status">Status</Label>
          <NativeSelect
            id="status"
            value={search.status ?? ""}
            onChange={(event) => {
              update({ status: STATUSES.find((status) => status === event.target.value) });
            }}
          >
            <option value="">All statuses</option>
            {STATUSES.map((status) => (
              <option key={status} value={status}>
                {STATUS_LABELS[status]}
              </option>
            ))}
          </NativeSelect>
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="template">Template</Label>
          <NativeSelect
            id="template"
            value={search.template ?? ""}
            onChange={(event) => {
              update({ template: text(event.target.value) });
            }}
          >
            <option value="">All templates</option>
            {(templates.data ?? []).map((template) => (
              <option key={template.key} value={template.key}>
                {template.name}
              </option>
            ))}
            <option value="auto">Not classified yet</option>
          </NativeSelect>
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="source">Source</Label>
          <NativeSelect
            id="source"
            value={search.source ?? ""}
            onChange={(event) => {
              const value = event.target.value;
              update({ source: value === "api" || value === "dashboard" ? value : undefined });
            }}
          >
            <option value="">API and dashboard</option>
            <option value="api">API</option>
            <option value="dashboard">Dashboard</option>
          </NativeSelect>
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="from">From</Label>
          <Input
            id="from"
            type="date"
            value={search.from ?? ""}
            onChange={(event) => {
              update({ from: event.target.value || undefined });
            }}
          />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="to">To</Label>
          <Input
            id="to"
            type="date"
            value={search.to ?? ""}
            onChange={(event) => {
              update({ to: event.target.value || undefined });
            }}
          />
        </div>
      </div>

      {documents.isError && <FormError message={errorMessage(documents.error)} />}

      <div className="rounded-lg border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-8">
                <input
                  type="checkbox"
                  aria-label="Select all shown documents"
                  checked={allSelected}
                  onChange={() => {
                    setSelected(allSelected ? [] : rows.map((row) => row.id));
                  }}
                />
              </TableHead>
              <TableHead>File</TableHead>
              <TableHead>Status</TableHead>
              <TableHead>Template</TableHead>
              <TableHead className="text-right">Pages</TableHead>
              <TableHead>Source</TableHead>
              <TableHead>Uploaded</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((row) => (
              <TableRow
                key={row.id}
                data-state={selected.includes(row.id) ? "selected" : undefined}
              >
                <TableCell>
                  <input
                    type="checkbox"
                    aria-label={`Select ${row.file_name ?? row.id}`}
                    checked={selected.includes(row.id)}
                    onChange={() => {
                      setSelected((current) =>
                        current.includes(row.id)
                          ? current.filter((id) => id !== row.id)
                          : [...current, row.id],
                      );
                    }}
                  />
                </TableCell>
                <TableCell className="max-w-72">
                  <Link
                    to="/o/$slug/documents/$documentId"
                    params={{ slug, documentId: row.id }}
                    className="block truncate font-medium hover:underline"
                  >
                    {row.file_name ?? row.id}
                  </Link>
                  <span className="font-mono text-xs text-muted-foreground">{row.id}</span>
                </TableCell>
                <TableCell>
                  <StatusBadge status={row.status} />
                  {row.purged_at && (
                    <span className="ml-1 text-xs text-muted-foreground">purged</span>
                  )}
                </TableCell>
                <TableCell>
                  {row.template.name ?? row.template.key}
                  {row.template.version && (
                    <span className="text-muted-foreground"> v{row.template.version}</span>
                  )}
                </TableCell>
                <TableCell className="text-right tabular-nums">{row.pages ?? "—"}</TableCell>
                <TableCell className="capitalize">{row.source}</TableCell>
                <TableCell className="whitespace-nowrap">
                  {formatDateTime(row.created_at)}
                </TableCell>
              </TableRow>
            ))}
            {documents.isSuccess && rows.length === 0 && (
              <TableRow>
                <TableCell colSpan={7} className="py-8 text-center text-muted-foreground">
                  No documents match.
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </div>
      {documents.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
      {documents.hasNextPage && (
        <Button
          variant="outline"
          className="self-center"
          disabled={documents.isFetchingNextPage}
          onClick={() => {
            void documents.fetchNextPage();
          }}
        >
          Load more
        </Button>
      )}
    </div>
  );
}
