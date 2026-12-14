"""
SMTP email helper. Configure via env vars: SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS.
If unconfigured, send_email() silently skips (logs to console) instead of crashing —
so the app works fine without email set up, and you can add it later.

Example (Gmail): SMTP_HOST=smtp.gmail.com  SMTP_PORT=587
                  SMTP_USER=you@gmail.com   SMTP_PASS=<16-char App Password, not your real password>
"""
import html
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText


def _smtp_config():
    host = (os.getenv("SMTP_HOST") or "").strip()
    port_raw = (os.getenv("SMTP_PORT") or "587").strip()
    port = int(port_raw) if port_raw.isdigit() else 587
    user = (os.getenv("SMTP_USER") or "").strip()
    pwd = (os.getenv("SMTP_PASS") or "").strip()
    sender = (os.getenv("FROM_EMAIL") or "").strip() or user or "no-reply@dfuplatform.local"
    return host, port, user, pwd, sender


def build_platform_email(
    title: str,
    greeting: str,
    intro: str,
    details: list[tuple[str, str]] | None = None,
    quote_label: str | None = None,
    quote_text: str | None = None,
    action_note: str | None = None,
    accent: str = "#14b8a6",
) -> tuple[str, str]:
    """Return (plain_text_body, html_body) formatted with DFU Analyser branding."""
    lines = [greeting, "", intro]
    if details:
        lines.append("")
        for k, v in details:
            lines.append(f"- {k}: {v}")
    if quote_text:
        lines.extend(["", f"{quote_label or 'Details'}:", quote_text])
    if action_note:
        lines.extend(["", action_note])
    lines.extend(["", "--", "DFU Analyser Clinical Platform"])
    plain = "\n".join(lines)

    rows_html = ""
    if details:
        row_items = "".join(
            f'<tr><td style="padding:7px 12px;color:#94a3b8;font-size:13px;border-bottom:1px solid #1e293b;width:38%;">{html.escape(str(k))}</td>'
            f'<td style="padding:7px 12px;color:#f8fafc;font-size:13px;font-weight:600;border-bottom:1px solid #1e293b;">{html.escape(str(v))}</td></tr>'
            for k, v in details
        )
        rows_html = (
            '<table role="presentation" style="width:100%;border-collapse:collapse;margin:16px 0;'
            'background:#0f172a;border:1px solid #1e293b;border-radius:10px;overflow:hidden;">'
            f"{row_items}</table>"
        )

    quote_html = ""
    if quote_text:
        q_lbl = html.escape(quote_label or "Message")
        q_val = html.escape(quote_text).replace("\n", "<br>")
        quote_html = (
            f'<div style="margin:16px 0;padding:14px 16px;background:#0f172a;border-left:3px solid {accent};border-radius:8px;">'
            f'<div style="font-size:11px;text-transform:uppercase;letter-spacing:0.08em;color:{accent};font-weight:700;margin-bottom:6px;">{q_lbl}</div>'
            f'<div style="font-size:14px;line-height:1.55;color:#e2e8f0;">{q_val}</div>'
            "</div>"
        )

    action_html = (
        f'<p style="margin:16px 0 0;padding:12px 14px;background:rgba(20,184,166,0.09);border:1px solid rgba(20,184,166,0.25);'
        f'border-radius:8px;color:#cbd5e1;font-size:13px;line-height:1.5;">{html.escape(action_note)}</p>'
        if action_note else ""
    )

    html_doc = f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:24px;background:#090d16;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#e2e8f0;">
  <div style="max-width:560px;margin:0 auto;background:#111827;border:1px solid #1f2937;border-radius:16px;overflow:hidden;box-shadow:0 12px 32px rgba(0,0,0,0.45);">
    <div style="padding:18px 24px;background:linear-gradient(135deg,#0f172a,#132238);border-bottom:1px solid #1f2937;">
      <div style="font-size:11px;letter-spacing:0.18em;text-transform:uppercase;color:{accent};font-weight:700;">DFU ANALYSER</div>
      <h2 style="margin:6px 0 0;font-size:19px;color:#f8fafc;font-weight:700;">{html.escape(title)}</h2>
    </div>
    <div style="padding:22px 24px;">
      <p style="margin:0 0 10px;font-size:14px;color:#f8fafc;font-weight:600;">{html.escape(greeting)}</p>
      <p style="margin:0;font-size:14px;line-height:1.6;color:#cbd5e1;">{html.escape(intro)}</p>
      {rows_html}
      {quote_html}
      {action_html}
    </div>
    <div style="padding:14px 24px;background:#0b111d;border-top:1px solid #1f2937;font-size:11.5px;color:#64748b;">
      Sent automatically by DFU Analyser Clinical Platform. Please sign in to the app to reply or review details.
    </div>
  </div>
</body>
</html>"""
    return plain, html_doc


def send_email(to_email: str, subject: str, body: str, html_body: str | None = None) -> bool:
    smtp_host, smtp_port, smtp_user, smtp_pass, from_email = _smtp_config()
    if not (smtp_host and smtp_user and smtp_pass):
        print(f"[email skipped — SMTP not configured] to={to_email} subject={subject!r}")
        return False
    try:
        if html_body:
            msg = MIMEMultipart("alternative")
            msg.attach(MIMEText(body, "plain", "utf-8"))
            msg.attach(MIMEText(html_body, "html", "utf-8"))
        else:
            msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = subject
        msg["From"] = from_email if "<" in from_email else f"DFU Analyser <{from_email}>"
        msg["To"] = to_email
        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.sendmail(from_email, [to_email], msg.as_string())
        return True
    except Exception as e:
        print(f"[email failed] {e}")
        return False


def send_role_message_email(
    to_email: str,
    sender_name: str,
    sender_role: str,
    receiver_name: str,
    receiver_role: str,
    content: str,
) -> bool:
    """Send a role-customized notification email for a new chat message."""
    if sender_role == "admin" and receiver_role == "doctor":
        subject = "Verification Inquiry from DFU Analyser Admin"
        title = "Clinician Verification Message"
        greeting = f"Hello Dr. {receiver_name},"
        intro = f"Administrator {sender_name} sent you a message regarding your clinician verification on DFU Analyser."
        details = [("From", f"{sender_name} (Administrator)"), ("Category", "Clinician Verification")]
        quote_label = "Administrator Message"
        action_note = "Next step: Sign in to your Clinician Portal -> Messages -> Admin Verification to reply."
    elif sender_role == "doctor" and receiver_role == "admin":
        subject = f"Verification Reply from Dr. {sender_name} - DFU Analyser"
        title = "Clinician Verification Reply"
        greeting = f"Hello {receiver_name},"
        intro = f"Dr. {sender_name} replied to your verification message on DFU Analyser."
        details = [("Clinician", f"Dr. {sender_name}"), ("Category", "Verification Thread")]
        quote_label = "Clinician Reply"
        action_note = "Next step: Open the Admin Console -> Doctor Chat to view the full thread or approve/revoke."
    elif sender_role == "doctor" and receiver_role == "patient":
        subject = f"New Message from Dr. {sender_name} - DFU Analyser"
        title = "Consultation Message from Your Doctor"
        greeting = f"Hello {receiver_name},"
        intro = f"Your clinician Dr. {sender_name} sent you a new message on DFU Analyser."
        details = [("Clinician", f"Dr. {sender_name}")]
        quote_label = "Doctor's Message"
        action_note = "Next step: Sign in to your Patient Portal -> Messages to read and reply."
    elif sender_role == "patient" and receiver_role == "doctor":
        subject = f"New Patient Message from {sender_name} - DFU Analyser"
        title = "New Message from Your Patient"
        greeting = f"Hello Dr. {receiver_name},"
        intro = f"Patient {sender_name} sent you a consultation message on DFU Analyser."
        details = [("Patient", sender_name)]
        quote_label = "Patient's Message"
        action_note = "Next step: Sign in to your Clinician Portal -> Messages to respond."
    else:
        subject = f"New Message from {sender_name} - DFU Analyser"
        title = "New Message Notification"
        greeting = f"Hello {receiver_name},"
        intro = f"{sender_name} sent you a new message on DFU Analyser."
        details = [("Sender", sender_name)]
        quote_label = "Message"
        action_note = "Next step: Sign in to DFU Analyser to reply."

    plain, html_body = build_platform_email(
        title=title,
        greeting=greeting,
        intro=intro,
        details=details,
        quote_label=quote_label,
        quote_text=content,
        action_note=action_note,
    )
    return send_email(to_email, subject, plain, html_body)
