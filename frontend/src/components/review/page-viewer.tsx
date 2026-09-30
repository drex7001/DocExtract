import { RotateCw, ZoomIn, ZoomOut } from "lucide-react";
import { useState } from "react";

import type { DocumentFiles } from "@/api/client";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const ZOOMS = [0.5, 0.75, 1, 1.25, 1.5, 2, 3];

/** Page images of a document: thumbnails, zoom and rotation (Appendix D → Document review). */
export function PageViewer({
  files,
  loading,
  emptyMessage,
}: {
  files: DocumentFiles | undefined;
  loading: boolean;
  emptyMessage: string;
}) {
  const pages = files?.pages ?? [];
  const [current, setCurrent] = useState(1);
  const [zoom, setZoom] = useState(2); // index into ZOOMS: 100 %
  const [rotation, setRotation] = useState(0);
  const page = pages.find((candidate) => candidate.number === current) ?? pages[0];
  const scale = ZOOMS[zoom] ?? 1;

  if (pages.length === 0 || !page) {
    return (
      <div className="flex min-h-64 items-center justify-center rounded-lg border bg-muted/30 p-6 text-center text-sm text-muted-foreground">
        {loading ? "Loading pages…" : emptyMessage}
      </div>
    );
  }

  return (
    <section aria-label="Pages" className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-1">
        <span className="mr-auto text-sm text-muted-foreground">
          Page {page.number} of {pages.length}
        </span>
        <Button
          variant="outline"
          size="icon"
          aria-label="Zoom out"
          disabled={zoom === 0}
          onClick={() => {
            setZoom((value) => Math.max(0, value - 1));
          }}
        >
          <ZoomOut aria-hidden />
        </Button>
        <span className="w-12 text-center text-xs tabular-nums">{Math.round(scale * 100)} %</span>
        <Button
          variant="outline"
          size="icon"
          aria-label="Zoom in"
          disabled={zoom === ZOOMS.length - 1}
          onClick={() => {
            setZoom((value) => Math.min(ZOOMS.length - 1, value + 1));
          }}
        >
          <ZoomIn aria-hidden />
        </Button>
        <Button
          variant="outline"
          size="icon"
          aria-label="Rotate"
          onClick={() => {
            setRotation((value) => (value + 90) % 360);
          }}
        >
          <RotateCw aria-hidden />
        </Button>
      </div>
      <div className="flex gap-2">
        {pages.length > 1 && (
          <ol aria-label="Thumbnails" className="flex w-16 shrink-0 flex-col gap-2">
            {pages.map((thumb) => (
              <li key={thumb.number}>
                <button
                  type="button"
                  aria-label={`Page ${thumb.number}`}
                  aria-current={thumb.number === page.number ? "page" : undefined}
                  onClick={() => {
                    setCurrent(thumb.number);
                  }}
                  className={cn(
                    "block overflow-hidden rounded border bg-white",
                    thumb.number === page.number && "ring-2 ring-ring",
                  )}
                >
                  <img src={thumb.url} alt="" loading="lazy" className="w-full" />
                </button>
              </li>
            ))}
          </ol>
        )}
        <div className="h-[70svh] min-w-0 flex-1 overflow-auto rounded-lg border bg-muted/40 p-2">
          <img
            src={page.url}
            alt={`Page ${page.number}`}
            className="mx-auto block max-w-none bg-white shadow-sm transition-transform"
            style={{ width: `${scale * 100}%`, transform: `rotate(${rotation}deg)` }}
          />
        </div>
      </div>
    </section>
  );
}
