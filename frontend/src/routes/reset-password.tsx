import { useMutation } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import { type SubmitEvent, useState } from "react";

import { api, unwrap } from "@/api/client";
import { AuthPage, Field, FormError, Notice } from "@/components/auth-page";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/errors";
import { fragmentParam } from "@/lib/fragment";
import { formText } from "@/lib/forms";

export const Route = createFileRoute("/reset-password")({
  component: ResetPasswordPage,
});

function ResetPasswordPage() {
  const [token] = useState(() => fragmentParam("token"));
  const [mismatch, setMismatch] = useState(false);
  const reset = useMutation({
    mutationFn: async (password: string) =>
      unwrap(
        await api.POST("/api/internal/auth/password/reset", {
          body: { token: token ?? "", password },
        }),
      ),
  });

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const password = formText(form, "password");
    const confirmation = formText(form, "confirm");
    setMismatch(password !== confirmation);
    if (password === confirmation) {
      reset.mutate(password);
    }
  }

  if (reset.isSuccess) {
    return (
      <AuthPage title="Password changed">
        <Notice>Your password is updated and every other session was signed out.</Notice>
        <Button asChild>
          <Link to="/login">Sign in</Link>
        </Button>
      </AuthPage>
    );
  }

  return (
    <AuthPage title="Choose a new password">
      {token === null ? (
        <FormError message="This link is incomplete. Open the link from the email again." />
      ) : (
        <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
          <Field
            id="password"
            label="New password"
            type="password"
            autoComplete="new-password"
            hint="At least 10 characters."
            required
          />
          <Field
            id="confirm"
            label="Repeat the new password"
            type="password"
            autoComplete="new-password"
            required
          />
          <FormError
            message={
              mismatch
                ? "The passwords don't match."
                : reset.error
                  ? errorMessage(reset.error)
                  : null
            }
          />
          <Button type="submit" disabled={reset.isPending}>
            Save new password
          </Button>
        </form>
      )}
    </AuthPage>
  );
}
