"""邮件发送：标准库 smtplib + ssl；未配置 SMTP 时降级并记录日志。"""

import smtplib
import ssl
from email.message import EmailMessage

from flask import current_app


def smtp_configured():
    cfg = current_app.config
    return bool(cfg["SMTP_HOST"] and cfg["SMTP_USER"] and cfg["MAIL_FROM"])


def send_mail(to_addr, subject, body):
    cfg = current_app.config
    if not smtp_configured():
        current_app.logger.warning("SMTP 未配置，邮件跳过 subject=%s", subject)
        return False
    msg = EmailMessage()
    msg["From"] = cfg["MAIL_FROM"]
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content(body)
    context = ssl.create_default_context()
    try:
        if cfg["SMTP_PORT"] == 465:
            with smtplib.SMTP_SSL(cfg["SMTP_HOST"], cfg["SMTP_PORT"],
                                  context=context, timeout=10) as server:
                server.login(cfg["SMTP_USER"], cfg["SMTP_PASS"])
                server.send_message(msg)
        else:
            with smtplib.SMTP(cfg["SMTP_HOST"], cfg["SMTP_PORT"], timeout=10) as server:
                server.starttls(context=context)
                server.login(cfg["SMTP_USER"], cfg["SMTP_PASS"])
                server.send_message(msg)
    except Exception as exc:  # 网络/认证失败：记日志并降级，不静默吞掉
        current_app.logger.error("邮件发送失败 subject=%s error=%s", subject, exc)
        return False
    return True


def send_activation_mail(user, token, site_url):
    link = "%s/activate/%s" % (site_url.rstrip("/"), token)
    return send_mail(
        user.email,
        "【%s】账号激活" % current_app.config["SITE_NAME"],
        "你好 %s：\n\n请点击下面的链接设置密码并激活账号（48 小时内有效）：\n%s\n\n"
        "如果这不是你本人操作，请忽略本邮件。\n" % (user.username, link),
    )


def send_reset_mail(user, token, site_url):
    link = "%s/reset/%s" % (site_url.rstrip("/"), token)
    return send_mail(
        user.email,
        "【%s】重置密码" % current_app.config["SITE_NAME"],
        "你好 %s：\n\n请点击下面的链接设置新密码（30 分钟内有效）：\n%s\n\n"
        "如果这不是你本人操作，请忽略本邮件。\n" % (user.username, link),
    )
