import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { browser } from "@/lib/navigate";

import { acme, apiError, meta, mockApi, renderRoute, session, signedInRoutes } from "./render";

const enterpriseMeta = {
  ...meta,
  edition: "enterprise",
  ee_features: ["sso", "scim", "audit_export", "custom_roles"],
};

const roles = {
  builtin: [
    { role: "owner", permissions: ["org:read", "org:delete"] },
    { role: "admin", permissions: ["org:read"] },
    { role: "developer", permissions: ["org:read"] },
    { role: "reviewer", permissions: ["org:read"] },
  ],
  custom: [
    {
      id: "rol_01J00000000000000000000001",
      name: "Auditors",
      description: "Read the log",
      permissions: ["audit:read", "org:read"],
      members: 2,
    },
  ],
  assignable_permissions: ["audit:read", "documents:work", "org:read", "templates:manage"],
};

const sso = {
  saml_enabled: false,
  idp_entity_id: null,
  idp_sso_url: null,
  certificates: [],
  email_attribute: null,
  name_attribute: null,
  default_role: "reviewer",
  default_custom_role: null,
  enforce_sso: false,
  verified_domains: ["acme.test"],
  service_provider: {
    entity_id: "https://app.example.com/saml/org_1/metadata",
    acs_url: "https://app.example.com/saml/org_1/acs",
    metadata_url: "https://app.example.com/saml/org_1/metadata",
    login_url: "https://app.example.com/saml/org_1/login",
  },
  sso_available: true,
};

describe("Settings → Security", () => {
  it("requires two-factor authentication and says Enterprise brings SSO", async () => {
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/org/security": {
          require_two_factor: false,
          members_without_two_factor: 2,
        },
        "PATCH /api/internal/org/security": {
          require_two_factor: true,
          members_without_two_factor: 1,
        },
      }),
    );
    await renderRoute("/o/acme/settings?tab=security");
    expect(await screen.findByText("2 member(s) haven't turned it on yet.")).toBeInTheDocument();
    expect(screen.getByText(/come with DocExtract Enterprise/)).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText("Require two-factor authentication"));
    await waitFor(() => {
      expect(api.find("PATCH", "/api/internal/org/security")).toHaveLength(1);
    });
    expect(await api.find("PATCH", "/api/internal/org/security")[0]?.json()).toEqual({
      require_two_factor: true,
    });
  });

  it("verifies domains, imports IdP metadata and creates a SCIM token shown once", async () => {
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/meta": enterpriseMeta,
        "GET /api/internal/org/security": {
          require_two_factor: false,
          members_without_two_factor: 0,
        },
        "GET /api/internal/org/roles": roles,
        "GET /api/internal/org/domains": [
          {
            id: "dom_1",
            domain: "acme.test",
            verified: false,
            verified_at: null,
            method: null,
            record: { name: "acme.test", type: "TXT", value: "docextract-verification=abc" },
          },
        ],
        "POST /api/internal/org/domains/dom_1/verify": apiError(
          "domain_not_verified",
          "No TXT record yet.",
        ),
        "GET /api/internal/org/sso": sso,
        "PUT /api/internal/org/sso": { ...sso, saml_enabled: true },
        "GET /api/internal/org/scim": {
          base_url: "https://app.example.com/scim/v2",
          tokens: [],
          groups: [
            { id: "grp_1", display_name: "Admins", members: 3, role: null, custom_role: null },
          ],
          users: 4,
          active_users: 3,
        },
        "POST /api/internal/org/scim/tokens": Response.json(
          {
            id: "sct_1",
            name: "Identity provider",
            prefix: "dxscim_abc",
            created_at: "2026-10-02T10:00:00Z",
            last_used_at: null,
            token: "dxscim_secret_token_value",
          },
          { status: 201 },
        ),
        "PATCH /api/internal/org/scim/groups/grp_1": {
          base_url: "https://app.example.com/scim/v2",
          tokens: [],
          groups: [
            { id: "grp_1", display_name: "Admins", members: 3, role: "admin", custom_role: null },
          ],
          users: 4,
          active_users: 3,
        },
      }),
    );
    await renderRoute("/o/acme/settings?tab=security");
    expect(await screen.findByText("docextract-verification=abc")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Verify" }));
    expect(await screen.findByText("No TXT record yet.")).toBeInTheDocument();

    expect(screen.getByText(sso.service_provider.acs_url)).toBeInTheDocument();
    await userEvent.type(
      screen.getByLabelText("Identity provider metadata (XML)"),
      "<md:EntityDescriptor/>",
    );
    await userEvent.click(screen.getByLabelText("Turn on SAML sign-in"));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(api.find("PUT", "/api/internal/org/sso")).toHaveLength(1);
    });
    const body = (await api.find("PUT", "/api/internal/org/sso")[0]?.json()) as Record<
      string,
      unknown
    >;
    expect(body).toMatchObject({
      metadata_xml: "<md:EntityDescriptor/>",
      saml_enabled: true,
      default_role: "reviewer",
    });

    await userEvent.click(screen.getByRole("button", { name: "New token" }));
    expect(await screen.findByText("dxscim_secret_token_value")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Role for Admins"), "admin");
    await waitFor(() => {
      expect(api.find("PATCH", "/api/internal/org/scim/groups/grp_1")).toHaveLength(1);
    });
    expect(await api.find("PATCH", "/api/internal/org/scim/groups/grp_1")[0]?.json()).toEqual({
      role: "admin",
      custom_role_id: null,
    });
  });
});

describe("Settings → Roles", () => {
  it("shows the matrix and creates a custom role", async () => {
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/meta": enterpriseMeta,
        "GET /api/internal/org/roles": roles,
        "POST /api/internal/org/roles": Response.json(roles, { status: 201 }),
      }),
    );
    await renderRoute("/o/acme/settings?tab=roles");
    expect(await screen.findByRole("columnheader", { name: "Auditors" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "New role" }));
    await userEvent.type(screen.getByLabelText("Name"), "Builders");
    await userEvent.click(screen.getByRole("checkbox", { name: /Build and publish templates/ }));
    await userEvent.click(screen.getByRole("button", { name: "Save role" }));
    await waitFor(() => {
      expect(api.find("POST", "/api/internal/org/roles")).toHaveLength(1);
    });
    expect(await api.find("POST", "/api/internal/org/roles")[0]?.json()).toEqual({
      name: "Builders",
      description: "",
      permissions: ["org:read", "templates:manage"],
    });
  });
});

describe("Settings → Storage and LLM keys", () => {
  it("checks and saves the organization's bucket", async () => {
    const storage = {
      byo: false,
      url: null,
      options: {},
      verified_at: null,
      documents_in_other_locations: 0,
      available: true,
      deployment_mode: "selfhost",
    };
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/org/storage": storage,
        "POST /api/internal/org/storage/check": { ok: false, message: "Access denied." },
        "PUT /api/internal/org/storage": {
          ...storage,
          byo: true,
          url: "s3://bucket/docs",
          options: { access_key_id: "AK", secret_access_key: "••••" },
          verified_at: "2026-10-02T10:00:00Z",
        },
      }),
    );
    await renderRoute("/o/acme/settings?tab=storage");
    await userEvent.type(await screen.findByLabelText("Bucket URL"), "s3://bucket/docs");
    await userEvent.type(screen.getByLabelText("Access key ID"), "AK");
    await userEvent.type(screen.getByLabelText("Secret access key"), "SECRET");
    await userEvent.click(screen.getByRole("button", { name: "Test connection" }));
    expect(await screen.findByText("Access denied.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Check and save" }));
    expect(await screen.findByText("Saved. New documents go to this bucket.")).toBeInTheDocument();
    expect(await api.find("PUT", "/api/internal/org/storage")[0]?.json()).toEqual({
      url: "s3://bucket/docs",
      options: { access_key_id: "AK", secret_access_key: "SECRET" },
    });
  });

  it("tests and saves an LLM key and turns on keys only", async () => {
    const keys = {
      keys: [],
      keys_only: false,
      keys_only_forced: false,
      available: true,
      providers: ["openai", "anthropic"],
    };
    const saved = {
      ...keys,
      keys: [
        {
          provider: "openai",
          key_hint: "abcd",
          base_url: null,
          verified_at: "2026-10-02T10:00:00Z",
        },
      ],
    };
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/org/llm-keys": keys,
        "PUT /api/internal/org/llm-keys/openai": saved,
        "PATCH /api/internal/org/llm-keys": { ...saved, keys_only: true },
      }),
    );
    await renderRoute("/o/acme/settings?tab=llm");
    await userEvent.type(await screen.findByLabelText("API key"), "sk-test-abcd");
    await userEvent.click(screen.getByRole("button", { name: "Test and save" }));
    expect(await screen.findByText("Key tested and saved.")).toBeInTheDocument();
    expect(await api.find("PUT", "/api/internal/org/llm-keys/openai")[0]?.json()).toEqual({
      api_key: "sk-test-abcd",
      base_url: null,
    });
    await userEvent.click(screen.getByLabelText(/Use only our keys/));
    await waitFor(() => {
      expect(api.find("PATCH", "/api/internal/org/llm-keys")).toHaveLength(1);
    });
  });
});

describe("Sign-in with SSO", () => {
  it("discovers the organization's SSO by email and follows an sso_required refusal", async () => {
    const assign = vi.spyOn(browser, "assign").mockImplementation(() => undefined);
    mockApi({
      "GET /api/internal/meta": enterpriseMeta,
      "GET /api/internal/auth/session": session(null),
      "POST /api/internal/auth/sso/discover": { redirect: "/saml/org_1/login" },
      "POST /api/internal/auth/login": apiError(
        "sso_required",
        "Your organization requires single sign-on.",
        403,
      ),
    });
    await renderRoute("/login");
    await userEvent.type(await screen.findByLabelText("Email"), "ada@acme.test");
    await userEvent.click(screen.getByRole("button", { name: "Sign in with SSO" }));
    await waitFor(() => {
      expect(assign).toHaveBeenCalledWith("/saml/org_1/login?next=%2F");
    });
    await userEvent.type(screen.getByLabelText("Password"), "secret");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(
      await screen.findByText("Your organization requires single sign-on."),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Continue with SSO" })).toHaveAttribute(
      "href",
      "/login?next=%2F",
    );
  });
});

describe("Two-factor requirement", () => {
  it("blocks the organization until the member turns 2FA on", async () => {
    mockApi(signedInRoutes({ "GET /api/internal/org": { ...acme, two_factor_required: true } }));
    await renderRoute("/o/acme");
    expect(await screen.findByText(/requires two-factor authentication/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Set up two-factor authentication" })).toHaveAttribute(
      "href",
      "/account",
    );
  });
});
