import { useMutation } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import { type SubmitEvent, useState } from "react";

import { api, unwrap } from "@/api/client";
import { AuthPage, Field, FormError, Notice } from "@/components/auth-page";
import { SignupSteps } from "@/components/signup-steps";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/errors";
import { formText } from "@/lib/forms";

export const Route = createFileRoute("/register")({
  component: RegisterPage,
});

function RegisterPage() {
  const [sentTo, setSentTo] = useState<string | null>(null);
  const register = useMutation({
    mutationFn: async (body: { name: string; email: string; password: string }) =>
      unwrap(await api.POST("/api/internal/auth/register", { body })),
    onSuccess: (_result, body) => {
      setSentTo(body.email);
    },
  });

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    register.mutate({
      name: formText(form, "name"),
      email: formText(form, "email"),
      password: formText(form, "password"),
    });
  }

  if (sentTo) {
    return (
      <AuthPage title="Check your email" steps={<SignupSteps current={1} />}>
        <Notice>
          We sent a confirmation link to <strong>{sentTo}</strong>. Open it to activate your
          account, then sign in and set up your organization.
        </Notice>
        <Button asChild variant="outline">
          <Link to="/login">Back to sign in</Link>
        </Button>
      </AuthPage>
    );
  }

  return (
    <AuthPage
      title="Create your account"
      description="You'll create or join an organization next."
      steps={<SignupSteps current={0} />}
      footer={
        <>
          Already have an account?{" "}
          <Link
            to="/login"
            className="font-medium text-foreground underline-offset-4 hover:underline"
          >
            Sign in
          </Link>
        </>
      }
    >
      <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
        <Field id="name" label="Your name" autoComplete="name" required />
        <Field id="email" label="Work email" type="email" autoComplete="email" required />
        <Field
          id="password"
          label="Password"
          type="password"
          autoComplete="new-password"
          hint="At least 10 characters. A few random words work well."
          required
        />
        <FormError message={register.error ? errorMessage(register.error) : null} />
        <Button type="submit" disabled={register.isPending}>
          Create account
        </Button>
      </form>
    </AuthPage>
  );
}
