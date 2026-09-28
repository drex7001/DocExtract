import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { mockApi, renderRoute, session, signedInRoutes, user } from "./render";

const codes = ["aaaaa-bbbbb", "ccccc-ddddd"];

describe("account page", () => {
  it("sets up two-factor authentication with a QR code and shows recovery codes once", async () => {
    let totpEnabled = false;
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/auth/session": () =>
          Response.json(session({ ...user, totp_enabled: totpEnabled })),
        "GET /api/internal/me/sessions": [],
        "POST /api/internal/me/totp/setup": {
          secret: "JBSWY3DPEHPK3PXP",
          otpauth_uri:
            "otpauth://totp/DocExtract:ada%40example.com?secret=JBSWY3DPEHPK3PXP&issuer=DocExtract",
        },
        "POST /api/internal/me/totp/enable": () => {
          totpEnabled = true;
          return Response.json({ recovery_codes: codes });
        },
      }),
    );
    await renderRoute("/account");
    await userEvent.type(
      await screen.findByLabelText("Confirm your password"),
      "correct horse battery",
    );
    await userEvent.click(screen.getByRole("button", { name: "Set up two-factor authentication" }));

    const qr = await screen.findByRole("img", { name: "QR code for your authenticator app" });
    expect(qr.getAttribute("src")).toMatch(/^data:image\/svg\+xml;charset=utf-8,/);
    expect(screen.getByText("JBSWY3DPEHPK3PXP")).toBeInTheDocument();

    await userEvent.type(screen.getByLabelText("Authentication code"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Turn on" }));
    const list = await screen.findByRole("list", { name: "Recovery codes" });
    expect(
      within(list)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(codes);
    await waitFor(() => {
      expect(screen.getByText("On")).toBeInTheDocument();
    });
    expect(await api.find("POST", "/api/internal/me/totp/setup")[0]?.json()).toEqual({
      password: "correct horse battery",
    });
    expect(await api.find("POST", "/api/internal/me/totp/enable")[0]?.json()).toEqual({
      code: "123456",
    });
  });

  it("lists sessions and signs out another browser", async () => {
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/me/sessions": [
          {
            id: "ses_current",
            created_at: "2026-09-28T10:00:00Z",
            last_seen_at: "2026-09-28T12:00:00Z",
            ip: "10.0.0.1",
            user_agent: "Firefox",
            current: true,
          },
          {
            id: "ses_other",
            created_at: "2026-09-27T10:00:00Z",
            last_seen_at: "2026-09-27T12:00:00Z",
            ip: "10.0.0.2",
            user_agent: "Chrome on Android",
            current: false,
          },
        ],
        "DELETE /api/internal/me/sessions/ses_other": { status: "ok" },
      }),
    );
    await renderRoute("/account");
    expect(await screen.findByText("Chrome on Android")).toBeInTheDocument();
    expect(screen.getByText("This browser")).toBeInTheDocument();
    const row = screen.getByText("Chrome on Android").closest("li");
    if (!row) {
      throw new Error("session row not rendered");
    }
    await userEvent.click(within(row).getByRole("button", { name: "Sign out" }));
    await waitFor(() => {
      expect(api.find("DELETE", "/api/internal/me/sessions/ses_other")).toHaveLength(1);
    });
  });

  it("explains how single sign-on users add a password", async () => {
    mockApi(
      signedInRoutes({
        "GET /api/internal/auth/session": session({ ...user, has_password: false }),
        "GET /api/internal/me/sessions": [],
      }),
    );
    await renderRoute("/account");
    expect(await screen.findByText(/You sign in with single sign-on/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Confirm your password")).not.toBeInTheDocument();
  });
});
