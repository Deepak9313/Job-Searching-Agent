from __future__ import annotations

from email.message import EmailMessage
import os
from pathlib import Path
import smtplib
from typing import Iterable


def send_excel_report(
    excel_path: str | Path,
    keywords: Iterable[str],
    location: str,
    job_count: int,
    smtp_host: str | None = None,
    smtp_port: int | None = None,
    smtp_user: str | None = None,
    smtp_password: str | None = None,
    email_to: str | None = None,
) -> tuple[bool, str]:
    """Email the generated Excel job report as an attachment via SMTP."""
    host = (smtp_host or os.getenv("SMTP_HOST", "smtp.gmail.com")).strip()
    port = int(smtp_port or os.getenv("SMTP_PORT", "587") or 587)
    user = (smtp_user or os.getenv("SMTP_USER", "")).strip()
    raw_password = (smtp_password or os.getenv("SMTP_PASSWORD", "")).strip()
    password = raw_password.replace(" ", "") if "gmail" in host.lower() else raw_password
    recipient = (email_to or os.getenv("EMAIL_TO", "") or user).strip()

    if not user or not password or not recipient:
        return False, "SMTP credentials (SMTP_USER, SMTP_PASSWORD, EMAIL_TO) are not configured."

    file_path = Path(excel_path)
    if not file_path.exists():
        return False, f"Excel report not found at {file_path}"

    kw_label = ", ".join(keywords) or "India Jobs"
    msg = EmailMessage()
    msg["Subject"] = f"[India Job Hunter] {job_count} Fresh Jobs for {kw_label} ({location})"
    msg["From"] = user
    msg["To"] = recipient
    msg.set_content(
        f"Hello,\n\n"
        f"Your automated India Job Hunter report is ready.\n\n"
        f"- Keywords: {kw_label}\n"
        f"- Location: {location}\n"
        f"- Matched Fresh Jobs: {job_count}\n"
        f"- Attachment: {file_path.name}\n\n"
        f"Click any Apply Link in the Excel sheet to open the job application page directly.\n"
    )

    msg.add_attachment(
        file_path.read_bytes(),
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=file_path.name,
    )

    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=30) as server:
                server.login(user, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=30) as server:
                server.ehlo()
                server.starttls()
                server.login(user, password)
                server.send_message(msg)
        return True, f"Sent {file_path.name} to {recipient}"
    except Exception as exc:
        return False, f"Email failed: {exc}"
