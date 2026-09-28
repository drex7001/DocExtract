import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, unwrap } from "@/api/client";
import { FormError } from "@/components/auth-page";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { errorMessage } from "@/lib/errors";

const formatter = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export function SessionsCard() {
  const queryClient = useQueryClient();
  const sessions = useQuery({
    queryKey: ["my-sessions"],
    queryFn: async () => unwrap(await api.GET("/api/internal/me/sessions")),
  });
  const revoke = useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.DELETE("/api/internal/me/sessions/{session_id}", {
          params: { path: { session_id: id } },
        }),
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["my-sessions"] }),
  });

  return (
    <Card>
      <CardHeader>
        <CardTitle>Sessions</CardTitle>
        <CardDescription>
          Browsers signed in to your account. Sessions end after 12 hours without use.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {sessions.isError && <FormError message={errorMessage(sessions.error)} />}
        {revoke.isError && <FormError message={errorMessage(revoke.error)} />}
        <ul className="flex flex-col divide-y">
          {(sessions.data ?? []).map((session) => (
            <li key={session.id} className="flex items-center justify-between gap-4 py-2 text-sm">
              <div className="min-w-0">
                <p className="truncate">{session.user_agent ?? "Unknown browser"}</p>
                <p className="text-xs text-muted-foreground">
                  {session.ip ?? "unknown IP"} · last active{" "}
                  {formatter.format(new Date(session.last_seen_at))}
                </p>
              </div>
              {session.current ? (
                <Badge variant="outline">This browser</Badge>
              ) : (
                <Button
                  size="sm"
                  variant="outline"
                  disabled={revoke.isPending}
                  onClick={() => {
                    revoke.mutate(session.id);
                  }}
                >
                  Sign out
                </Button>
              )}
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}
