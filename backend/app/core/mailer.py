import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr

from app.core.settings import settings

# Сетевой вызов — с таймаутом: зависший почтовый сервер не держит воркер
SMTP_TIMEOUT_SECONDS = 10
# На этом порту шифрование начинается сразу (SSL), на остальных — STARTTLS
SMTP_IMPLICIT_TLS_PORT = 465


# Отправить письмо через SMTP. Внутри два варианта (multipart/alternative):
# сначала текст, потом HTML. Почтовая программа показывает последний вариант,
# который умеет, — то есть HTML, а текст остаётся запасным.
# Только с шифрованием и проверкой сертификата сервера. Ошибки
# (smtplib.SMTPException, OSError) поднимаются наверх: задача Celery
# повторит отправку
def send_email(recipient: str, subject: str, text: str, html: str) -> None:
    message = EmailMessage()
    message["From"] = settings.SMTP_FROM
    message["To"] = recipient
    message["Subject"] = subject
    message["Date"] = formatdate()
    message["Message-ID"] = make_msgid(domain=_sender_domain())
    message.set_content(text)
    message.add_alternative(html, subtype="html")

    tls_context = ssl.create_default_context()
    if settings.SMTP_PORT == SMTP_IMPLICIT_TLS_PORT:
        with smtplib.SMTP_SSL(
            settings.SMTP_HOST,
            settings.SMTP_PORT,
            timeout=SMTP_TIMEOUT_SECONDS,
            context=tls_context,
        ) as smtp:
            _log_in_and_send(smtp, message)
    else:
        with smtplib.SMTP(
            settings.SMTP_HOST, settings.SMTP_PORT, timeout=SMTP_TIMEOUT_SECONDS
        ) as smtp:
            smtp.starttls(context=tls_context)
            _log_in_and_send(smtp, message)


def _log_in_and_send(smtp: smtplib.SMTP, message: EmailMessage) -> None:
    if settings.SMTP_USER:
        smtp.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
    smtp.send_message(message)


# Домен отправителя для Message-ID: из «Donseller <noreply@donseller.ru>» — donseller.ru
def _sender_domain() -> str:
    _, address = parseaddr(settings.SMTP_FROM)
    return address.rpartition("@")[2] or "localhost"
