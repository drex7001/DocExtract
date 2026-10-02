import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createFileRoute, Link, redirect, useNavigate } from "@tanstack/react-router";
import { type SubmitEvent, useState } from "react";

import { api, unwrap } from "@/api/client";
import { AuthPage, Field, FormError, Notice } from "@/components/auth-page";
import { Button } from "@/components/ui/button";
import { metaQuery } from "@/hooks/use-meta";
import { sessionQuery } from "@/hooks/use-session";
import { errorCode, errorDetails, errorMessage } from "@/lib/errors";
import { fragmentParam, safeNext } from "@/lib/fragment";
import { browser } from "@/lib/navigate";
import { formText } from "@/lib/forms";

interface LoginSearch {
  next?: string;
}

export const Route = createFileRoute("/login")({
  validateSearch: (search: Record<string, unknown>): LoginSearch =>
    typeof search.next === "string" ? { next: search.next } : {},
  beforeLoad: async ({ context, search }) => {
    const session = await context.queryClient.query(sessionQuery);
    if (session.user) {
      throw redirect({ href: safeNext(search.next) });
    }
  },
  component: LoginPage,
});

const FRAGMENT_MESSAGES: Record<string, string> = {
  oidc_failed: "Single sign-on didn't work. Try again, or sign in with your password.",
  oidc_state: "Your sign-in attempt expired. Please try again.",
  oidc_cancelled: "Sign-in was cancelled.",
  oidc_account_exists:
    "An account with this email already exists. Sign in with your password to continue.",
  oidc_email_missing: "Your identity provider didn't share an email address with DocExtract.",
  oidc_provider_error: "The identity provider couldn't be reached. Try again in a moment.",
  sso_required: "Your organization requires single sign-on. Continue with SSO below.",
  sso_not_configured: "Single sign-on isn't set up for your organization.",
  sso_domain_not_verified:
    "Your email's domain isn't verified for this organization's single sign-on. Ask an admin.",
  saml_state: "Your single sign-on attempt expired or started elsewhere. Please try again.",
  saml_replayed: "That sign-in was already used. Please sign in again.",
  saml_expired: "The identity provider's answer expired. Check the clocks, then try again.",
  saml_denied: "Your identity provider didn't sign you in.",
  saml_email_missing: "Your identity provider didn't share an email address with DocExtract.",
  saml_unsupported:
    "Your identity provider sends encrypted assertions, which DocExtract doesn't accept.",
  plan_limit_reached: "Your organization has no seats left. Ask an owner to upgrade.",
};
const SAML_FAILURE = "Single sign-on didn't work. Ask your admin to check the SAML settings.";

/** Where an `sso_required` refusal says to sign in instead (a same-site path). */
function ssoUrl(error: unknown): string {
  const url = errorDetails(error).sso_url;
  return typeof url === "string" && url.startsWith("/") && !url.startsWith("//") ? url : "/login";
}

function LoginPage() {
  const { next } = Route.useSearch();
  const destination = safeNext(next);
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const meta = useQuery(metaQuery);
  const [step, setStep] = useState<"password" | "totp">(() =>
    fragmentParam("step") === "totp" ? "totp" : "password",
  );
  const [email, setEmail] = useState("");
  const [useRecoveryCode, setUseRecoveryCode] = useState(false);
  const fragmentError = fragmentParam("error");
  const [notice, setNotice] = useState<string | null>(() =>
    fragmentParam("notice") === "verify_email"
      ? "Check your inbox: confirm your email address, then sign in."
      : null,
  );

  async function finish() {
    await queryClient.invalidateQueries({ queryKey: ["session"] });
    await navigate({ href: destination });
  }

  const passwordLogin = useMutation({
    mutationFn: async (body: { email: string; password: string }) =>
      unwrap(await api.POST("/api/internal/auth/login", { body })),
    onSuccess: async (result) => {
      if (result.status === "totp_required") {
        setStep("totp");
        return;
      }
      await finish();
    },
  });

  const totpLogin = useMutation({
    mutationFn: async (value: string) =>
      unwrap(
        await api.POST("/api/internal/auth/login/totp", {
          body: useRecoveryCode ? { recovery_code: value } : { code: value },
        }),
      ),
    onSuccess: finish,
    onError: (error) => {
      if (errorCode(error) === "login_expired") {
        setStep("password");
      }
    },
  });

  const discover = useMutation({
    mutationFn: async (address: string) =>
      unwrap(await api.POST("/api/internal/auth/sso/discover", { body: { email: address } })),
    onSuccess: ({ redirect: target }) => {
      browser.assign(`${target}?next=${encodeURIComponent(destination)}`);
    },
  });

  const resend = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST("/api/internal/auth/verify-email/resend", { body: { email } })),
    onSuccess: () => {
      setNotice("We sent a new confirmation link. Check your inbox.");
    },
  });

  function onPasswordSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setNotice(null);
    passwordLogin.mutate({ email, password: formText(form, "password") });
  }

  function onTotpSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    totpLogin.mutate(formText(form, "code"));
  }

  if (step === "totp") {
    return (
      <AuthPage
        title="Two-factor authentication"
        description={
          useRecoveryCode
            ? "Enter one of your recovery codes."
            : "Enter the 6-digit code from your authenticator app."
        }
      >
        <form className="flex flex-col gap-4" onSubmit={onTotpSubmit} noValidate>
          <Field
            key={useRecoveryCode ? "recovery" : "totp"}
            id="code"
            label={useRecoveryCode ? "Recovery code" : "Authentication code"}
            autoComplete="one-time-code"
            inputMode={useRecoveryCode ? "text" : "numeric"}
            autoFocus
            required
          />
          <FormError message={totpLogin.error ? errorMessage(totpLogin.error) : null} />
          <Button type="submit" disabled={totpLogin.isPending}>
            Verify
          </Button>
          <Button
            type="button"
            variant="link"
            className="h-auto p-0"
            onClick={() => {
              setUseRecoveryCode(!useRecoveryCode);
            }}
          >
            {useRecoveryCode ? "Use your authenticator app" : "Use a recovery code instead"}
          </Button>
        </form>
      </AuthPage>
    );
  }

  const providers = meta.data?.oidc_providers ?? [];
  const loginError = passwordLogin.error;

  return (
    <AuthPage
      title="Sign in to DocExtract"
      description="Use your work email and password."
      footer={
        <>
          New to DocExtract?{" "}
          <Link
            to="/register"
            className="font-medium text-foreground underline-offset-4 hover:underline"
          >
            Create an account
          </Link>
        </>
      }
    >
      {fragmentError && (
        <FormError
          message={
            FRAGMENT_MESSAGES[fragmentError] ??
            (fragmentError.startsWith("saml_") ? SAML_FAILURE : FRAGMENT_MESSAGES.oidc_failed)
          }
        />
      )}
      {notice && <Notice>{notice}</Notice>}
      <form className="flex flex-col gap-4" onSubmit={onPasswordSubmit} noValidate>
        <Field
          id="email"
          label="Email"
          type="email"
          autoComplete="email"
          value={email}
          onChange={(event) => {
            setEmail(event.target.value);
          }}
          required
        />
        <Field
          id="password"
          label="Password"
          type="password"
          autoComplete="current-password"
          required
        />
        <FormError message={loginError ? errorMessage(loginError) : null} />
        {errorCode(loginError) === "sso_required" && (
          <Button asChild variant="outline">
            <a href={`${ssoUrl(loginError)}?next=${encodeURIComponent(destination)}`}>
              Continue with SSO
            </a>
          </Button>
        )}
        {errorCode(loginError) === "email_not_verified" && (
          <Button
            type="button"
            variant="outline"
            disabled={resend.isPending}
            onClick={() => {
              resend.mutate();
            }}
          >
            Resend confirmation email
          </Button>
        )}
        <Button type="submit" className="w-full" disabled={passwordLogin.isPending}>
          Sign in
        </Button>
        <Link
          to="/forgot-password"
          className="text-center text-sm text-muted-foreground hover:underline"
        >
          Forgot your password?
        </Link>
      </form>
      {(meta.data?.ee_features.includes("sso") ?? false) && (
        <div className="flex flex-col gap-2 border-t pt-4">
          <Button
            type="button"
            variant="outline"
            disabled={discover.isPending}
            onClick={() => {
              discover.mutate(email);
            }}
          >
            Sign in with SSO
          </Button>
          {discover.isError && (
            <FormError
              message={
                email
                  ? errorMessage(discover.error)
                  : "Enter your work email first, then choose single sign-on."
              }
            />
          )}
        </div>
      )}
      {providers.length > 0 && (
        <div className="flex flex-col gap-2 border-t pt-4">
          {providers.map((provider) => (
            <Button key={provider.id} asChild variant="outline">
              <a
                href={`/api/internal/auth/oidc/${provider.id}/start?next=${encodeURIComponent(destination)}`}
              >
                Continue with {provider.name}
              </a>
            </Button>
          ))}
        </div>
      )}
    </AuthPage>
  );
}
