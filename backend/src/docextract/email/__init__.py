"""Outgoing email: message builders and delivery backends (SMTP, SES via SMTP, console).

Messages are sent from queue tasks (`email` queue), never inline in a request; tasks mint any link
token themselves so it is never stored in plaintext or in job arguments (D-024).
"""
