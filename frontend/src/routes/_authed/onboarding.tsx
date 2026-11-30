import { useMutation, useQueryClient } from "@tanstack/react-query";
import { createFileRoute, useNavigate } from "@tanstack/react-router";
import type { SubmitEvent } from "react";

import { api, unwrap } from "@/api/client";
import { AuthPage, Field, FormError } from "@/components/auth-page";
import { SignOutButton } from "@/components/sign-out-button";
import { SignupSteps } from "@/components/signup-steps";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/errors";
import { formText } from "@/lib/forms";

export const Route = createFileRoute("/_authed/onboarding")({
  component: OnboardingPage,
});

function OnboardingPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const create = useMutation({
    mutationFn: async (name: string) =>
      unwrap(await api.POST("/api/internal/orgs", { body: { name } })),
    onSuccess: async (org) => {
      await queryClient.invalidateQueries({ queryKey: ["orgs"] });
      await navigate({ to: "/o/$slug", params: { slug: org.slug } });
    },
  });

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    create.mutate(formText(new FormData(event.currentTarget), "name"));
  }

  return (
    <AuthPage
      title="Create your organization"
      description="Documents, templates, API keys and members belong to an organization. You can invite your team next."
      steps={<SignupSteps current={2} />}
      footer={<SignOutButton variant="link" />}
    >
      <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
        <Field
          id="name"
          label="Organization name"
          placeholder="Acme Accounting"
          autoComplete="organization"
          required
        />
        <FormError message={create.error ? errorMessage(create.error) : null} />
        <Button type="submit" disabled={create.isPending}>
          Create organization
        </Button>
      </form>
      <p className="text-xs text-muted-foreground">
        Joining an existing organization? Open the invitation link from your email.
      </p>
    </AuthPage>
  );
}
