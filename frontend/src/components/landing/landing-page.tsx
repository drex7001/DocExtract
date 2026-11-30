import "./landing.css";

import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";

import { BrandMark } from "@/components/brand-mark";
import { Button } from "@/components/ui/button";
import { metaQuery } from "@/hooks/use-meta";

import { CheckPlayground } from "./check-playground";
import { DeploySwitch } from "./deploy-switch";
import { Hero } from "./hero";
import { Journey } from "./journey";
import { SectionLink } from "./parts";
import { ProblemLanes } from "./problem-lanes";
import { ProviderRoute } from "./provider-route";
import { TemplateShaper } from "./template-shaper";
import { UseCases } from "./use-cases";

const NAV = [
  { to: "journey", label: "How it works" },
  { to: "try", label: "Try it" },
  { to: "use-cases", label: "Who it's for" },
  { to: "run", label: "Self-host" },
];

/** The public front page for signed-out visitors (signed-in users go straight to their dashboard). */
export function LandingPage() {
  const meta = useQuery(metaQuery);
  // With billing on (the cloud) new accounts start on the free plan; without it there is nothing to sell.
  const billing = meta.data?.billing.enabled ?? false;

  return (
    <div className="lp min-h-svh bg-background text-foreground">
      <header className="sticky top-0 z-40 border-b bg-background/85 backdrop-blur">
        <div className="mx-auto flex h-14 w-full max-w-6xl items-center justify-between gap-4 px-4 sm:px-6">
          <SectionLink to="top" className="flex items-center gap-2 font-semibold tracking-tight">
            <BrandMark className="size-5" />
            DocExtract
          </SectionLink>
          <nav aria-label="Sections" className="hidden items-center gap-6 text-sm md:flex">
            {NAV.map((item) => (
              <SectionLink
                key={item.to}
                to={item.to}
                className="text-muted-foreground transition-colors hover:text-foreground"
              >
                {item.label}
              </SectionLink>
            ))}
          </nav>
          <div className="flex items-center gap-1.5 sm:gap-2">
            <Button asChild variant="ghost" size="sm">
              <Link to="/login">Sign in</Link>
            </Button>
            <Button asChild size="sm">
              <Link to="/register">{billing ? "Start free" : "Create account"}</Link>
            </Button>
          </div>
        </div>
      </header>

      <main id="top" className="scroll-mt-14">
        <Hero billing={billing} />
        <ProblemLanes />
        <Journey />
        <CheckPlayground />
        <UseCases />
        <TemplateShaper />
        <ProviderRoute />
        <DeploySwitch />
        <FinalCall billing={billing} />
      </main>

      <footer className="border-t">
        <div className="mx-auto flex w-full max-w-6xl flex-wrap justify-between gap-3 px-4 py-10 text-sm text-muted-foreground sm:px-6">
          <span>DocExtract · open source under AGPL-3.0</span>
          <span>The documents on this page are examples.</span>
        </div>
      </footer>
    </div>
  );
}

function FinalCall({ billing }: { billing: boolean }) {
  return (
    <section className="mx-auto w-full max-w-6xl px-4 pb-20 sm:px-6">
      <div className="grid items-end gap-8 rounded-3xl border bg-muted/50 p-7 sm:p-12 lg:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
        <div className="grid gap-4">
          <h2 className="text-3xl font-semibold tracking-tight text-balance md:text-5xl">
            Let the invoices that add up post themselves
          </h2>
          <p className="text-lg text-muted-foreground">
            {billing
              ? "Create an account, set up your organization and upload your first document on the free plan."
              : "Create an account, set up your organization and upload your first document."}
          </p>
        </div>
        <div className="grid gap-3 sm:flex sm:flex-wrap lg:justify-end">
          <Button asChild size="lg">
            <Link to="/register">{billing ? "Start free" : "Create an account"}</Link>
          </Button>
          <Button asChild size="lg" variant="outline">
            <Link to="/login">I already have an account</Link>
          </Button>
        </div>
      </div>
    </section>
  );
}
