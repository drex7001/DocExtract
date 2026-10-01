import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import type { LibraryTemplateDetail, TemplateDefinition } from "@/api/client";
import { Button } from "@/components/ui/button";
import { useOrg } from "@/hooks/use-org";
import { templateVersionQuery } from "@/hooks/use-templates";
import { formatDateTime } from "@/lib/format";

function VersionDefinition({
  templateKey,
  version,
  builtIn,
  canLoad,
  onLoad,
}: {
  templateKey: string;
  version: number;
  builtIn: boolean;
  canLoad: boolean;
  onLoad: (definition: TemplateDefinition) => void;
}) {
  const { slug } = useOrg();
  const detail = useQuery(templateVersionQuery(slug, templateKey, version, builtIn));
  if (!detail.data) {
    return <p className="text-sm text-muted-foreground">Loading…</p>;
  }
  const definition = detail.data.definition;
  return (
    <div className="flex flex-col gap-2">
      {canLoad && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="self-start"
          onClick={() => {
            onLoad(definition);
          }}
        >
          Load v{version} into the editor
        </Button>
      )}
      <pre
        aria-label={`Definition of version ${version}`}
        className="max-h-96 overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs"
      >
        {JSON.stringify(definition, null, 2)}
      </pre>
    </div>
  );
}

/** Published versions (Appendix B.5): immutable; extractions keep the one they ran with. */
export function VersionHistory({
  template,
  canLoad,
  onLoad,
}: {
  template: LibraryTemplateDetail;
  canLoad: boolean;
  onLoad: (definition: TemplateDefinition) => void;
}) {
  const [open, setOpen] = useState<number | null>(null);
  if (template.history.length === 0) {
    return (
      <p className="text-sm text-muted-foreground">
        Not published yet. Publishing the draft creates version 1.
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-3">
      <p className="text-sm text-muted-foreground">
        Published versions never change. Documents keep the version they were extracted with, and
        API clients can pin one with <code>template_version</code>.
      </p>
      <ol className="flex flex-col divide-y rounded-lg border">
        {template.history.map((row) => (
          <li key={row.version} className="flex flex-col gap-2 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-sm">
                <span className="font-medium">v{row.version}</span>
                {row.version === template.version && (
                  <span className="text-muted-foreground"> · current</span>
                )}
                <span className="text-muted-foreground">
                  {" "}
                  · published {formatDateTime(row.published_at)}
                  {row.published_by ? ` by ${row.published_by}` : ""}
                </span>
              </div>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                aria-expanded={open === row.version}
                onClick={() => {
                  setOpen(open === row.version ? null : row.version);
                }}
              >
                {open === row.version ? "Hide" : "View"}
              </Button>
            </div>
            {open === row.version && (
              <VersionDefinition
                templateKey={template.key}
                version={row.version}
                builtIn={template.built_in}
                canLoad={canLoad}
                onLoad={onLoad}
              />
            )}
          </li>
        ))}
      </ol>
    </div>
  );
}
