"""
Email notifier - sends Aditya an email whenever an application needs his manual
click (autofill_review status) or couldn't be automated at all (manual_needed).

Uses plain SMTP (matches the pattern from the Encegen chatbot fix - M365 blocks
basic SMTP auth by default, so if using an M365/Outlook account, an App Password
or OAuth2 may be required instead of the regular account password).
"""
import logging
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

from app.core.config import settings
from app.models.job import JobPosting, Application, ApplicationStatus

logger = logging.getLogger(__name__)


def _send_email(subject: str, body: str) -> bool:
    if not settings.smtp_username or not settings.notify_email_to:
        logger.warning("Email not configured (SMTP_USERNAME/NOTIFY_EMAIL_TO missing) - skipping notification")
        return False

    msg = MIMEMultipart()
    msg["From"] = settings.smtp_username
    msg["To"] = settings.notify_email_to
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain"))

    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as server:
            server.starttls()
            server.login(settings.smtp_username, settings.smtp_password)
            server.send_message(msg)
        return True
    except Exception as e:
        logger.error(f"Failed to send notification email: {e}")
        return False


def notify_manual_action_needed(job: JobPosting, application: Application, reason: str) -> bool:
    subject = f"[Job Hunter] Action needed: {job.title} @ {job.company}"
    body = f"""A job application needs your attention.

Job: {job.title}
Company: {job.company}
Location: {job.location or 'N/A'}
Match score: {round((job.match_score or 0) * 100)}%
Apply link: {job.apply_url}

Status: {application.status.value}
Reason: {reason}

{"The form has been autofilled where possible - just review and hit submit." if application.status == ApplicationStatus.awaiting_user_review else "Could not automate this application at all - please apply manually using the link above."}
"""
    sent = _send_email(subject, body)
    return sent


def notify_auto_applied(job: JobPosting, application: Application) -> bool:
    subject = f"[Job Hunter] Auto-applied: {job.title} @ {job.company}"
    body = f"""Successfully auto-submitted an application on your behalf.

Job: {job.title}
Company: {job.company}
Match score: {round((job.match_score or 0) * 100)}%
Resume version used: {application.resume_version_id}
Applied at: {application.applied_at}
"""
    return _send_email(subject, body)
