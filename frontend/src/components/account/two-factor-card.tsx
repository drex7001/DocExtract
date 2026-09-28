import { useMutation, useQueryClient } from "@tanstack/react-query";
import QRCode from "qrcode";
import { type SubmitEvent, useEffect, useState } from "react";

import { api, unwrap } from "@/api/client";
import { Field, FormError, Notice } from "@/components/auth-page";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useSession } from "@/hooks/use-session";
import { errorMessage } from "@/lib/errors";
import { formText } from "@/lib/forms";

/** The otpauth URI as an SVG data URL (the CSP allows `img-src data:`). */
function useQrCode(uri: string | null) {
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    if (uri) {
      void QRCode.toString(uri, { type: "svg", margin: 1, width: 192 }).then((svg) => {
        if (!cancelled) {
          setSrc(`data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`);
        }
      });
    }
    return () => {
      cancelled = true;
    };
  }, [uri]);
  return uri ? src : null;
}

function RecoveryCodes({ codes }: { codes: string[] }) {
  return (
    <div className="flex flex-col gap-2">
      <Notice>
        Save these recovery codes somewhere safe. Each works once if you lose your phone. They are
        shown only now.
      </Notice>
      <ul
        aria-label="Recovery codes"
        className="grid grid-cols-2 gap-1 rounded-md border bg-muted/40 p-3 font-mono text-sm"
      >
        {codes.map((code) => (
          <li key={code}>{code}</li>
        ))}
      </ul>
    </div>
  );
}

export function TwoFactorCard() {
  const session = useSession();
  const queryClient = useQueryClient();
  const user = session.data?.user;
  const [setup, setSetup] = useState<{ secret: string; otpauth_uri: string } | null>(null);
  const [codes, setCodes] = useState<string[] | null>(null);
  const qr = useQrCode(setup?.otpauth_uri ?? null);
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["session"] });

  const start = useMutation({
    mutationFn: async (password: string | null) =>
      unwrap(await api.POST("/api/internal/me/totp/setup", { body: { password } })),
    onSuccess: setSetup,
  });
  const enable = useMutation({
    mutationFn: async (code: string) =>
      unwrap(await api.POST("/api/internal/me/totp/enable", { body: { code } })),
    onSuccess: async (result) => {
      setSetup(null);
      setCodes(result.recovery_codes);
      await refresh();
    },
  });
  const disable = useMutation({
    mutationFn: async (body: { code: string; password: string | null }) =>
      unwrap(await api.POST("/api/internal/me/totp/disable", { body })),
    onSuccess: async () => {
      setCodes(null);
      await refresh();
    },
  });

  if (!user) {
    return null;
  }

  function onStart(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const password = new FormData(event.currentTarget).get("totp_password");
    start.mutate(typeof password === "string" ? password : null);
  }

  function onEnable(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    enable.mutate(formText(new FormData(event.currentTarget), "totp_code"));
  }

  function onDisable(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const password = form.get("disable_password");
    disable.mutate({
      code: formText(form, "disable_code"),
      password: typeof password === "string" ? password : null,
    });
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          Two-factor authentication
          <Badge variant={user.totp_enabled ? "default" : "outline"}>
            {user.totp_enabled ? "On" : "Off"}
          </Badge>
        </CardTitle>
        <CardDescription>
          A code from an authenticator app is required after your password.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {codes && <RecoveryCodes codes={codes} />}

        {user.totp_enabled && (
          <form className="flex flex-col gap-4" onSubmit={onDisable} noValidate>
            <Field
              id="disable_code"
              label="Code from your app (to turn 2FA off)"
              autoComplete="one-time-code"
              required
            />
            {user.has_password && (
              <Field
                id="disable_password"
                label="Password"
                type="password"
                autoComplete="current-password"
                required
              />
            )}
            <FormError message={disable.error ? errorMessage(disable.error) : null} />
            <Button
              type="submit"
              variant="outline"
              className="self-start"
              disabled={disable.isPending}
            >
              Turn off two-factor authentication
            </Button>
          </form>
        )}

        {!user.totp_enabled && !setup && (
          <form className="flex flex-col gap-4" onSubmit={onStart} noValidate>
            {user.has_password && (
              <Field
                id="totp_password"
                label="Confirm your password"
                type="password"
                autoComplete="current-password"
                required
              />
            )}
            <FormError message={start.error ? errorMessage(start.error) : null} />
            <Button type="submit" className="self-start" disabled={start.isPending}>
              Set up two-factor authentication
            </Button>
          </form>
        )}

        {!user.totp_enabled && setup && (
          <form className="flex flex-col gap-4" onSubmit={onEnable} noValidate>
            <p className="text-sm">
              Scan this code with your authenticator app, then enter the 6-digit code it shows.
            </p>
            {qr && (
              <img
                src={qr}
                alt="QR code for your authenticator app"
                width={192}
                height={192}
                className="rounded-md border"
              />
            )}
            <p className="text-xs text-muted-foreground">
              Can't scan? Enter this key manually:{" "}
              <code className="font-mono break-all">{setup.secret}</code>
            </p>
            <Field
              id="totp_code"
              label="Authentication code"
              inputMode="numeric"
              autoComplete="one-time-code"
              required
            />
            <FormError message={enable.error ? errorMessage(enable.error) : null} />
            <Button type="submit" className="self-start" disabled={enable.isPending}>
              Turn on
            </Button>
          </form>
        )}
      </CardContent>
    </Card>
  );
}
