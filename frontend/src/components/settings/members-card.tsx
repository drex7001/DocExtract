import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { type SubmitEvent, useState } from "react";

import { api, type Member, orgHeader, type Role, unwrap } from "@/api/client";
import { ErrorNotice } from "@/components/billing/error-notice";
import { FormError, Notice } from "@/components/auth-page";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useOrg } from "@/hooks/use-org";
import { useSession } from "@/hooks/use-session";
import { errorMessage } from "@/lib/errors";
import { formatDate } from "@/lib/format";
import { formText } from "@/lib/forms";

const ROLES: { value: Role; label: string }[] = [
  { value: "owner", label: "Owner" },
  { value: "admin", label: "Admin" },
  { value: "developer", label: "Developer" },
  { value: "reviewer", label: "Reviewer" },
];

function roleOptions(actor: Role) {
  // Only owners grant the owner role (D-024); the server enforces it too.
  return actor === "owner" ? ROLES : ROLES.filter((role) => role.value !== "owner");
}

/** Members and invitations (`members:manage` to change them; everyone can see who is in). */
export function MembersCard() {
  const { org, slug, can } = useOrg();
  const session = useSession();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const manage = can("members:manage");
  const members = useQuery({
    queryKey: ["members", slug],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/members", { params: orgHeader(slug) })),
  });
  const invitations = useQuery({
    queryKey: ["invitations", slug],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/invitations", { params: orgHeader(slug) })),
    enabled: manage,
  });
  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: ["members", slug] });
    await queryClient.invalidateQueries({ queryKey: ["invitations", slug] });
  };
  const [removing, setRemoving] = useState<Member | null>(null);
  const [leaving, setLeaving] = useState(false);

  const changeRole = useMutation({
    mutationFn: async ({ id, role }: { id: string; role: Role }) =>
      unwrap(
        await api.PATCH("/api/internal/org/members/{member_id}", {
          params: { ...orgHeader(slug), path: { member_id: id } },
          body: { role },
        }),
      ),
    onSuccess: refresh,
  });
  const remove = useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.DELETE("/api/internal/org/members/{member_id}", {
          params: { ...orgHeader(slug), path: { member_id: id } },
        }),
      ),
    onSuccess: async () => {
      setRemoving(null);
      await refresh();
    },
  });
  const leave = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST("/api/internal/org/leave", { params: orgHeader(slug) })),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["orgs"] });
      await navigate({ to: "/" });
    },
  });
  const invite = useMutation({
    mutationFn: async (body: { email: string; role: Role }) =>
      unwrap(await api.POST("/api/internal/org/invitations", { params: orgHeader(slug), body })),
    onSuccess: refresh,
  });
  const resend = useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.POST("/api/internal/org/invitations/{invitation_id}/resend", {
          params: { ...orgHeader(slug), path: { invitation_id: id } },
        }),
      ),
    onSuccess: refresh,
  });
  const revoke = useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.DELETE("/api/internal/org/invitations/{invitation_id}", {
          params: { ...orgHeader(slug), path: { invitation_id: id } },
        }),
      ),
    onSuccess: refresh,
  });

  function onInvite(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    const role = ROLES.find((candidate) => candidate.value === formText(form, "invite-role"));
    invite.mutate(
      { email: formText(form, "invite-email"), role: role?.value ?? "reviewer" },
      {
        onSuccess: () => {
          formElement.reset();
        },
      },
    );
  }

  const error = changeRole.error ?? resend.error ?? revoke.error;
  const me = session.data?.user?.id;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Members</CardTitle>
        <CardDescription>
          Owners and admins manage members; developers manage keys, webhooks and templates;
          reviewers review documents.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-6">
        <FormError message={error ? errorMessage(error) : null} />
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Member</TableHead>
                <TableHead>Role</TableHead>
                <TableHead>Joined</TableHead>
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {(members.data ?? []).map((member) => {
                const self = member.user.id === me;
                const locked = !manage || self || (member.role === "owner" && org.role !== "owner");
                return (
                  <TableRow key={member.id}>
                    <TableCell>
                      <span className="font-medium">{member.user.name || member.user.email}</span>
                      {self && <span className="text-muted-foreground"> (you)</span>}
                      <span className="block text-xs text-muted-foreground">
                        {member.user.email}
                      </span>
                    </TableCell>
                    <TableCell>
                      {locked ? (
                        <span className="capitalize">{member.role}</span>
                      ) : (
                        <NativeSelect
                          aria-label={`Role of ${member.user.email}`}
                          value={member.role}
                          className="w-36"
                          onChange={(event) => {
                            const role = ROLES.find((item) => item.value === event.target.value);
                            if (role) {
                              changeRole.mutate({ id: member.id, role: role.value });
                            }
                          }}
                        >
                          {roleOptions(org.role).map((role) => (
                            <option key={role.value} value={role.value}>
                              {role.label}
                            </option>
                          ))}
                        </NativeSelect>
                      )}
                    </TableCell>
                    <TableCell className="whitespace-nowrap">
                      {formatDate(member.joined_at)}
                    </TableCell>
                    <TableCell className="text-right">
                      {self ? (
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => {
                            leave.reset();
                            setLeaving(true);
                          }}
                        >
                          Leave
                        </Button>
                      ) : (
                        !locked && (
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => {
                              remove.reset();
                              setRemoving(member);
                            }}
                          >
                            Remove
                          </Button>
                        )
                      )}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>

        {manage && (
          <div className="flex flex-col gap-3">
            <h3 className="text-sm font-medium">Invitations</h3>
            <form className="flex flex-wrap items-end gap-3" onSubmit={onInvite} noValidate>
              <div className="flex min-w-64 flex-1 flex-col gap-1.5">
                <Label htmlFor="invite-email">Email</Label>
                <Input id="invite-email" name="invite-email" type="email" required />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="invite-role">Role</Label>
                <NativeSelect id="invite-role" name="invite-role" defaultValue="reviewer">
                  {roleOptions(org.role).map((role) => (
                    <option key={role.value} value={role.value}>
                      {role.label}
                    </option>
                  ))}
                </NativeSelect>
              </div>
              <Button type="submit" disabled={invite.isPending}>
                Invite
              </Button>
            </form>
            <ErrorNotice error={invite.error} />
            {invite.isSuccess && <Notice>Invitation sent.</Notice>}
            {(invitations.data ?? []).length > 0 && (
              <ul className="flex flex-col divide-y rounded-lg border">
                {(invitations.data ?? []).map((invitation) => (
                  <li
                    key={invitation.id}
                    className="flex flex-wrap items-center gap-3 px-3 py-2 text-sm"
                  >
                    <span className="min-w-0 flex-1 truncate">
                      {invitation.email}
                      <span className="text-muted-foreground">
                        {" "}
                        · {invitation.role} ·{" "}
                        {invitation.expired
                          ? "expired"
                          : `expires ${formatDate(invitation.expires_at)}`}
                      </span>
                    </span>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        resend.mutate(invitation.id);
                      }}
                    >
                      Resend
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        revoke.mutate(invitation.id);
                      }}
                    >
                      Revoke
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </CardContent>
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(open) => {
          if (!open) {
            setRemoving(null);
          }
        }}
        title="Remove member"
        description={`${removing?.user.email ?? ""} loses access to ${org.name} immediately.`}
        confirmLabel="Remove"
        destructive
        pending={remove.isPending}
        error={remove.error ? errorMessage(remove.error) : null}
        onConfirm={() => {
          if (removing) {
            remove.mutate(removing.id);
          }
        }}
      />
      <ConfirmDialog
        open={leaving}
        onOpenChange={setLeaving}
        title="Leave organization"
        description={`You lose access to ${org.name} until someone invites you again.`}
        confirmLabel="Leave"
        destructive
        pending={leave.isPending}
        error={leave.error ? errorMessage(leave.error) : null}
        onConfirm={() => {
          leave.mutate();
        }}
      />
    </Card>
  );
}
