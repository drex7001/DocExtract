import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import type { ComponentProps } from "react";

import { api, unwrap } from "@/api/client";
import { Button } from "@/components/ui/button";

export function SignOutButton(props: ComponentProps<typeof Button>) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const signOut = useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/internal/auth/logout")),
    onSettled: async () => {
      queryClient.clear();
      await navigate({ to: "/login" });
    },
  });
  return (
    <Button
      size="sm"
      variant="outline"
      {...props}
      disabled={signOut.isPending}
      onClick={() => {
        signOut.mutate();
      }}
    >
      Sign out
    </Button>
  );
}
