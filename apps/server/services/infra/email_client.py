"""
Email service using Resend API for verification codes and Pro renewal reminders.
"""
import asyncio
import os
from datetime import date
from html import escape

import resend
from email_validator import validate_email
from resend.exceptions import ValidationError

from core.i18n import canonical_language
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)


class InvalidRecipientError(Exception):
    """The provider explicitly rejected the recipient, rather than the sender/configuration."""

# Initialize Resend with API key
RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")
RESEND_FROM_EMAIL = os.getenv("RESEND_FROM_EMAIL", "noreply@zenstory.ai")

if RESEND_API_KEY:
    resend.api_key = RESEND_API_KEY


def _resend_timeout_seconds() -> int:
    raw = os.getenv("RESEND_TIMEOUT_SECONDS", "").strip()
    try:
        value = int(raw) if raw else 8
    except ValueError:
        value = 8
    # Keep within 5-10s: long enough for Resend's API, short enough that a
    # stuck call fails registration fast instead of holding a worker thread.
    return min(10, max(5, value))


RESEND_TIMEOUT_SECONDS = _resend_timeout_seconds()

# The SDK's default requests client waits 30s. Replace it with the same
# client and a short timeout when this SDK version exposes the hook.
if hasattr(resend, "RequestsClient") and hasattr(resend, "default_http_client"):
    resend.default_http_client = resend.RequestsClient(timeout=RESEND_TIMEOUT_SECONDS)


EMAIL_PURPOSE_REGISTRATION = "registration"
EMAIL_PURPOSE_PASSWORD_RESET = "password_reset"

_HTML_LANG_MAP: dict[str, str] = {
    "zh": "zh-CN",
    "zh-TW": "zh-TW",
    "en": "en",
    "id": "id",
    "pt": "pt-BR",
    "es": "es",
    "ja": "ja",
    "ko": "ko",
    "vi": "vi",
}


def _resolve_email_language(language: str | None) -> str:
    """Resolve an email language into one of the 9 supported canonical locales."""
    if not isinstance(language, str) or not language.strip():
        return "zh"
    resolved = canonical_language(language)
    return resolved if resolved is not None else "en"


_EMAIL_CONTENT: dict[str, dict[str, dict[str, str]]] = {
    EMAIL_PURPOSE_REGISTRATION: {
        "en": {
            "title": "Verify Your Email",
            "greeting": "Hi there,",
            "instruction": "Thanks for signing up for ZenStory. Please enter the verification code below to complete your registration:",
            "warning": "This code will expire in {expiry} minutes. If you didn't request this code, you can safely ignore this email.",
            "support": "Need help? Please visit zenstory.ai.",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "You're receiving this email because you signed up for ZenStory.",
        },
        "zh": {
            "title": "验证您的邮箱",
            "greeting": "您好，",
            "instruction": "感谢您注册 ZenStory。请输入下方的验证码完成注册流程：",
            "warning": "此验证码将在 {expiry} 分钟后过期。如果您没有请求此验证码，请忽略此邮件。",
            "support": "需要帮助？请访问 zenstory.ai。",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "您收到此邮件是因为您注册了 ZenStory 账号。",
        },
        "zh-TW": {
            "title": "驗證你的電子郵件",
            "greeting": "你好，",
            "instruction": "感謝你註冊 ZenStory。請輸入下方的驗證碼以完成註冊：",
            "warning": "此驗證碼將在 {expiry} 分鐘後過期。如果這不是你本人操作，忽略這封信件即可。",
            "support": "需要協助？請前往 zenstory.ai。",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "你收到這封信件，是因為你註冊了 ZenStory 帳號。",
        },
        "id": {
            "title": "Verifikasi Email Anda",
            "greeting": "Halo,",
            "instruction": "Terima kasih telah mendaftar di ZenStory. Silakan masukkan kode verifikasi di bawah ini untuk menyelesaikan pendaftaran Anda:",
            "warning": "Kode ini berlaku selama {expiry} menit. Jika Anda tidak meminta kode ini, abaikan saja email ini.",
            "support": "Butuh bantuan? Kunjungi zenstory.ai.",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "Anda menerima email ini karena Anda mendaftar akun ZenStory.",
        },
        "pt": {
            "title": "Verifique seu e-mail",
            "greeting": "Olá,",
            "instruction": "Obrigado por se cadastrar no ZenStory. Digite o código de verificação abaixo para concluir seu cadastro:",
            "warning": "Este código expira em {expiry} minutos. Se você não solicitou este código, pode ignorar este e-mail.",
            "support": "Precisa de ajuda? Acesse zenstory.ai.",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "Você recebeu este e-mail porque criou uma conta no ZenStory.",
        },
        "es": {
            "title": "Verifica tu correo electrónico",
            "greeting": "Hola,",
            "instruction": "Gracias por registrarte en ZenStory. Ingresa el siguiente código de verificación para completar tu registro:",
            "warning": "Este código vence en {expiry} minutos. Si no solicitaste este código, puedes ignorar este correo.",
            "support": "¿Necesitas ayuda? Visita zenstory.ai.",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "Recibes este correo porque te registraste en ZenStory.",
        },
        "ja": {
            "title": "メールアドレスの確認",
            "greeting": "こんにちは。",
            "instruction": "ZenStoryへのご登録ありがとうございます。以下の認証コードを入力して登録を完了してください：",
            "warning": "この認証コードは{expiry}分で有効期限が切れます。心当たりがない場合は、このメールを無視してください。",
            "support": "お困りの場合は、zenstory.ai をご覧ください。",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "このメールは、ZenStoryにご登録いただいた方にお送りしています。",
        },
        "ko": {
            "title": "이메일을 인증해 주세요",
            "greeting": "안녕하세요,",
            "instruction": "ZenStory에 가입해 주셔서 감사해요. 아래 인증 코드를 입력해 가입을 완료해 주세요.",
            "warning": "이 인증 코드는 {expiry}분 후 만료돼요. 직접 요청하지 않았다면 이 메일은 무시하셔도 돼요.",
            "support": "도움이 필요하면 zenstory.ai를 방문해 주세요.",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "ZenStory 계정 가입을 진행해 이 메일이 발송되었어요.",
        },
        "vi": {
            "title": "Xác minh email của bạn",
            "greeting": "Xin chào,",
            "instruction": "Cảm ơn bạn đã đăng ký ZenStory. Hãy nhập mã xác minh bên dưới để hoàn tất đăng ký:",
            "warning": "Mã này sẽ hết hạn sau {expiry} phút. Nếu bạn không yêu cầu mã này, hãy bỏ qua email này.",
            "support": "Cần hỗ trợ? Truy cập zenstory.ai.",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "Bạn nhận được email này vì bạn đã đăng ký tài khoản ZenStory.",
        },
    },
    EMAIL_PURPOSE_PASSWORD_RESET: {
        "en": {
            "title": "Reset your ZenStory password",
            "greeting": "Hi there,",
            "instruction": "Someone asked to reset the password for this ZenStory account. Enter this code on the reset page to set a new password:",
            "warning": "The code expires in {expiry} minutes and works once. If this wasn't you, just ignore this email. Your password stays the same.",
            "support": "Need help? Email support@zenstory.ai.",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "You're receiving this email because a password reset was requested for your ZenStory account.",
        },
        "zh": {
            "title": "重设你的 ZenStory 密码",
            "greeting": "你好，",
            "instruction": "有人申请重设这个 ZenStory 账号的密码。在重设页面输入下面的验证码，就可以设置新密码：",
            "warning": "验证码 {expiry} 分钟内有效，只能用一次。如果不是你本人操作，忽略这封邮件即可，密码不会改变。",
            "support": "需要帮助？发邮件给 support@zenstory.ai。",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "你收到这封邮件，是因为有人为你的 ZenStory 账号申请了重设密码。",
        },
        "zh-TW": {
            "title": "重新設定你的 ZenStory 密碼",
            "greeting": "你好，",
            "instruction": "有人申請重新設定這個 ZenStory 帳號的密碼。在重設頁面輸入下方驗證碼，即可設定新密碼：",
            "warning": "驗證碼在 {expiry} 分鐘內有效，且僅能使用一次。如果不是你本人操作，忽略這封信件即可，你的密碼不會改變。",
            "support": "需要協助？請來信 support@zenstory.ai。",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "你收到這封信件，是因為有人為你的 ZenStory 帳號申請了重新設定密碼。",
        },
        "id": {
            "title": "Atur ulang kata sandi ZenStory Anda",
            "greeting": "Halo,",
            "instruction": "Seseorang meminta pengaturan ulang kata sandi untuk akun ZenStory ini. Masukkan kode berikut di halaman pengaturan ulang untuk membuat kata sandi baru:",
            "warning": "Kode ini berlaku selama {expiry} menit dan hanya dapat digunakan satu kali. Jika ini bukan Anda, abaikan saja email ini dan kata sandi Anda tetap sama.",
            "support": "Butuh bantuan? Kirim email ke support@zenstory.ai.",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "Anda menerima email ini karena ada permintaan pengaturan ulang kata sandi untuk akun ZenStory Anda.",
        },
        "pt": {
            "title": "Redefina sua senha do ZenStory",
            "greeting": "Olá,",
            "instruction": "Alguém solicitou a redefinição da senha desta conta do ZenStory. Digite este código na página de redefinição para criar uma nova senha:",
            "warning": "O código expira em {expiry} minutos e funciona apenas uma vez. Se não foi você, ignore este e-mail. Sua senha continuará a mesma.",
            "support": "Precisa de ajuda? Envie um e-mail para support@zenstory.ai.",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "Você recebeu este e-mail porque foi solicitada a redefinição de senha da sua conta do ZenStory.",
        },
        "es": {
            "title": "Restablece tu contraseña de ZenStory",
            "greeting": "Hola,",
            "instruction": "Alguien solicitó restablecer la contraseña de esta cuenta de ZenStory. Ingresa este código en la página de restablecimiento para crear una nueva contraseña:",
            "warning": "El código vence en {expiry} minutos y solo sirve una vez. Si no fuiste tú, ignora este correo; tu contraseña seguirá igual.",
            "support": "¿Necesitas ayuda? Escribe a support@zenstory.ai.",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "Recibes este correo porque se solicitó restablecer la contraseña de tu cuenta de ZenStory.",
        },
        "ja": {
            "title": "ZenStoryのパスワード再設定",
            "greeting": "こんにちは。",
            "instruction": "このZenStoryアカウントのパスワード再設定がリクエストされました。再設定ページで以下の認証コードを入力し、新しいパスワードを設定してください：",
            "warning": "この認証コードの有効期限は{expiry}分間で、1回のみ使用できます。心当たりがない場合は、このメールを無視してください。パスワードは変更されません。",
            "support": "お困りの場合は support@zenstory.ai までご連絡ください。",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "このメールは、お使いのZenStoryアカウントでパスワード再設定がリクエストされたためお送りしています。",
        },
        "ko": {
            "title": "ZenStory 비밀번호 재설정",
            "greeting": "안녕하세요,",
            "instruction": "이 ZenStory 계정의 비밀번호 재설정이 요청되었어요. 재설정 페이지에 아래 인증 코드를 입력해 새 비밀번호를 설정해 주세요.",
            "warning": "이 코드는 {expiry}분 동안 유효하며 한 번만 사용할 수 있어요. 직접 요청하지 않았다면 이 메일을 무시해 주세요. 기존 비밀번호는 그대로 유지돼요.",
            "support": "도움이 필요하면 support@zenstory.ai로 문의해 주세요.",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "ZenStory 계정의 비밀번호 재설정이 요청되어 이 메일이 발송되었어요.",
        },
        "vi": {
            "title": "Đặt lại mật khẩu ZenStory của bạn",
            "greeting": "Xin chào,",
            "instruction": "Có yêu cầu đặt lại mật khẩu cho tài khoản ZenStory này. Hãy nhập mã bên dưới trên trang đặt lại để tạo mật khẩu mới:",
            "warning": "Mã có hiệu lực trong {expiry} phút và chỉ dùng được một lần. Nếu không phải bạn thực hiện, hãy bỏ qua email này; mật khẩu của bạn sẽ không thay đổi.",
            "support": "Cần hỗ trợ? Gửi email tới support@zenstory.ai.",
            "footer": "© 2026 ZenStory · zenstory.ai",
            "unsubscribe": "Bạn nhận được email này vì có yêu cầu đặt lại mật khẩu cho tài khoản ZenStory của bạn.",
        },
    },
}


async def send_verification_email(
    email: str,
    code: str,
    expiry_minutes: int = 5,
    language: str = "zh",
    purpose: str = EMAIL_PURPOSE_REGISTRATION,
) -> bool:
    """
    Send a verification code email to the user.

    Args:
        email: Recipient email address
        code: 6-digit verification code (never logged)
        expiry_minutes: Expiry time in minutes (default: 5)
        language: Email language ('zh' or 'en', default: 'zh')
        purpose: 'registration' (default) or 'password_reset'; picks subject and body

    Returns:
        bool: True if successful, False otherwise
    """
    try:
        if not RESEND_API_KEY:
            log_with_context(
                logger,
                30,  # WARNING
                "Resend API key not configured",
            )
            return False

        # Purpose- and language-specific content across all 9 supported locales
        email_lang = _resolve_email_language(language)
        html_lang = _HTML_LANG_MAP.get(email_lang, "en")
        content_by_language = _EMAIL_CONTENT.get(purpose, _EMAIL_CONTENT[EMAIL_PURPOSE_REGISTRATION])
        email_content = content_by_language.get(email_lang, content_by_language["en"])

        # Create HTML email content (minimal, clean design inspired by Linear/Notion)
        html_content = f"""
        <!DOCTYPE html>
        <html lang="{html_lang}">
        <head>
            <meta charset="UTF-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <title>{email_content['title']}</title>
        </head>
        <body style="margin:0;padding:0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;background-color:#ffffff;color:#1a1a1a;line-height:1.6;">
            <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="background-color:#ffffff;">
                <tr>
                    <td style="padding:48px 24px;">
                        <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="max-width:480px;margin:0 auto;">
                            <!-- Logo -->
                            <tr>
                                <td style="padding-bottom:40px;">
                                    <span style="font-size:20px;font-weight:600;color:#1a1a1a;letter-spacing:-0.3px;">ZenStory</span>
                                </td>
                            </tr>

                            <!-- Greeting -->
                            <tr>
                                <td style="padding-bottom:24px;">
                                    <p style="margin:0;font-size:15px;color:#1a1a1a;">{email_content['greeting']}</p>
                                </td>
                            </tr>

                            <!-- Instruction -->
                            <tr>
                                <td style="padding-bottom:32px;">
                                    <p style="margin:0;font-size:15px;color:#666666;line-height:1.7;">{email_content['instruction']}</p>
                                </td>
                            </tr>

                            <!-- Verification Code -->
                            <tr>
                                <td style="padding-bottom:32px;">
                                    <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%">
                                        <tr>
                                            <td style="background-color:#f7f7f8;border-radius:12px;padding:28px 24px;text-align:center;">
                                                <span style="font-family:'SF Mono',Monaco,Consolas,monospace;font-size:32px;font-weight:600;letter-spacing:8px;color:#1a1a1a;">{code}</span>
                                            </td>
                                        </tr>
                                    </table>
                                </td>
                            </tr>

                            <!-- Warning -->
                            <tr>
                                <td style="padding-bottom:40px;">
                                    <p style="margin:0;font-size:14px;color:#999999;line-height:1.6;">{email_content['warning'].format(expiry=expiry_minutes)}</p>
                                </td>
                            </tr>

                            <!-- Divider -->
                            <tr>
                                <td style="padding-bottom:24px;">
                                    <div style="height:1px;background-color:#eeeeee;"></div>
                                </td>
                            </tr>

                            <!-- Footer -->
                            <tr>
                                <td>
                                    <p style="margin:0 0 8px 0;font-size:13px;color:#999999;">{email_content['footer']}</p>
                                    <p style="margin:0;font-size:12px;color:#cccccc;">{email_content['unsubscribe']}</p>
                                </td>
                            </tr>
                        </table>
                    </td>
                </tr>
            </table>
        </body>
        </html>
        """

        # Send email using Resend
        params = {
            "from": f"ZenStory <{RESEND_FROM_EMAIL}>",
            "to": [validate_email(email, check_deliverability=False).ascii_email or email],
            "subject": email_content['title'],
            "html": html_content,
        }

        # The SDK call is blocking HTTP; run it in a worker thread.
        r = await asyncio.to_thread(resend.Emails.send, params)  # type: ignore[arg-type]

        if r.get("id"):
            log_with_context(
                logger,
                20,  # INFO
                "Verification email sent successfully",
                email=email,
                language=language,
                purpose=purpose,
            )
            return True
        else:
            log_with_context(
                logger,
                40,  # ERROR
                "Failed to send verification email",
                email=email,
                language=language,
                purpose=purpose,
                error=str(r),  # type: ignore[attr-defined]
            )
            return False

    except Exception as e:
        log_with_context(
            logger,
            40,  # ERROR
            "Error sending verification email",
            email=email,
            error=str(e),
            error_type=type(e).__name__,
        )
        if (
            isinstance(e, ValidationError)
            and purpose == EMAIL_PURPOSE_REGISTRATION
            and str(e.code) in {"400", "422"}
            and e.error_type == "validation_error"
            and e.message.lower().startswith("invalid `to` field")
        ):
            raise InvalidRecipientError("Recipient address was rejected") from e
        return False


RENEWAL_STAGE_BEFORE_EXPIRY = "before_expiry"
RENEWAL_STAGE_AFTER_EXPIRY = "after_expiry"
RENEWAL_REPLY_TO = os.getenv("RENEWAL_REPLY_TO_EMAIL", "support@zenstory.ai")

# Only subscription facts go into these emails: never project names, word
# counts or anything else the author wrote, and never internal cost backstops.
_RENEWAL_CONTENT: dict[str, dict[str, dict[str, str]]] = {
    RENEWAL_STAGE_BEFORE_EXPIRY: {
        "en": {
            "subject": "Your ZenStory Pro ends on {date}",
            "body_exhausted": "Your ZenStory Pro ends on {date}. Your Free AI message trial has already been used up, so AI writing will pause after expiry; all your projects and files stay ready to open and edit.",
            "body_remaining": "Your ZenStory Pro ends on {date}. Your account then moves to the Free plan with {remaining} free trial AI {message_word} left (up to {daily} a day, {lifetime} total), and all your projects and files stay ready to open and edit.",
            "body_remaining_low": "Your ZenStory Pro ends on {date}. Your account then moves to the Free plan with {remaining} free trial AI {message_word} left ({lifetime} total), and all your projects and files stay ready to open and edit.",
            "renewal": "If you renew before then, the new 30 days start on {date}.",
            "renewal_exhausted": "If you renew before then, the new 30 days start on {date} with unlimited AI messages.",
            "action": "Renew Pro",
        },
        "zh": {
            "subject": "你的 ZenStory Pro 将在{date}到期",
            "body_exhausted": "你的 ZenStory Pro 将在{date}到期。你的免费 AI 消息体验额度已经用完，到期后将无法继续使用 AI 写作；已有的作品和文件都会保留，照常可以打开和编辑。",
            "body_remaining": "你的 ZenStory Pro 将在{date}到期。到期后账号回到免费版，还剩 {remaining} 条免费 AI 体验消息（每天最多 {daily} 条，免费版共 {lifetime} 条上限），已有的作品和文件都会保留，照常可以打开和编辑。",
            "body_remaining_low": "你的 ZenStory Pro 将在{date}到期。到期后账号回到免费版，仅剩 {remaining} 条免费 AI 体验消息（免费版共 {lifetime} 条上限），已有的作品和文件都会保留，照常可以打开和编辑。",
            "renewal": "到期前续费，新的 30 天从{date}接着算。",
            "renewal_exhausted": "到期前续费，新的 30 天从{date}接着算，继续不限条数使用 AI 写作。",
            "action": "续费 Pro",
        },
        "zh-TW": {
            "subject": "你的 ZenStory Pro 將於 {date} 到期",
            "body_exhausted": "你的 ZenStory Pro 將於 {date} 到期。你的免費 AI 訊息體驗額度已經用完，到期後將暫停使用 AI 寫作；你所有的專案與檔案都會完整保留，照常可以開啟和編輯。",
            "body_remaining": "你的 ZenStory Pro 將於 {date} 到期。到期後帳號將切換回免費版，還剩 {remaining} 則免費 AI 體驗訊息（每天最多 {daily} 則，免費版共 {lifetime} 則上限），你所有的專案與檔案都會保留，照常可以開啟和編輯。",
            "body_remaining_low": "你的 ZenStory Pro 將於 {date} 到期。到期後帳號將切換回免費版，僅剩 {remaining} 則免費 AI 體驗訊息（免費版共 {lifetime} 則上限），你所有的專案與檔案都會保留，照常可以開啟和編輯。",
            "renewal": "到期前續訂，新的 30 天將從 {date} 接續計算。",
            "renewal_exhausted": "到期前續訂，新的 30 天將從 {date} 接續計算，繼續享有不限則數的 AI 寫作。",
            "action": "續訂 Pro",
        },
        "id": {
            "subject": "ZenStory Pro Anda berakhir pada {date}",
            "body_exhausted": "ZenStory Pro Anda akan berakhir pada {date}. Kuota uji coba pesan AI Gratis Anda sudah habis, sehingga penulisan AI akan dijeda setelah masa aktif berakhir; semua proyek dan file Anda tetap bisa dibuka dan diedit kapan saja.",
            "body_remaining": "ZenStory Pro Anda akan berakhir pada {date}. Setelah itu, akun Anda akan kembali ke paket Gratis dengan sisa {remaining} pesan AI uji coba gratis (hingga {daily} per hari, total {lifetime}), dan semua proyek serta file Anda tetap bisa dibuka dan diedit.",
            "body_remaining_low": "ZenStory Pro Anda akan berakhir pada {date}. Setelah itu, akun Anda akan kembali ke paket Gratis dengan sisa {remaining} pesan AI uji coba gratis (total {lifetime}), dan semua proyek serta file Anda tetap bisa dibuka dan diedit.",
            "renewal": "Jika Anda memperpanjang sebelum tanggal tersebut, 30 hari berikutnya dimulai dari {date}.",
            "renewal_exhausted": "Jika Anda memperpanjang sebelum tanggal tersebut, 30 hari berikutnya dimulai dari {date} dengan pesan AI tanpa batas.",
            "action": "Perpanjang Pro",
        },
        "pt": {
            "subject": "Seu ZenStory Pro termina em {date}",
            "body_exhausted": "Seu ZenStory Pro termina em {date}. Seu teste gratuito de mensagens de IA já foi usado, então a escrita com IA será pausada após o vencimento; todos os seus projetos e arquivos continuam disponíveis para abrir e editar.",
            "body_remaining": "Seu ZenStory Pro termina em {date}. Depois disso, sua conta volta ao plano Gratuito com {remaining} {message_word} (até {daily} por dia, {lifetime} no total), e todos os seus projetos e arquivos continuam disponíveis para abrir e editar.",
            "body_remaining_low": "Seu ZenStory Pro termina em {date}. Depois disso, sua conta volta ao plano Gratuito com {remaining} {message_word} ({lifetime} no total), e todos os seus projetos e arquivos continuam disponíveis para abrir e editar.",
            "renewal": "Se você renovar antes disso, os novos 30 dias começam em {date}.",
            "renewal_exhausted": "Se você renovar antes disso, os novos 30 dias começam em {date} com mensagens de IA ilimitadas.",
            "action": "Renovar Pro",
        },
        "es": {
            "subject": "Tu ZenStory Pro termina el {date}",
            "body_exhausted": "Tu ZenStory Pro termina el {date}. Ya usaste tu prueba gratuita de mensajes de IA, así que la escritura con IA se pausará al vencer; todos tus proyectos y archivos seguirán disponibles para abrir y editar.",
            "body_remaining": "Tu ZenStory Pro termina el {date}. Luego tu cuenta pasará al plan Gratuito con {remaining} {message_word} (hasta {daily} al día, {lifetime} en total), y todos tus proyectos y archivos seguirán disponibles para abrir y editar.",
            "body_remaining_low": "Tu ZenStory Pro termina el {date}. Luego tu cuenta pasará al plan Gratuito con {remaining} {message_word} ({lifetime} en total), y todos tus proyectos y archivos seguirán disponibles para abrir y editar.",
            "renewal": "Si renuevas antes de esa fecha, los nuevos 30 días comenzarán el {date}.",
            "renewal_exhausted": "Si renuevas antes de esa fecha, los nuevos 30 días comenzarán el {date} con mensajes de IA ilimitados.",
            "action": "Renovar Pro",
        },
        "ja": {
            "subject": "ZenStory Proの有効期限は{date}までです",
            "body_exhausted": "お使いのZenStory Proは{date}に終了します。無料版のAIメッセージ体験枠はすでに使い切っているため、期限後はAI執筆が一時停止されます。すべてのプロジェクトやファイルは引き続き閲覧・編集できます。",
            "body_remaining": "お使いのZenStory Proは{date}に終了します。期限後は無料プランへ移行し、無料体験AIメッセージの残りは{remaining}通となります（1日最大{daily}通・合計{lifetime}通まで）。すべてのプロジェクトやファイルは引き続き閲覧・編集できます。",
            "body_remaining_low": "お使いのZenStory Proは{date}に終了します。期限後は無料プランへ移行し、無料体験AIメッセージの残りは{remaining}通となります（合計{lifetime}通まで）。すべてのプロジェクトやファイルは引き続き閲覧・編集できます。",
            "renewal": "期限前に更新いただくと、新しい30日間は{date}から継続されます。",
            "renewal_exhausted": "期限前に更新いただくと、新しい30日間は{date}から継続され、AIメッセージを無制限でご利用いただけます。",
            "action": "Proを更新",
        },
        "ko": {
            "subject": "ZenStory Pro가 {date}에 만료돼요",
            "body_exhausted": "사용 중인 ZenStory Pro가 {date}에 만료돼요. 무료 AI 메시지 체험 횟수를 모두 사용했기 때문에 만료 후에는 AI 집필이 일시 중지돼요. 기존 프로젝트와 파일은 모두 그대로 남아 언제든 열고 편집할 수 있어요.",
            "body_remaining": "사용 중인 ZenStory Pro가 {date}에 만료돼요. 만료 후에는 무료 플랜으로 전환되며 무료 체험 AI 메시지가 {remaining}회 남아요(하루 최대 {daily}회, 총 {lifetime}회). 기존 프로젝트와 파일은 모두 그대로 열고 편집할 수 있어요.",
            "body_remaining_low": "사용 중인 ZenStory Pro가 {date}에 만료돼요. 만료 후에는 무료 플랜으로 전환되며 무료 체험 AI 메시지가 {remaining}회 남아요(총 {lifetime}회). 기존 프로젝트와 파일은 모두 그대로 열고 편집할 수 있어요.",
            "renewal": "만료 전에 갱신하면 새 30일 기간이 {date}부터 이어서 적용돼요.",
            "renewal_exhausted": "만료 전에 갱신하면 새 30일 기간이 {date}부터 이어서 적용되며, AI 메시지를 무제한으로 계속 사용할 수 있어요.",
            "action": "Pro 갱신하기",
        },
        "vi": {
            "subject": "Gói ZenStory Pro của bạn sẽ hết hạn vào {date}",
            "body_exhausted": "Gói ZenStory Pro của bạn sẽ hết hạn vào {date}. Bạn đã dùng hết lượt tin nhắn AI dùng thử miễn phí, nên tính năng viết bằng AI sẽ tạm dừng sau khi hết hạn; toàn bộ dự án và tệp của bạn vẫn được giữ nguyên để mở và chỉnh sửa.",
            "body_remaining": "Gói ZenStory Pro của bạn sẽ hết hạn vào {date}. Sau đó tài khoản sẽ chuyển về gói Miễn phí với {remaining} tin nhắn AI dùng thử miễn phí còn lại (tối đa {daily} tin mỗi ngày, tổng cộng {lifetime} tin), và toàn bộ dự án cũng như tệp của bạn vẫn sẵn sàng để mở và chỉnh sửa.",
            "body_remaining_low": "Gói ZenStory Pro của bạn sẽ hết hạn vào {date}. Sau đó tài khoản sẽ chuyển về gói Miễn phí với {remaining} tin nhắn AI dùng thử miễn phí còn lại (tổng cộng {lifetime} tin), và toàn bộ dự án cũng như tệp của bạn vẫn sẵn sàng để mở và chỉnh sửa.",
            "renewal": "Nếu bạn gia hạn trước ngày này, 30 ngày mới sẽ tính tiếp từ {date}.",
            "renewal_exhausted": "Nếu bạn gia hạn trước ngày này, 30 ngày mới sẽ tính tiếp từ {date} với tin nhắn AI không giới hạn.",
            "action": "Gia hạn Pro",
        },
    },
    RENEWAL_STAGE_AFTER_EXPIRY: {
        "en": {
            "subject": "Your ZenStory Pro has ended",
            "body_exhausted": "Your ZenStory Pro ended on {date}. Your Free AI message trial has been used up, so AI writing is currently paused; all your projects and files are still there to open and edit.",
            "body_remaining": "Your ZenStory Pro ended on {date}. Your account is now on the Free plan with {remaining} free trial AI {message_word} left (up to {daily} a day, {lifetime} total), and all your projects and files are still there to open and edit.",
            "body_remaining_low": "Your ZenStory Pro ended on {date}. Your account is now on the Free plan with {remaining} free trial AI {message_word} left ({lifetime} total), and all your projects and files are still there to open and edit.",
            "renewal": "If you renew, Pro runs for 30 days from the day you pay.",
            "renewal_exhausted": "If you renew, Pro runs for 30 days from the day you pay and restores unlimited AI messages.",
            "action": "Renew Pro",
        },
        "zh": {
            "subject": "你的 ZenStory Pro 已到期",
            "body_exhausted": "你的 ZenStory Pro 已在{date}到期。你的免费 AI 消息体验额度已用完，目前无法继续使用 AI 写作；作品和文件都还在，照常可以打开和编辑。",
            "body_remaining": "你的 ZenStory Pro 已在{date}到期。账号现在是免费版，还剩 {remaining} 条免费 AI 体验消息（每天最多 {daily} 条，免费版共 {lifetime} 条上限），作品和文件都还在，照常可以打开和编辑。",
            "body_remaining_low": "你的 ZenStory Pro 已在{date}到期。账号现在是免费版，仅剩 {remaining} 条免费 AI 体验消息（免费版共 {lifetime} 条上限），作品和文件都还在，照常可以打开和编辑。",
            "renewal": "重新开通后，Pro 从付款当天起算 30 天。",
            "renewal_exhausted": "重新开通后，Pro 从付款当天起算 30 天，立即恢复不限条数 AI 写作。",
            "action": "重新开通 Pro",
        },
        "zh-TW": {
            "subject": "你的 ZenStory Pro 已到期",
            "body_exhausted": "你的 ZenStory Pro 已於 {date} 到期。你的免費 AI 訊息體驗額度已用完，目前暫時無法使用 AI 寫作；所有專案與檔案都完整保留，照常可以開啟和編輯。",
            "body_remaining": "你的 ZenStory Pro 已於 {date} 到期。帳號目前已切換為免費版，還剩 {remaining} 則免費 AI 體驗訊息（每天最多 {daily} 則，免費版共 {lifetime} 則上限），所有專案與檔案都還在，照常可以開啟和編輯。",
            "body_remaining_low": "你的 ZenStory Pro 已於 {date} 到期。帳號目前已切換為免費版，僅剩 {remaining} 則免費 AI 體驗訊息（免費版共 {lifetime} 則上限），所有專案與檔案都還在，照常可以開啟和編輯。",
            "renewal": "重新續訂後，Pro 將從付款當天起算 30 天。",
            "renewal_exhausted": "重新續訂後，Pro 將從付款當天起算 30 天，並立即恢復不限則數 AI 寫作。",
            "action": "重新續訂 Pro",
        },
        "id": {
            "subject": "ZenStory Pro Anda telah berakhir",
            "body_exhausted": "ZenStory Pro Anda berakhir pada {date}. Kuota uji coba pesan AI Gratis Anda sudah habis, sehingga penulisan AI sedang dijeda; semua proyek dan file Anda tetap tersimpan untuk dibuka dan diedit.",
            "body_remaining": "ZenStory Pro Anda berakhir pada {date}. Akun Anda kini berada di paket Gratis dengan sisa {remaining} pesan AI uji coba gratis (hingga {daily} per hari, total {lifetime}), dan semua proyek serta file Anda tetap tersimpan untuk dibuka dan diedit.",
            "body_remaining_low": "ZenStory Pro Anda berakhir pada {date}. Akun Anda kini berada di paket Gratis dengan sisa {remaining} pesan AI uji coba gratis (total {lifetime}), dan semua proyek serta file Anda tetap tersimpan untuk dibuka dan diedit.",
            "renewal": "Jika Anda memperpanjang, masa aktif Pro berlaku 30 hari sejak tanggal pembayaran.",
            "renewal_exhausted": "Jika Anda memperpanjang, masa aktif Pro berlaku 30 hari sejak tanggal pembayaran dan langsung memulihkan pesan AI tanpa batas.",
            "action": "Perpanjang Pro",
        },
        "pt": {
            "subject": "Seu ZenStory Pro terminou",
            "body_exhausted": "Seu ZenStory Pro terminou em {date}. Seu teste gratuito de mensagens de IA já foi usado, então a escrita com IA está pausada no momento; todos os seus projetos e arquivos continuam lá para abrir e editar.",
            "body_remaining": "Seu ZenStory Pro terminou em {date}. Sua conta agora está no plano Gratuito com {remaining} {message_word} (até {daily} por dia, {lifetime} no total), e todos os seus projetos e arquivos continuam lá para abrir e editar.",
            "body_remaining_low": "Seu ZenStory Pro terminou em {date}. Sua conta agora está no plano Gratuito com {remaining} {message_word} ({lifetime} no total), e todos os seus projetos e arquivos continuam lá para abrir e editar.",
            "renewal": "Se você renovar, o Pro vale por 30 dias a partir da data do pagamento.",
            "renewal_exhausted": "Se você renovar, o Pro vale por 30 dias a partir da data do pagamento e restaura mensagens de IA ilimitadas.",
            "action": "Renovar Pro",
        },
        "es": {
            "subject": "Tu ZenStory Pro ha terminado",
            "body_exhausted": "Tu ZenStory Pro terminó el {date}. Ya usaste tu prueba gratuita de mensajes de IA, así que la escritura con IA está pausada por ahora; todos tus proyectos y archivos siguen ahí para abrir y editar.",
            "body_remaining": "Tu ZenStory Pro terminó el {date}. Tu cuenta ahora está en el plan Gratuito con {remaining} {message_word} (hasta {daily} al día, {lifetime} en total), y todos tus proyectos y archivos siguen ahí para abrir y editar.",
            "body_remaining_low": "Tu ZenStory Pro terminó el {date}. Tu cuenta ahora está en el plan Gratuito con {remaining} {message_word} ({lifetime} en total), y todos tus proyectos y archivos siguen ahí para abrir y editar.",
            "renewal": "Si renuevas, Pro se activa por 30 días desde la fecha de pago.",
            "renewal_exhausted": "Si renuevas, Pro se activa por 30 días desde la fecha de pago y restablece los mensajes de IA ilimitados.",
            "action": "Renovar Pro",
        },
        "ja": {
            "subject": "ZenStory Proの有効期限が終了しました",
            "body_exhausted": "お使いのZenStory Proは{date}に終了しました。無料版のAIメッセージ体験枠を使い切っているため、現在AI執筆は一時停止中です。プロジェクトやファイルはすべてそのまま残っており、閲覧・編集できます。",
            "body_remaining": "お使いのZenStory Proは{date}に終了しました。現在は無料プランとなっており、無料体験AIメッセージの残りは{remaining}通です（1日最大{daily}通・合計{lifetime}通まで）。プロジェクトやファイルはすべてそのまま閲覧・編集できます。",
            "body_remaining_low": "お使いのZenStory Proは{date}に終了しました。現在は無料プランとなっており、無料体験AIメッセージの残りは{remaining}通です（合計{lifetime}通まで）。プロジェクトやファイルはすべてそのまま閲覧・編集できます。",
            "renewal": "更新いただくと、お支払い日から30日間Proをご利用いただけます。",
            "renewal_exhausted": "更新いただくと、お支払い日から30日間Proをご利用いただけ、AIメッセージ無制限がすぐに再開されます。",
            "action": "Proを更新",
        },
        "ko": {
            "subject": "ZenStory Pro가 만료되었어요",
            "body_exhausted": "사용하던 ZenStory Pro가 {date}에 만료되었어요. 무료 AI 메시지 체험 횟수를 모두 사용해 현재 AI 집필이 일시 중지된 상태예요. 프로젝트와 파일은 모두 그대로 남아 있어 언제든 열고 편집할 수 있어요.",
            "body_remaining": "사용하던 ZenStory Pro가 {date}에 만료되었어요. 현재 계정은 무료 플랜이며 무료 체험 AI 메시지가 {remaining}회 남아 있어요(하루 최대 {daily}회, 총 {lifetime}회). 프로젝트와 파일은 모두 그대로 열고 편집할 수 있어요.",
            "body_remaining_low": "사용하던 ZenStory Pro가 {date}에 만료되었어요. 현재 계정은 무료 플랜이며 무료 체험 AI 메시지가 {remaining}회 남아 있어요(총 {lifetime}회). 프로젝트와 파일은 모두 그대로 열고 편집할 수 있어요.",
            "renewal": "다시 갱신하면 결제한 날부터 30일 동안 Pro가 적용돼요.",
            "renewal_exhausted": "다시 갱신하면 결제한 날부터 30일 동안 Pro가 적용되고, AI 메시지 무제한이 바로 복구돼요.",
            "action": "Pro 갱신하기",
        },
        "vi": {
            "subject": "Gói ZenStory Pro của bạn đã hết hạn",
            "body_exhausted": "Gói ZenStory Pro của bạn đã hết hạn vào {date}. Bạn đã dùng hết lượt tin nhắn AI dùng thử miễn phí nên tính năng viết bằng AI hiện đang tạm dừng; toàn bộ dự án và tệp của bạn vẫn còn nguyên để mở và chỉnh sửa.",
            "body_remaining": "Gói ZenStory Pro của bạn đã hết hạn vào {date}. Tài khoản của bạn hiện đang ở gói Miễn phí với {remaining} tin nhắn AI dùng thử miễn phí còn lại (tối đa {daily} tin mỗi ngày, tổng cộng {lifetime} tin), và toàn bộ dự án cũng như tệp của bạn vẫn còn nguyên để mở và chỉnh sửa.",
            "body_remaining_low": "Gói ZenStory Pro của bạn đã hết hạn vào {date}. Tài khoản của bạn hiện đang ở gói Miễn phí với {remaining} tin nhắn AI dùng thử miễn phí còn lại (tổng cộng {lifetime} tin), và toàn bộ dự án cũng như tệp của bạn vẫn còn nguyên để mở và chỉnh sửa.",
            "renewal": "Nếu bạn gia hạn, gói Pro sẽ có hiệu lực 30 ngày kể từ ngày thanh toán.",
            "renewal_exhausted": "Nếu bạn gia hạn, gói Pro sẽ có hiệu lực 30 ngày kể từ ngày thanh toán và khôi phục ngay tin nhắn AI không giới hạn.",
            "action": "Gia hạn Pro",
        },
    },
}

_RENEWAL_SHARED: dict[str, dict[str, str]] = {
    "en": {
        "greeting": "Hi there,",
        "reason": "You're receiving this email because your ZenStory account has Pro.",
    },
    "zh": {
        "greeting": "你好，",
        "reason": "你收到这封邮件，是因为你的 ZenStory 账号开通了 Pro。",
    },
    "zh-TW": {
        "greeting": "你好，",
        "reason": "你收到這封信件，是因為你的 ZenStory 帳號訂閱了 Pro。",
    },
    "id": {
        "greeting": "Halo,",
        "reason": "Anda menerima email ini karena akun ZenStory Anda menggunakan paket Pro.",
    },
    "pt": {
        "greeting": "Olá,",
        "reason": "Você recebeu este e-mail porque sua conta do ZenStory tem o plano Pro.",
    },
    "es": {
        "greeting": "Hola,",
        "reason": "Recibes este correo porque tu cuenta de ZenStory tiene el plan Pro.",
    },
    "ja": {
        "greeting": "こんにちは。",
        "reason": "このメールは、ZenStoryアカウントでProをご利用の方にお送りしています。",
    },
    "ko": {
        "greeting": "안녕하세요,",
        "reason": "ZenStory 계정에서 Pro를 이용 중이어서 이 메일이 발송되었어요.",
    },
    "vi": {
        "greeting": "Xin chào,",
        "reason": "Bạn nhận được email này vì tài khoản ZenStory của bạn đang sử dụng gói Pro.",
    },
}

_MONTH_NAMES: dict[str, tuple[str, ...]] = {
    "en": (
        "", "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    ),
    "id": (
        "", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
        "Juli", "Agustus", "September", "Oktober", "November", "Desember",
    ),
    "pt": (
        "", "janeiro", "fevereiro", "março", "abril", "maio", "junho",
        "julho", "agosto", "setembro", "outubro", "novembro", "dezembro",
    ),
    "es": (
        "", "enero", "febrero", "marzo", "abril", "mayo", "junio",
        "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
    ),
}


def _format_renewal_date(value: date, language: str) -> str:
    lang = _resolve_email_language(language)
    if lang in {"zh", "zh-TW", "ja"}:
        return f"{value.month}月{value.day}日"
    if lang == "ko":
        return f"{value.month}월 {value.day}일"
    if lang == "id":
        return f"{value.day} {_MONTH_NAMES['id'][value.month]}"
    if lang == "pt":
        return f"{value.day} de {_MONTH_NAMES['pt'][value.month]}"
    if lang == "es":
        return f"{value.day} de {_MONTH_NAMES['es'][value.month]}"
    if lang == "vi":
        return f"{value.day} tháng {value.month}"
    return f"{_MONTH_NAMES['en'][value.month]} {value.day}"


def _renewal_message_word(language: str, remaining: int) -> str:
    if language == "pt":
        return (
            "mensagem gratuita de IA restante"
            if remaining == 1
            else "mensagens gratuitas de IA restantes"
        )
    if language == "es":
        return (
            "mensaje de IA de prueba gratuito disponible"
            if remaining == 1
            else "mensajes de IA de prueba gratuitos disponibles"
        )
    return "message" if remaining == 1 else "messages"


def _render_renewal_copy(
    *,
    stage: str,
    language: str,
    shown_date: str,
    free_ai_lifetime_used: int,
    free_ai_lifetime_limit: int,
    free_ai_daily_limit: int,
) -> tuple[str, str, str, str]:
    resolved_lang = _resolve_email_language(language)
    stage_content = _RENEWAL_CONTENT[stage]
    content = stage_content.get(resolved_lang, stage_content["en"])
    lifetime_limit = max(0, free_ai_lifetime_limit)
    daily_limit = max(1, free_ai_daily_limit)
    remaining = max(0, lifetime_limit - max(0, free_ai_lifetime_used))
    subject = content["subject"].format(date=shown_date)
    if remaining == 0:
        body = content["body_exhausted"].format(date=shown_date)
        renewal = content["renewal_exhausted"].format(date=shown_date)
    else:
        body_key = "body_remaining" if remaining >= daily_limit else "body_remaining_low"
        body = content[body_key].format(
            date=shown_date,
            remaining=remaining,
            daily=daily_limit,
            lifetime=lifetime_limit,
            message_word=_renewal_message_word(resolved_lang, remaining),
        )
        renewal = content["renewal"].format(date=shown_date)
    return subject, body, renewal, content["action"]


def send_renewal_reminder_email(
    *,
    email: str,
    stage: str,
    expires_on: date,
    renew_url: str,
    language: str,
    user_id: str,
    free_ai_lifetime_used: int = 0,
    free_ai_lifetime_limit: int = 12,
    free_ai_daily_limit: int = 3,
) -> bool:
    """Send a Pro renewal reminder. Returns True when Resend accepted it.

    Logs carry the user id only, never the address.
    """
    if not RESEND_API_KEY:
        log_with_context(logger, 30, "Resend API key not configured", user_id=user_id)
        return False

    language = _resolve_email_language(language)
    html_lang = _HTML_LANG_MAP.get(language, "en")
    shared = _RENEWAL_SHARED.get(language, _RENEWAL_SHARED["en"])
    shown_date = _format_renewal_date(expires_on, language)
    subject, body, renewal, action = _render_renewal_copy(
        stage=stage,
        language=language,
        shown_date=shown_date,
        free_ai_lifetime_used=free_ai_lifetime_used,
        free_ai_lifetime_limit=free_ai_lifetime_limit,
        free_ai_daily_limit=free_ai_daily_limit,
    )
    paragraph = 'style="margin:0;font-size:15px;color:#444444;line-height:1.7;"'

    html_content = f"""
    <!DOCTYPE html>
    <html lang="{html_lang}">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>{escape(subject)}</title>
    </head>
    <body style="margin:0;padding:0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;background-color:#ffffff;color:#1a1a1a;line-height:1.6;">
        <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="background-color:#ffffff;">
            <tr>
                <td style="padding:48px 24px;">
                    <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="max-width:480px;margin:0 auto;">
                        <tr><td style="padding-bottom:40px;"><span style="font-size:20px;font-weight:600;color:#1a1a1a;letter-spacing:-0.3px;">ZenStory</span></td></tr>
                        <tr><td style="padding-bottom:24px;"><p style="margin:0;font-size:15px;color:#1a1a1a;">{escape(shared['greeting'])}</p></td></tr>
                        <tr><td style="padding-bottom:16px;"><p {paragraph}>{escape(body)}</p></td></tr>
                        <tr><td style="padding-bottom:32px;"><p {paragraph}>{escape(renewal)}</p></td></tr>
                        <tr>
                            <td style="padding-bottom:40px;">
                                <a href="{escape(renew_url)}" style="display:inline-block;background-color:#1a1a1a;color:#ffffff;text-decoration:none;font-size:15px;font-weight:600;padding:12px 24px;border-radius:8px;">{escape(action)}</a>
                            </td>
                        </tr>
                        <tr><td style="padding-bottom:24px;"><div style="height:1px;background-color:#eeeeee;"></div></td></tr>
                        <tr>
                            <td>
                                <p style="margin:0 0 8px 0;font-size:13px;color:#999999;">© 2026 ZenStory · zenstory.ai</p>
                                <p style="margin:0;font-size:12px;color:#cccccc;">{escape(shared['reason'])}</p>
                            </td>
                        </tr>
                    </table>
                </td>
            </tr>
        </table>
    </body>
    </html>
    """

    try:
        recipient = validate_email(email, check_deliverability=False).ascii_email or email
        params = {
            "from": f"ZenStory <{RESEND_FROM_EMAIL}>",
            "to": [recipient],
            "reply_to": RENEWAL_REPLY_TO,
            "subject": subject,
            "html": html_content,
        }
        r = resend.Emails.send(params)  # type: ignore[arg-type]
    except Exception as e:
        log_with_context(
            logger,
            40,  # ERROR
            "Error sending renewal reminder email",
            user_id=user_id,
            stage=stage,
            error_type=type(e).__name__,
        )
        return False

    if r.get("id"):
        log_with_context(logger, 20, "Renewal reminder email sent", user_id=user_id, stage=stage)
        return True
    log_with_context(logger, 40, "Renewal reminder email was not accepted", user_id=user_id, stage=stage)
    return False
