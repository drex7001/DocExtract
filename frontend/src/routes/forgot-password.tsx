import { useMutation } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import type { SubmitEvent } from "react";

import { api, unwrap } from "@/api/client";
import { AuthPage, Field, FormError, Notice } from "@/components/auth-page";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/errors";
import { formText } from "@/lib/forms";

export const Route = createFileRoute("/forgot-password")({
  component: ForgotPasswordPage,
});

function ForgotPasswordPage() {
  const request = useMutation({
    mutationFn: async (email: string) =>
      unwrap(await api.POST("/api/internal/auth/password/forgot", { body: { email } })),
  });

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    request.mutate(formText(new FormData(event.currentTarget), "email"));
  }

  return (
    <AuthPage
      title="Reset your password"
      description="We'll email you a link to choose a new password."
      footer={
        <Link to="/login" className="hover:underline">
          Back to sign in
        </Link>
      }
    >
      {request.isSuccess ? (
        <Notice>
          If an account exists for that address, a reset link is on its way. It expires in 1 hour.
        </Notice>
      ) : (
        <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
          <Field id="email" label="Email" type="email" autoComplete="email" required />
          <FormError message={request.error ? errorMessage(request.error) : null} />
          <Button type="submit" disabled={request.isPending}>
            Send reset link
          </Button>
        </form>
      )}
    </AuthPage>
  );
}
