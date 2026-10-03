import { Link } from "@tanstack/react-router";
import type { ComponentProps, ReactNode } from "react";

import { BrandMark } from "@/components/brand-mark";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";

/** Centered card used by the signed-out pages (login, register, password reset, invitations). */
export function AuthPage({
  title,
  description,
  children,
  footer,
  steps,
}: {
  title: string;
  description?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  /** Progress through sign-up (`SignupSteps`), shown above the card. */
  steps?: ReactNode;
}) {
  return (
    <main className="flex min-h-svh flex-col items-center justify-center gap-4 bg-muted/40 p-6">
      <Link to="/" className="flex items-center gap-2 text-lg font-semibold tracking-tight">
        <BrandMark className="size-5" />
        DocExtract
      </Link>
      {steps}
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle className="text-xl">{title}</CardTitle>
          {description && <CardDescription>{description}</CardDescription>}
        </CardHeader>
        <CardContent className="flex flex-col gap-4">{children}</CardContent>
      </Card>
      {footer && <div className="text-sm text-muted-foreground">{footer}</div>}
    </main>
  );
}

export function Field({
  id,
  label,
  hint,
  className,
  ...props
}: ComponentProps<"input"> & { id: string; label: string; hint?: string }) {
  return (
    <div className={cn("flex flex-col gap-2", className)}>
      <Label htmlFor={id}>{label}</Label>
      <Input id={id} name={id} {...props} />
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
    </div>
  );
}

export function FormError({ message }: { message: string | null | undefined }) {
  if (!message) {
    return null;
  }
  return (
    <p
      role="alert"
      className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-sm text-destructive"
    >
      {message}
    </p>
  );
}

export function Notice({ children }: { children: ReactNode }) {
  return (
    <p
      role="status"
      className="rounded-md border bg-muted/50 px-3 py-2 text-sm text-muted-foreground"
    >
      {children}
    </p>
  );
}
