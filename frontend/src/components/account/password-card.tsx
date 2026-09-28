import { useMutation } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import type { SubmitEvent } from "react";

import { api, unwrap } from "@/api/client";
import { Field, FormError, Notice } from "@/components/auth-page";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useSession } from "@/hooks/use-session";
import { errorMessage } from "@/lib/errors";
import { formText } from "@/lib/forms";

export function PasswordCard() {
  const session = useSession();
  const change = useMutation({
    mutationFn: async (body: { current_password: string; new_password: string }) =>
      unwrap(await api.POST("/api/internal/me/password", { body })),
  });
  const user = session.data?.user;
  if (!user) {
    return null;
  }

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    change.mutate(
      {
        current_password: formText(form, "current_password"),
        new_password: formText(form, "new_password"),
      },
      {
        onSuccess: () => {
          formElement.reset();
        },
      },
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Password</CardTitle>
        <CardDescription>Changing it signs out all your other sessions.</CardDescription>
      </CardHeader>
      <CardContent>
        {user.has_password ? (
          <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
            <Field
              id="current_password"
              label="Current password"
              type="password"
              autoComplete="current-password"
              required
            />
            <Field
              id="new_password"
              label="New password"
              type="password"
              autoComplete="new-password"
              hint="At least 10 characters."
              required
            />
            <FormError message={change.error ? errorMessage(change.error) : null} />
            {change.isSuccess && <Notice>Password changed.</Notice>}
            <Button type="submit" className="self-start" disabled={change.isPending}>
              Change password
            </Button>
          </form>
        ) : (
          <p className="text-sm text-muted-foreground">
            You sign in with single sign-on. To add a password, use{" "}
            <Link to="/forgot-password" className="underline">
              “Forgot your password”
            </Link>{" "}
            — it proves you control this email address.
          </p>
        )}
      </CardContent>
    </Card>
  );
}
