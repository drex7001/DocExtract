import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import type { SubmitEvent } from "react";

import { api, orgHeader, unwrap } from "@/api/client";
import { Field, FormError, Notice } from "@/components/auth-page";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useOrg } from "@/hooks/use-org";
import { rememberOrg } from "@/hooks/use-session";
import { errorMessage } from "@/lib/errors";
import { formText } from "@/lib/forms";

/** Organization name and URL (`org:update`). */
export function GeneralCard() {
  const { org, slug, can } = useOrg();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const save = useMutation({
    mutationFn: async (body: { name: string; slug: string }) =>
      unwrap(await api.PATCH("/api/internal/org", { params: orgHeader(slug), body })),
    onSuccess: async (updated) => {
      await queryClient.invalidateQueries({ queryKey: ["orgs"] });
      queryClient.setQueryData(["org", updated.slug], updated);
      if (updated.slug !== slug) {
        rememberOrg(updated.slug);
        await navigate({ to: "/o/$slug/settings", params: { slug: updated.slug } });
      } else {
        await queryClient.invalidateQueries({ queryKey: ["org", slug] });
      }
    },
  });
  const editable = can("org:update");

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    save.mutate({ name: formText(form, "org-name"), slug: formText(form, "org-slug") });
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Organization</CardTitle>
        <CardDescription>The name members see and the address of its pages (/o/…).</CardDescription>
      </CardHeader>
      <CardContent>
        <form className="flex max-w-md flex-col gap-4" onSubmit={onSubmit} noValidate>
          <Field id="org-name" label="Name" defaultValue={org.name} disabled={!editable} required />
          <Field
            id="org-slug"
            label="URL"
            defaultValue={org.slug}
            disabled={!editable}
            hint="Lowercase letters, digits and dashes. Old links stop working when it changes."
            required
          />
          <FormError message={save.error ? errorMessage(save.error) : null} />
          {save.isSuccess && <Notice>Saved.</Notice>}
          {editable && (
            <Button type="submit" className="self-start" disabled={save.isPending}>
              Save
            </Button>
          )}
        </form>
      </CardContent>
    </Card>
  );
}
