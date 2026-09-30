import { useInfiniteQuery } from "@tanstack/react-query";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { useEffect, useState } from "react";

import { FormError } from "@/components/auth-page";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { documentsQuery } from "@/hooks/use-documents";
import { useOrg } from "@/hooks/use-org";
import { errorMessage } from "@/lib/errors";
import { formatDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/_authed/o/$slug/review")({
  component: ReviewQueuePage,
});

const REASONS: Record<string, string> = {
  validation_failed: "Validation failed",
  missing_required: "Required field missing",
  review_always: "Review required by settings",
};

/** `needs_review` documents, oldest first; J/K move, Enter opens (Appendix D → Review queue). */
function ReviewQueuePage() {
  const { slug } = useOrg();
  const navigate = useNavigate();
  const queue = useInfiniteQuery(documentsQuery(slug, { status: ["needs_review"] }, "oldest", 50));
  const rows = queue.data?.pages.flatMap((page) => page.data) ?? [];
  const [active, setActive] = useState(0);
  const current = rows[Math.min(active, rows.length - 1)];

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.metaKey || event.ctrlKey || event.altKey) {
        return;
      }
      const target = event.target;
      if (
        target instanceof HTMLElement &&
        ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)
      ) {
        return;
      }
      const key = event.key.toLowerCase();
      if (key === "j") {
        setActive((index) => Math.min(index + 1, Math.max(rows.length - 1, 0)));
      } else if (key === "k") {
        setActive((index) => Math.max(index - 1, 0));
      } else if ((key === "enter" || key === "o") && current) {
        event.preventDefault();
        void navigate({
          to: "/o/$slug/documents/$documentId",
          params: { slug, documentId: current.id },
          search: { queue: true },
        });
      }
    }
    globalThis.addEventListener("keydown", onKey);
    return () => {
      globalThis.removeEventListener("keydown", onKey);
    };
  }, [rows.length, current, navigate, slug]);

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Review queue</h1>
          <p className="text-sm text-muted-foreground">
            Documents waiting for a person, oldest first. <kbd>J</kbd>/<kbd>K</kbd> move,{" "}
            <kbd>Enter</kbd> opens; in a document <kbd>A</kbd> approves and moves on, <kbd>E</kbd>{" "}
            jumps to the first failing field.
          </p>
        </div>
        {rows[0] && (
          <Button asChild>
            <Link
              to="/o/$slug/documents/$documentId"
              params={{ slug, documentId: rows[0].id }}
              search={{ queue: true }}
            >
              Start reviewing
            </Link>
          </Button>
        )}
      </div>
      {queue.isError && <FormError message={errorMessage(queue.error)} />}
      <div className="rounded-lg border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>File</TableHead>
              <TableHead>Template</TableHead>
              <TableHead>Why</TableHead>
              <TableHead>Waiting since</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((row, index) => (
              <TableRow
                key={row.id}
                aria-selected={row.id === current?.id}
                className={cn(row.id === current?.id && "bg-accent")}
                onMouseEnter={() => {
                  setActive(index);
                }}
              >
                <TableCell className="max-w-72">
                  <Link
                    to="/o/$slug/documents/$documentId"
                    params={{ slug, documentId: row.id }}
                    search={{ queue: true }}
                    className="block truncate font-medium hover:underline"
                  >
                    {row.file_name ?? row.id}
                  </Link>
                </TableCell>
                <TableCell>{row.template.name ?? row.template.key}</TableCell>
                <TableCell>
                  {row.review_reasons.map((reason) => REASONS[reason] ?? reason).join(", ")}
                </TableCell>
                <TableCell className="whitespace-nowrap">
                  {formatDateTime(row.completed_at ?? row.created_at)}
                </TableCell>
              </TableRow>
            ))}
            {queue.isSuccess && rows.length === 0 && (
              <TableRow>
                <TableCell colSpan={4} className="py-8 text-center text-muted-foreground">
                  Nothing to review. New documents that need a person appear here.
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </div>
      {queue.hasNextPage && (
        <Button
          variant="outline"
          className="self-center"
          disabled={queue.isFetchingNextPage}
          onClick={() => {
            void queue.fetchNextPage();
          }}
        >
          Load more
        </Button>
      )}
    </div>
  );
}
