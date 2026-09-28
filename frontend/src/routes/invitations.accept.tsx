import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { type SubmitEvent, useState } from "react";

import { api, unwrap } from "@/api/client";
import { AuthPage, Field, FormError, Notice } from "@/components/auth-page";
import { Button } from "@/components/ui/button";
import { useSession } from "@/hooks/use-session";
import { errorMessage } from "@/lib/errors";
import { fragmentParam } from "@/lib/fragment";
import { formText } from "@/lib/forms";

export const Route = createFileRoute("/invitations/accept")({
  component: AcceptInvitationPage,
});

const PENDING_KEY = "docextract.pendingInvitation";

/** The token survives a detour through sign-in (the fragment is lost on redirects). */
function invitationToken(): string | null {
  const fromLink = fragmentParam("token");
  try {
    if (fromLink) {
      sessionStorage.setItem(PENDING_KEY, fromLink);
      return fromLink;
    }
    return sessionStorage.getItem(PENDING_KEY);
  } catch {
    return fromLink;
  }
}

function forgetInvitation() {
  try {
    sessionStorage.removeItem(PENDING_KEY);
  } catch {
    // nothing stored
  }
}

function AcceptInvitationPage() {
  const [token] = useState(invitationToken);
  const session = useSession();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const preview = useQuery({
    queryKey: ["invitation", token],
    queryFn: async () =>
      unwrap(await api.POST("/api/internal/invitations/inspect", { body: { token: token ?? "" } })),
    enabled: token !== null,
    retry: false,
  });

  async function joined(slug: string) {
    forgetInvitation();
    await queryClient.invalidateQueries();
    await navigate({ to: "/o/$slug", params: { slug } });
  }

  const accept = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST("/api/internal/invitations/accept", { body: { token: token ?? "" } })),
    onSuccess: (result) => joined(result.organization.slug),
  });
  const acceptNew = useMutation({
    mutationFn: async (body: { name: string; password: string }) =>
      unwrap(
        await api.POST("/api/internal/invitations/accept-new", {
          body: { token: token ?? "", ...body },
        }),
      ),
    onSuccess: (result) => joined(result.organization.slug),
  });
  const signOut = useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/internal/auth/logout")),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["session"] }),
  });

  if (token === null) {
    return (
      <AuthPage title="Invitation">
        <FormError message="This link is incomplete. Open the link from the invitation email again." />
      </AuthPage>
    );
  }
  if (preview.isError) {
    return (
      <AuthPage title="Invitation">
        <FormError message={errorMessage(preview.error)} />
        <Button asChild variant="outline">
          <Link to="/">Go to DocExtract</Link>
        </Button>
      </AuthPage>
    );
  }
  if (!preview.data || session.isPending) {
    return (
      <AuthPage title="Invitation">
        <Notice>Loading the invitation…</Notice>
      </AuthPage>
    );
  }

  const invitation = preview.data;
  const user = session.data?.user ?? null;
  const description = (
    <>
      {invitation.invited_by ? `${invitation.invited_by} invited you` : "You're invited"} to join{" "}
      <strong>{invitation.organization_name}</strong> as <strong>{invitation.role}</strong>.
    </>
  );

  if (user) {
    if (user.email !== invitation.email) {
      return (
        <AuthPage title="Join an organization" description={description}>
          <Notice>
            This invitation is for <strong>{invitation.email}</strong>, but you're signed in as{" "}
            <strong>{user.email}</strong>.
          </Notice>
          <Button
            variant="outline"
            onClick={() => {
              signOut.mutate();
            }}
          >
            Sign out and switch account
          </Button>
        </AuthPage>
      );
    }
    return (
      <AuthPage title="Join an organization" description={description}>
        <FormError message={accept.error ? errorMessage(accept.error) : null} />
        <Button
          disabled={accept.isPending}
          onClick={() => {
            accept.mutate();
          }}
        >
          Join {invitation.organization_name}
        </Button>
      </AuthPage>
    );
  }

  if (invitation.account_exists) {
    return (
      <AuthPage title="Join an organization" description={description}>
        <Notice>
          Sign in as <strong>{invitation.email}</strong> to accept.
        </Notice>
        <Button asChild>
          <Link to="/login" search={{ next: "/invitations/accept" }}>
            Sign in
          </Link>
        </Button>
      </AuthPage>
    );
  }

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    acceptNew.mutate({ name: formText(form, "name"), password: formText(form, "password") });
  }

  return (
    <AuthPage title="Join an organization" description={description}>
      <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
        <Field id="email" label="Email" value={invitation.email} readOnly disabled />
        <Field id="name" label="Your name" autoComplete="name" required />
        <Field
          id="password"
          label="Choose a password"
          type="password"
          autoComplete="new-password"
          hint="At least 10 characters."
          required
        />
        <FormError message={acceptNew.error ? errorMessage(acceptNew.error) : null} />
        <Button type="submit" disabled={acceptNew.isPending}>
          Create account and join
        </Button>
      </form>
    </AuthPage>
  );
}
