import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type SubmitEvent, useState } from "react";

import { api, type CustomRole, orgHeader, type Permission, type Roles, unwrap } from "@/api/client";
import { FormError } from "@/components/auth-page";
import { ErrorNotice, PlanNotice } from "@/components/billing/error-notice";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useMeta } from "@/hooks/use-meta";
import { useOrg } from "@/hooks/use-org";
import { rolesQuery } from "@/hooks/use-roles";
import { editionProvides, enterpriseAllows } from "@/lib/edition";
import { errorMessage } from "@/lib/errors";
import { formText } from "@/lib/forms";
import { BUILTIN_ROLES, PERMISSION_LABELS } from "@/lib/roles";

type Editing = { role: CustomRole | null } | null;

function isPermission(value: string): value is Permission {
  return value in PERMISSION_LABELS;
}

function RoleDialog({
  editing,
  roles,
  onClose,
}: {
  editing: Editing;
  roles: Roles;
  onClose: () => void;
}) {
  const { org, slug } = useOrg();
  const queryClient = useQueryClient();
  const role = editing?.role ?? null;
  const save = useMutation({
    mutationFn: async (body: { name: string; description: string; permissions: Permission[] }) => {
      if (role) {
        return unwrap(
          await api.PATCH("/api/internal/org/roles/{role_id}", {
            params: { ...orgHeader(slug), path: { role_id: role.id } },
            body,
          }),
        );
      }
      return unwrap(await api.POST("/api/internal/org/roles", { params: orgHeader(slug), body }));
    },
    onSuccess: (data) => {
      queryClient.setQueryData(rolesQuery(slug).queryKey, data);
      onClose();
    },
  });

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    save.mutate({
      name: formText(form, "role-name"),
      description: formText(form, "role-description"),
      permissions: form
        .getAll("permission")
        .filter((value): value is Permission => typeof value === "string" && isPermission(value)),
    });
  }

  const holds = (permission: string) =>
    org.role === "owner" || org.permissions.includes(permission);
  return (
    <Dialog
      open={editing !== null}
      onOpenChange={(open) => {
        if (!open) {
          onClose();
        }
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{role ? `Edit ${role.name}` : "New role"}</DialogTitle>
          <DialogDescription>
            Pick what members with this role may do. Changes apply to them at once.
          </DialogDescription>
        </DialogHeader>
        <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="role-name">Name</Label>
            <Input
              id="role-name"
              name="role-name"
              defaultValue={role?.name ?? ""}
              required
              maxLength={64}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="role-description">Description</Label>
            <Input
              id="role-description"
              name="role-description"
              defaultValue={role?.description ?? ""}
              maxLength={300}
            />
          </div>
          <fieldset className="flex flex-col gap-1.5">
            <legend className="mb-1 text-sm font-medium">Permissions</legend>
            {roles.assignable_permissions.map((permission) => (
              <label key={permission} className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  name="permission"
                  value={permission}
                  defaultChecked={
                    role?.permissions.includes(permission) ?? permission === "org:read"
                  }
                  disabled={!holds(permission)}
                />
                {PERMISSION_LABELS[permission] ?? permission}
                <code className="text-xs text-muted-foreground">{permission}</code>
              </label>
            ))}
          </fieldset>
          <ErrorNotice error={save.error} />
          <Button type="submit" className="self-start" disabled={save.isPending}>
            Save role
          </Button>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** The permission matrix of the built-in roles and the organization's custom roles (ee/, `custom_roles`). */
export function RolesCard() {
  const { org, slug, can } = useOrg();
  const meta = useMeta();
  const queryClient = useQueryClient();
  const roles = useQuery(rolesQuery(slug));
  const [editing, setEditing] = useState<Editing>(null);
  const [deleting, setDeleting] = useState<CustomRole | null>(null);
  const manage = can("members:manage") && enterpriseAllows(meta.data, org, "custom_roles");
  const remove = useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.DELETE("/api/internal/org/roles/{role_id}", {
          params: { ...orgHeader(slug), path: { role_id: id } },
        }),
      ),
    onSuccess: async () => {
      setDeleting(null);
      await queryClient.invalidateQueries({ queryKey: rolesQuery(slug).queryKey });
    },
  });
  const data = roles.data;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Roles</CardTitle>
        <CardDescription>
          What each role may do. Custom roles combine permissions; deleting the organization and
          billing stay with owners.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {roles.isError && <FormError message={errorMessage(roles.error)} />}
        {data && (
          <div className="overflow-x-auto rounded-lg border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Permission</TableHead>
                  {BUILTIN_ROLES.map((role) => (
                    <TableHead key={role.value}>{role.label}</TableHead>
                  ))}
                  {data.custom.map((role) => (
                    <TableHead key={role.id}>{role.name}</TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {Object.keys(PERMISSION_LABELS).map((permission) => (
                  <TableRow key={permission}>
                    <TableCell className="text-xs">{PERMISSION_LABELS[permission]}</TableCell>
                    {data.builtin.map((role) => (
                      <TableCell key={role.role} className="text-center">
                        {role.permissions.includes(permission) ? "✓" : ""}
                      </TableCell>
                    ))}
                    {data.custom.map((role) => (
                      <TableCell key={role.id} className="text-center">
                        {role.permissions.includes(permission) ? "✓" : ""}
                      </TableCell>
                    ))}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
        {data && data.custom.length > 0 && (
          <ul className="flex flex-col divide-y rounded-lg border">
            {data.custom.map((role) => (
              <li key={role.id} className="flex flex-wrap items-center gap-3 px-3 py-2 text-sm">
                <span className="min-w-0 flex-1">
                  <span className="font-medium">{role.name}</span>
                  <span className="text-muted-foreground">
                    {" "}
                    · {role.members} member(s){role.description ? ` · ${role.description}` : ""}
                  </span>
                </span>
                {manage && (
                  <>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        setEditing({ role });
                      }}
                    >
                      Edit
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        remove.reset();
                        setDeleting(role);
                      }}
                    >
                      Delete
                    </Button>
                  </>
                )}
              </li>
            ))}
          </ul>
        )}
        {manage && (
          <Button
            className="self-start"
            onClick={() => {
              setEditing({ role: null });
            }}
          >
            New role
          </Button>
        )}
        {!editionProvides(meta.data, "custom_roles") ? (
          <p className="text-xs text-muted-foreground">
            Custom roles come with DocExtract Enterprise.
          </p>
        ) : (
          !enterpriseAllows(meta.data, org, "custom_roles") && (
            <PlanNotice>Custom roles come with the Enterprise plan.</PlanNotice>
          )
        )}
      </CardContent>
      {data && (
        <RoleDialog
          key={editing?.role?.id ?? "new"}
          editing={editing}
          roles={data}
          onClose={() => {
            setEditing(null);
          }}
        />
      )}
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => {
          if (!open) {
            setDeleting(null);
          }
        }}
        title="Delete role"
        description={`Delete ${deleting?.name ?? ""}? Members holding it need another role first.`}
        confirmLabel="Delete"
        destructive
        pending={remove.isPending}
        error={remove.error ? errorMessage(remove.error) : null}
        onConfirm={() => {
          if (deleting) {
            remove.mutate(deleting.id);
          }
        }}
      />
    </Card>
  );
}
