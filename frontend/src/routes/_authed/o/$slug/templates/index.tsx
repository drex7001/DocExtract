import { useQuery } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import { Copy, Plus } from "lucide-react";
import { useState } from "react";

import type { LibraryTemplate } from "@/api/client";
import { FormError } from "@/components/auth-page";
import { PlanNotice } from "@/components/billing/error-notice";
import { CreateTemplateDialog } from "@/components/templates/create-template-dialog";
import { TemplateBadges } from "@/components/templates/template-badges";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useOrg } from "@/hooks/use-org";
import { templateLibraryQuery } from "@/hooks/use-templates";
import { errorMessage } from "@/lib/errors";
import { formatDateTime } from "@/lib/format";
import { planAllows } from "@/lib/plan";
import { type StartFrom, startFromOf } from "@/lib/template-builder";

export const Route = createFileRoute("/_authed/o/$slug/templates/")({
  component: TemplatesPage,
});

function versionLabel(template: LibraryTemplate): string {
  if (template.version === null) {
    return "Draft, never published";
  }
  return template.has_draft ? `v${template.version} · draft pending` : `v${template.version}`;
}

/** Templates (Appendix D): the organization's own templates, then the built-in gallery. */
function TemplatesPage() {
  const { org, slug, can } = useOrg();
  const [showArchived, setShowArchived] = useState(false);
  const library = useQuery(templateLibraryQuery(slug, showArchived));
  const [creating, setCreating] = useState<StartFrom | null>(null);
  const manage = can("templates:manage");
  const customAllowed = planAllows(org, "custom_templates");
  const all = library.data ?? [];
  const ours = all.filter((template) => !template.built_in);
  const builtIns = all.filter((template) => template.built_in);

  return (
    <div className="flex max-w-6xl flex-col gap-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Templates</h1>
          <p className="text-sm text-muted-foreground">
            The fields extracted from each kind of document, the checks they must pass, and when a
            person reviews them.
          </p>
        </div>
        {manage && (
          <Button
            disabled={!customAllowed}
            onClick={() => {
              setCreating("blank");
            }}
          >
            <Plus aria-hidden />
            New template
          </Button>
        )}
      </div>
      {manage && !customAllowed && (
        <PlanNotice>
          Custom templates come with paid plans; the built-in templates are always available.
        </PlanNotice>
      )}
      {library.isError && <FormError message={errorMessage(library.error)} />}

      <section aria-labelledby="own-templates" className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 id="own-templates" className="text-lg font-semibold">
            Your templates
          </h2>
          <label className="flex items-center gap-2 text-sm text-muted-foreground">
            <input
              type="checkbox"
              checked={showArchived}
              onChange={(event) => {
                setShowArchived(event.target.checked);
              }}
            />
            Show archived
          </label>
        </div>
        {library.data && ours.length === 0 ? (
          <p className="rounded-lg border border-dashed p-6 text-sm text-muted-foreground">
            No templates of your own yet.{" "}
            {manage
              ? "Duplicate a built-in below to customize it, or start a new one."
              : "Members who build templates can add them."}
          </p>
        ) : (
          <div className="overflow-x-auto rounded-lg border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Name</TableHead>
                  <TableHead>Key</TableHead>
                  <TableHead>Version</TableHead>
                  <TableHead className="text-right">Fields</TableHead>
                  <TableHead>Updated</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {ours.map((template) => (
                  <TableRow key={template.key}>
                    <TableCell>
                      <div className="flex flex-col gap-1">
                        <Link
                          to="/o/$slug/templates/$key"
                          params={{ slug, key: template.key }}
                          className="font-medium underline-offset-4 hover:underline"
                        >
                          {template.name}
                        </Link>
                        <TemplateBadges template={template} />
                      </div>
                    </TableCell>
                    <TableCell>
                      <code className="text-xs">{template.key}</code>
                    </TableCell>
                    <TableCell className="text-sm">{versionLabel(template)}</TableCell>
                    <TableCell className="text-right tabular-nums">
                      {template.field_count}
                    </TableCell>
                    <TableCell className="text-sm text-muted-foreground">
                      {formatDateTime(template.updated_at)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </section>

      <section aria-labelledby="builtin-templates" className="flex flex-col gap-3">
        <div>
          <h2 id="builtin-templates" className="text-lg font-semibold">
            Built-in templates
          </h2>
          <p className="text-sm text-muted-foreground">
            Ready to use and kept up to date. Duplicate one to change its fields or rules.
          </p>
        </div>
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {builtIns.map((template) => (
            <Card
              key={template.key}
              role="article"
              aria-label={template.name}
              className="flex flex-col"
            >
              <CardHeader>
                <CardTitle className="text-base">{template.name}</CardTitle>
                <CardDescription className="line-clamp-4">{template.description}</CardDescription>
              </CardHeader>
              <CardContent className="mt-auto flex flex-col gap-3">
                <p className="text-xs text-muted-foreground">
                  <code>{template.key}</code> · v{template.version} · {template.field_count} fields
                </p>
                <TemplateBadges template={template} />
                <div className="flex flex-wrap gap-2">
                  <Button asChild variant="outline" size="sm">
                    <Link
                      to="/o/$slug/templates/$key"
                      params={{ slug, key: template.key }}
                      search={{ builtIn: true }}
                    >
                      View
                    </Link>
                  </Button>
                  {manage && (
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => {
                        setCreating(startFromOf(template));
                      }}
                    >
                      <Copy aria-hidden />
                      Duplicate
                    </Button>
                  )}
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      </section>

      {creating !== null && (
        <CreateTemplateDialog
          open
          onOpenChange={(open) => {
            if (!open) {
              setCreating(null);
            }
          }}
          library={all}
          initial={creating}
        />
      )}
    </div>
  );
}
