import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link, useRouter } from "@tanstack/react-router";

import { api, type Billing, unwrap } from "@/api/client";
import { ErrorNotice } from "@/components/billing/error-notice";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useOrg } from "@/hooks/use-org";

/** Subscription add-ons (M10): the BYO-LLM add-on discounts the plan when the organization brings its LLM keys. */
export function AddonsCard({ billing }: { billing: Billing }) {
  const { slug, params, can } = useOrg();
  const queryClient = useQueryClient();
  const router = useRouter();
  const toggle = useMutation({
    mutationFn: async ({ key, enabled }: { key: string; enabled: boolean }) =>
      unwrap(
        await api.POST("/api/internal/org/billing/addons/{addon}", {
          params: { ...params, path: { addon: key } },
          body: { enabled },
        }),
      ),
    onSuccess: (next) => {
      queryClient.setQueryData(["billing", slug], next);
      void queryClient
        .invalidateQueries({ queryKey: ["org", slug] })
        .then(() => router.invalidate());
      void queryClient.invalidateQueries({ queryKey: ["llm-keys", slug] });
    },
  });
  const addons = billing.addons ?? [];
  if (addons.length === 0) {
    return null;
  }
  return (
    <Card>
      <CardHeader>
        <CardTitle>Add-ons</CardTitle>
        <CardDescription>Change how your subscription is billed.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {addons.map((addon) => (
          <div key={addon.key} className="flex flex-wrap items-start gap-4">
            <div className="min-w-64 flex-1 text-sm">
              <span className="font-medium">{addon.name}</span>
              <span className="text-muted-foreground"> · {addon.discount_percent} % off</span>
              <p className="text-xs text-muted-foreground">
                {addon.key === "byo_llm" ? (
                  <>
                    Documents are processed only with your own LLM keys (
                    <Link
                      to="/o/$slug/settings"
                      params={{ slug }}
                      search={{ tab: "llm" }}
                      className="underline underline-offset-4"
                    >
                      Settings → LLM keys
                    </Link>
                    ); you pay the provider for tokens. The discount starts at the next renewal.
                  </>
                ) : null}
              </p>
            </div>
            {can("billing:manage") && (
              <Button
                variant={addon.active ? "outline" : "default"}
                disabled={toggle.isPending || (!addon.active && !addon.available)}
                onClick={() => {
                  toggle.mutate({ key: addon.key, enabled: !addon.active });
                }}
              >
                {addon.active ? "Turn off" : "Turn on"}
              </Button>
            )}
          </div>
        ))}
        {!billing.subscription && (
          <p className="text-xs text-muted-foreground">Add-ons come with a paid plan.</p>
        )}
        <ErrorNotice error={toggle.error} />
      </CardContent>
    </Card>
  );
}
