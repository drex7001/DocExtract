"""Transactional email content. Links carry their token in the URL fragment, which browsers never
send to the server, so tokens stay out of access logs and Referer headers (D-024)."""

from __future__ import annotations

from html import escape

from docextract.config import Settings
from docextract.email.backends import EmailMessage


def _link(settings: Settings, path: str, token: str) -> str:
    return f"{settings.public_origin}{path}#token={token}"


def _html(paragraphs: list[str], *, button: tuple[str, str] | None = None) -> str:
    body = "".join(f"<p>{escape(p)}</p>" for p in paragraphs)
    if button:
        label, url = button
        body += (
            f'<p><a href="{escape(url, quote=True)}" style="display:inline-block;padding:10px 16px;'
            f'background:#18181b;color:#fff;border-radius:6px;text-decoration:none">{escape(label)}</a></p>'
            f'<p style="color:#71717a;font-size:12px">Or paste this link into your browser: {escape(url)}</p>'
        )
    return f'<!doctype html><html><body style="font-family:system-ui,sans-serif;line-height:1.5">{body}</body></html>'


def _message(to: str, subject: str, paragraphs: list[str], *, button: tuple[str, str] | None = None) -> EmailMessage:
    text = "\n\n".join(paragraphs)
    if button:
        text += f"\n\n{button[0]}: {button[1]}"
    return EmailMessage(to=to, subject=subject, text=text + "\n", html=_html(paragraphs, button=button))


def verify_email(settings: Settings, *, to: str, name: str, token: str) -> EmailMessage:
    return _message(
        to,
        "Confirm your email address",
        [
            f"Hi {name or 'there'},",
            "Confirm your email address to finish setting up your DocExtract account.",
            "The link expires in 48 hours. If you didn't sign up, ignore this email.",
        ],
        button=("Confirm email", _link(settings, "/verify-email", token)),
    )


def password_reset(settings: Settings, *, to: str, name: str, token: str) -> EmailMessage:
    return _message(
        to,
        "Reset your DocExtract password",
        [
            f"Hi {name or 'there'},",
            "Someone asked to reset the password for this account.",
            "The link expires in 1 hour and works once. If it wasn't you, ignore this email; "
            "your password stays the same.",
        ],
        button=("Choose a new password", _link(settings, "/reset-password", token)),
    )


def account_exists(settings: Settings, *, to: str, name: str) -> EmailMessage:
    return _message(
        to,
        "You already have a DocExtract account",
        [
            f"Hi {name or 'there'},",
            "Someone tried to sign up with this email address, but an account already exists.",
            "If it was you, sign in instead, or reset your password if you forgot it. Otherwise ignore this email.",
        ],
        button=("Sign in", f"{settings.public_origin}/login"),
    )


def invitation(
    settings: Settings, *, to: str, organization: str, inviter: str | None, role: str, token: str
) -> EmailMessage:
    who = f"{inviter} invited you" if inviter else "You have been invited"
    return _message(
        to,
        f"Join {organization} on DocExtract",
        [f"{who} to join {organization} on DocExtract as {role}.", "The invitation expires in 7 days."],
        button=("Accept invitation", _link(settings, "/invitations/accept", token)),
    )
