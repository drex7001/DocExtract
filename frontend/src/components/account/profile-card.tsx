import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { SubmitEvent } from "react";

import { api, unwrap } from "@/api/client";
import { Field, FormError, Notice } from "@/components/auth-page";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useSession } from "@/hooks/use-session";
import { errorMessage } from "@/lib/errors";
import { formText } from "@/lib/forms";

export function ProfileCard() {
  const session = useSession();
  const queryClient = useQueryClient();
  const user = session.data?.user;
  const save = useMutation({
    mutationFn: async (name: string) =>
      unwrap(await api.PATCH("/api/internal/me", { body: { name } })),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["session"] }),
  });

  if (!user) {
    return null;
  }

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    save.mutate(formText(new FormData(event.currentTarget), "name"));
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Profile</CardTitle>
        <CardDescription>{user.email}</CardDescription>
      </CardHeader>
      <CardContent>
        <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
          <Field id="name" label="Name" defaultValue={user.name} autoComplete="name" required />
          <FormError message={save.error ? errorMessage(save.error) : null} />
          {save.isSuccess && <Notice>Saved.</Notice>}
          <Button type="submit" className="self-start" disabled={save.isPending}>
            Save
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}
