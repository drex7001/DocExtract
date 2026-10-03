import { useQuery } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import { useState } from "react";

import { api, unwrap } from "@/api/client";
import { AuthPage, FormError, Notice } from "@/components/auth-page";
import { SignupSteps } from "@/components/signup-steps";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/errors";
import { fragmentParam } from "@/lib/fragment";

export const Route = createFileRoute("/verify-email")({
  component: VerifyEmailPage,
});

function VerifyEmailPage() {
  const [token] = useState(() => fragmentParam("token"));
  // A query (not an effect) so React's double render in development sends the one-time token once.
  const verification = useQuery({
    queryKey: ["verify-email", token],
    queryFn: async () =>
      unwrap(await api.POST("/api/internal/auth/verify-email", { body: { token: token ?? "" } })),
    enabled: token !== null,
    retry: false,
    staleTime: Infinity,
    gcTime: Infinity,
  });

  return (
    <AuthPage
      title="Confirm your email"
      steps={<SignupSteps current={verification.isSuccess ? 2 : 1} />}
    >
      {token === null && (
        <FormError message="This link is incomplete. Open the link from the email again." />
      )}
      {verification.isPending && token !== null && <Notice>Confirming…</Notice>}
      {verification.isError && <FormError message={errorMessage(verification.error)} />}
      {verification.isSuccess && (
        <Notice>Your email address is confirmed. Sign in to set up your organization.</Notice>
      )}
      <Button asChild variant={verification.isSuccess ? "default" : "outline"}>
        <Link to="/login">Go to sign in</Link>
      </Button>
    </AuthPage>
  );
}
