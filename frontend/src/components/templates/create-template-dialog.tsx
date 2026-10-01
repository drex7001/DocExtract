import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { type SubmitEvent, useState } from "react";

import { api, type LibraryTemplate, orgHeader, unwrap } from "@/api/client";
import { FormError } from "@/components/auth-page";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/select";
import { useOrg } from "@/hooks/use-org";
import { errorMessage } from "@/lib/errors";
import {
  blankDefinition,
  isValidKey,
  keyFromName,
  type StartFrom,
  startFromOf,
} from "@/lib/template-builder";

/** "New template" and "Duplicate": name, key and what to start from; opens the builder on success. */
export function CreateTemplateDialog({
  open,
  onOpenChange,
  library,
  initial = "blank",
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  library: LibraryTemplate[];
  initial?: StartFrom;
}) {
  const { slug } = useOrg();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const source = library.find((template) => startFromOf(template) === initial);
  const [name, setName] = useState(source ? `${source.name} (custom)` : "");
  const [key, setKey] = useState(source ? `${source.key}_custom` : "");
  const [keyEdited, setKeyEdited] = useState(source !== undefined);
  const [startFrom, setStartFrom] = useState<StartFrom>(initial);
  const copyable = library.filter((template) => template.version !== null);
  const replacesBuiltIn = library.some((template) => template.built_in && template.key === key);

  const create = useMutation({
    mutationFn: async () => {
      const copy = startFrom === "blank" ? null : startFrom.split(":");
      return unwrap(
        await api.POST("/api/internal/org/templates", {
          params: orgHeader(slug),
          body: copy
            ? { key, name, copy_of: { key: copy[1] ?? "", built_in: copy[0] === "builtin" } }
            : { key, definition: blankDefinition(name, key) },
        }),
      );
    },
    onSuccess: (detail) => {
      void queryClient.invalidateQueries({ queryKey: ["template-library", slug] });
      onOpenChange(false);
      void navigate({
        to: "/o/$slug/templates/$key",
        params: { slug, key: detail.key },
      });
    },
  });

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    create.mutate();
  }

  const keyProblem = key !== "" && !isValidKey(key);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
          <DialogHeader>
            <DialogTitle>{initial === "blank" ? "New template" : "Duplicate template"}</DialogTitle>
            <DialogDescription>
              The template starts as a draft. Nothing uses it until you publish it.
            </DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="template-name">Name</Label>
            <Input
              id="template-name"
              value={name}
              maxLength={200}
              required
              onChange={(event) => {
                setName(event.target.value);
                if (!keyEdited) {
                  setKey(keyFromName(event.target.value));
                }
              }}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="template-key">Key</Label>
            <Input
              id="template-key"
              value={key}
              maxLength={64}
              className="font-mono"
              aria-invalid={keyProblem || undefined}
              aria-describedby="template-key-help"
              onChange={(event) => {
                setKeyEdited(true);
                setKey(event.target.value);
              }}
            />
            <p id="template-key-help" className="text-xs text-muted-foreground">
              What API clients send as <code>template</code>: lower-case letters, digits and{" "}
              <code>_</code>, starting with a letter. It can't be changed later.
            </p>
            {replacesBuiltIn && (
              <p className="text-xs text-amber-700 dark:text-amber-400">
                Once published, this template replaces the built-in <code>{key}</code> for your
                organization.
              </p>
            )}
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="template-start">Start from</Label>
            <NativeSelect
              id="template-start"
              value={startFrom}
              onChange={(event) => {
                setStartFrom(event.target.value as StartFrom);
              }}
            >
              <option value="blank">A blank template</option>
              {copyable.map((template) => (
                <option key={startFromOf(template)} value={startFromOf(template)}>
                  {template.built_in ? "Built-in" : "Copy of"}: {template.name}
                </option>
              ))}
            </NativeSelect>
          </div>
          <FormError message={create.error ? errorMessage(create.error) : null} />
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              onClick={() => {
                onOpenChange(false);
              }}
            >
              Cancel
            </Button>
            <Button type="submit" disabled={create.isPending || !name.trim() || !isValidKey(key)}>
              Create draft
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
