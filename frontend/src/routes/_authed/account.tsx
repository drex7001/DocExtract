import { createFileRoute } from "@tanstack/react-router";

import { PasswordCard } from "@/components/account/password-card";
import { ProfileCard } from "@/components/account/profile-card";
import { SessionsCard } from "@/components/account/sessions-card";
import { TwoFactorCard } from "@/components/account/two-factor-card";
import { AppShell } from "@/components/app-shell";

export const Route = createFileRoute("/_authed/account")({
  component: AccountPage,
});

function AccountPage() {
  return (
    <AppShell>
      <div className="flex max-w-2xl flex-col gap-6">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Your account</h1>
          <p className="text-sm text-muted-foreground">Profile, sign-in and security settings.</p>
        </div>
        <ProfileCard />
        <PasswordCard />
        <TwoFactorCard />
        <SessionsCard />
      </div>
    </AppShell>
  );
}
