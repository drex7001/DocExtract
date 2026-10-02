import type { Role } from "@/api/client";

/** A role picker value: a built-in role, or `custom:<rol_…>` for an organization's custom role. */
export type RoleChoice = { role: Role; custom_role_id: string | null };

export const BUILTIN_ROLES: { value: Exclude<Role, "custom">; label: string }[] = [
  { value: "owner", label: "Owner" },
  { value: "admin", label: "Admin" },
  { value: "developer", label: "Developer" },
  { value: "reviewer", label: "Reviewer" },
];

export function roleValue(role: Role, customRoleId: string | null | undefined): string {
  return role === "custom" && customRoleId ? `custom:${customRoleId}` : role;
}

export function parseRoleValue(value: string): RoleChoice | null {
  if (value.startsWith("custom:")) {
    const id = value.slice("custom:".length);
    return id ? { role: "custom", custom_role_id: id } : null;
  }
  const builtin = BUILTIN_ROLES.find((role) => role.value === value);
  return builtin ? { role: builtin.value, custom_role_id: null } : null;
}

export function roleLabel(role: Role, customRoleName?: string | null): string {
  if (role === "custom") {
    return customRoleName ?? "Custom role";
  }
  return BUILTIN_ROLES.find((item) => item.value === role)?.label ?? role;
}

export const PERMISSION_LABELS: Record<string, string> = {
  "org:read": "See the organization and its members",
  "org:update": "Change the organization and its settings",
  "org:delete": "Delete the organization",
  "members:manage": "Invite and manage members",
  "api_keys:manage": "Manage API keys",
  "webhooks:manage": "Manage webhooks",
  "templates:read": "See templates",
  "templates:manage": "Build and publish templates",
  "documents:work": "Upload, review, correct, approve and export documents",
  "documents:delete": "Delete documents",
  "analytics:read": "See analytics",
  "billing:read": "See billing",
  "billing:manage": "Change the plan and buy pages",
  "security:manage": "Security, storage, LLM keys and SSO",
  "audit:read": "Read the audit log",
};
