import { useMutation } from "@tanstack/react-query";
import { Download } from "lucide-react";

import { api, orgHeader, unwrap } from "@/api/client";
import { FormError } from "@/components/auth-page";
import { Button } from "@/components/ui/button";
import { type DocumentFilters, filterParams } from "@/hooks/use-documents";
import { errorMessage } from "@/lib/errors";
import { attachmentName, saveBlob } from "@/lib/download";

type Format = "csv" | "xlsx";

/** Export the selected documents, or every document matching the filters (Appendix D). */
export function ExportButtons({
  slug,
  filters,
  selected,
}: {
  slug: string;
  filters: DocumentFilters;
  selected: string[];
}) {
  const exportFile = useMutation({
    mutationFn: async (format: Format) => {
      const { status, template, source, q, created_after, created_before } = filterParams(filters);
      const result = await api.POST("/api/internal/extractions/export", {
        params: orgHeader(slug),
        body: {
          format,
          ids: selected.length > 0 ? selected : null,
          filters: {
            status: status ?? null,
            template: template ?? null,
            source: source ?? null,
            q: q ?? null,
            created_after: created_after ?? null,
            created_before: created_before ?? null,
          },
        },
        parseAs: "blob",
      });
      const blob = unwrap(result);
      saveBlob(
        blob,
        attachmentName(result.response.headers.get("Content-Disposition"), `documents.${format}`),
      );
    },
  });
  const scope = selected.length > 0 ? `${selected.length} selected` : "all matching";

  return (
    <div className="flex flex-col items-end gap-2">
      <div className="flex gap-2">
        {(["csv", "xlsx"] as const).map((format) => (
          <Button
            key={format}
            variant="outline"
            size="sm"
            disabled={exportFile.isPending}
            onClick={() => {
              exportFile.mutate(format);
            }}
            title={`Export ${scope} documents as ${format.toUpperCase()}`}
          >
            <Download aria-hidden />
            {format.toUpperCase()}
          </Button>
        ))}
      </div>
      <FormError message={exportFile.isError ? errorMessage(exportFile.error) : null} />
    </div>
  );
}
