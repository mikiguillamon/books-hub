import os
import re
import smtplib
import ssl
import unicodedata
from email.message import EmailMessage
from email.policy import SMTP


def attachment_title(title, book_id):
    """Keep the catalog title, never a staging hash or a filesystem path."""
    title = unicodedata.normalize("NFC", title or "")
    safe = "".join(
        c if c.isalnum() or c in " .,_-'’()&¡!¿" or unicodedata.category(c).startswith("M") else " "
        for c in title
    )
    safe = " ".join(safe.split()).strip(" .")
    safe = re.sub(r"(?i)\.(?:pdf|epub)$", "", safe).strip(" .")
    if not any(c.isalnum() for c in safe) or re.fullmatch(r"[a-fA-F0-9]{32,64}", safe):
        return f"Libro {book_id}"
    return safe.encode()[:140].decode(errors="ignore").rstrip(" .")


def classify(code):
    if not 400 <= code < 600:
        return "uncertain"
    return "transient" if code < 500 else "permanent"


class Mailer:
    def __init__(self):
        self.enabled = os.getenv("DELIVERY_ENABLED") == "true"
        self.host = os.getenv("SMTP_HOST")
        self.port = int(os.getenv("SMTP_PORT", "587"))
        self.sender = os.getenv("SMTP_FROM")
        self.user = os.getenv("SMTP_USER")
        self.password = os.getenv("SMTP_PASSWORD")
        self.limit = int(os.getenv("SMTP_MAX_BYTES", "20000000"))
        if self.enabled and not all((self.host, self.sender, self.user, self.password)):
            raise ValueError("Incomplete SMTP settings")

    def send(self, address, message_id, fmt, content, title):
        if not self.enabled:
            return "disabled"
        message = EmailMessage(policy=SMTP)
        message["From"] = self.sender
        message["To"] = address
        message["Message-ID"] = message_id
        message["Subject"] = "Documento personal"
        message.set_content("Documento de la biblioteca personal.")
        message.add_attachment(
            content,
            maintype="application",
            subtype="epub+zip" if fmt == "epub" else "pdf",
            filename=f"{title}.{fmt}",
        )
        wire = message.as_bytes()
        if len(wire) > self.limit:
            return "too_large"
        client = None
        in_data = False
        try:
            ctx = ssl.create_default_context()
            if self.port == 465:
                client = smtplib.SMTP_SSL(self.host, self.port, timeout=20, context=ctx)
            else:
                client = smtplib.SMTP(self.host, self.port, timeout=20)
                client.starttls(context=ctx)
            client.login(self.user, self.password)
            code, _ = client.mail(self.sender)
            if code != 250:
                return classify(code)
            code, _ = client.rcpt(address)
            if code not in (250, 251):
                return classify(code)
            in_data = True
            code, _ = client.data(wire)
            return "smtp_accepted" if code == 250 else classify(code)
        except smtplib.SMTPResponseException as exc:
            return classify(exc.smtp_code)
        except ssl.SSLError, smtplib.SMTPNotSupportedError:
            return "uncertain" if in_data else "tls_error"
        except OSError, smtplib.SMTPException:
            return "uncertain" if in_data else "transient"
        finally:
            if client:
                client.close()
