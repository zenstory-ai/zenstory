"""
Messages registry for internationalization.

Stores all API success messages and non-error messages across all 9 supported
canonical locales (zh, zh-TW, en, id, pt, es, ja, ko, vi).
Use {variable} placeholders and fill them with str.format(); a doubled
{{variable}} is an escaped brace and would reach the user verbatim.
"""


# 消息注册表,包含全部 9 个支持语言版本
MESSAGES: dict[str, dict[str, str]] = {
    "zh": {
        # ==================== Authentication Messages ====================
        "auth_register_success": "注册成功,请检查邮箱验证码以完成账户激活",
        "auth_register_delivery_pending": "账号已创建，验证码暂未发送，请重发或修改邮箱",
        "auth_login_success": "登录成功",
        "auth_logout_success": "登出成功",
        "auth_token_refresh_success": "令牌刷新成功",
        "auth_email_verified": "邮箱验证成功",
        "auth_verification_resent": "验证码已重新发送,请检查邮箱",
        "auth_password_reset_requested": "如果这个邮箱注册过 ZenStory，验证码已经发出，{minutes} 分钟内有效。",
        "auth_password_reset_success": "密码已重设，请用新密码登录",

        # ==================== Verification Messages ====================
        "verification_resend_cooldown": "验证码发送过于频繁,请在 {cooldown_seconds} 秒后重试",
        "verification_send_failed": "验证码发送失败,请稍后重试",
        "verification_email_failed": "邮件发送失败,请检查邮箱地址或稍后重试",
        "verification_error": "发送验证码时发生错误,请稍后重试",
        "verification_too_many_attempts": "验证码错误次数过多,请重新发送验证码",
        "verification_expired": "验证码已过期",
        "verification_not_exist": "验证码已过期或不存在",
        "verification_incorrect": "验证码错误,还剩 {count} 次尝试机会",
        "verification_verify_error": "验证时发生错误",
        "verification_send_success": "验证码已发送到您的邮箱",

        # ==================== Project Messages ====================
        "project_create_success": "项目创建成功",
        "project_update_success": "项目更新成功",
        "project_delete_success": "项目删除成功",

        # ==================== File Messages ====================
        "file_create_success": "文件创建成功",
        "file_update_success": "文件更新成功",
        "file_delete_success": "文件删除成功",
        "file_move_success": "文件移动成功",
        "file_title_too_long": "文件标题最多 {max_length} 个字符",
        "unknown_file": "未知文件",

        # ==================== Version Messages ====================
        "version_create_success": "版本创建成功",
        "version_delete_success": "版本删除成功",
        "version_rollback_success": "版本回滚成功",

        # ==================== Chat Messages ====================
        "chat_create_success": "对话会话创建成功",
        "chat_delete_success": "对话会话删除成功",

        # ==================== Export Messages ====================
        "export_start_success": "导出任务已开始",
        "export_complete": "导出完成",

        # ==================== Feedback & Material Messages ====================
        "feedback_submitted_success": "反馈已提交，感谢你的反馈",
        "material_upload_started": "素材上传成功，已开始拆解",
        "material_retry_started": "已重新开始拆解",
    },
    "en": {
        # ==================== Authentication Messages ====================
        "auth_register_success": "Registration successful. Check your email for the verification code.",
        "auth_register_delivery_pending": "Your account was created, but the code could not be sent. Resend it or correct your email.",
        "auth_login_success": "Login successful",
        "auth_logout_success": "Logout successful",
        "auth_token_refresh_success": "Token refresh successful",
        "auth_email_verified": "Email verified successfully",
        "auth_verification_resent": "Verification code resent. Check your email.",
        "auth_password_reset_requested": "If this email is registered with ZenStory, we've sent a code. It's valid for {minutes} minutes.",
        "auth_password_reset_success": "Your password has been reset. Log in with your new password.",

        # ==================== Verification Messages ====================
        "verification_resend_cooldown": "Too many verification code requests. Please try again in {cooldown_seconds} seconds.",
        "verification_send_failed": "Failed to send verification code. Please try again later.",
        "verification_email_failed": "Failed to send email. Please check your email address or try again later.",
        "verification_error": "An error occurred. Please try again later",
        "verification_too_many_attempts": "Too many incorrect attempts. Please request a new code.",
        "verification_expired": "Verification code has expired",
        "verification_not_exist": "Verification code has expired or does not exist",
        "verification_incorrect": "Incorrect verification code (attempts remaining: {count}).",
        "verification_verify_error": "An error occurred during verification",
        "verification_send_success": "Verification code has been sent to your email",

        # ==================== Project Messages ====================
        "project_create_success": "Project created successfully",
        "project_update_success": "Project updated successfully",
        "project_delete_success": "Project deleted successfully",

        # ==================== File Messages ====================
        "file_create_success": "File created successfully",
        "file_update_success": "File updated successfully",
        "file_delete_success": "File deleted successfully",
        "file_move_success": "File moved successfully",
        "file_title_too_long": "File title cannot exceed {max_length} characters",
        "unknown_file": "Unknown file",

        # ==================== Version Messages ====================
        "version_create_success": "Version created successfully",
        "version_delete_success": "Version deleted successfully",
        "version_rollback_success": "Version rollback successful",

        # ==================== Chat Messages ====================
        "chat_create_success": "Chat session created successfully",
        "chat_delete_success": "Chat session deleted successfully",

        # ==================== Export Messages ====================
        "export_start_success": "Export started",
        "export_complete": "Export completed",

        # ==================== Feedback & Material Messages ====================
        "feedback_submitted_success": "Feedback submitted successfully.",
        "material_upload_started": "Upload succeeded. Breakdown started.",
        "material_retry_started": "Retry started.",
    },
    "zh-TW": {
        # ==================== Authentication Messages ====================
        "auth_register_success": "註冊成功，請查看信箱中的驗證碼以完成帳號啟用",
        "auth_register_delivery_pending": "帳號已建立，驗證碼暫時無法寄出，請重新發送或修改信箱",
        "auth_login_success": "登入成功",
        "auth_logout_success": "登出成功",
        "auth_token_refresh_success": "憑證更新成功",
        "auth_email_verified": "信箱驗證成功",
        "auth_verification_resent": "驗證碼已重新寄出，請查看信箱",
        "auth_password_reset_requested": "如果這個信箱已註冊 ZenStory，驗證碼已寄出，{minutes} 分鐘內有效。",
        "auth_password_reset_success": "密碼已重新設定，請使用新密碼登入",

        # ==================== Verification Messages ====================
        "verification_resend_cooldown": "驗證碼發送過於頻繁，請在 {cooldown_seconds} 秒後再試",
        "verification_send_failed": "驗證碼寄送失敗，請稍後再試",
        "verification_email_failed": "信件寄送失敗，請檢查信箱地址或稍後再試",
        "verification_error": "寄送驗證碼時發生錯誤，請稍後再試",
        "verification_too_many_attempts": "驗證碼錯誤次數過多，請重新發送驗證碼",
        "verification_expired": "驗證碼已過期",
        "verification_not_exist": "驗證碼已過期或不存在",
        "verification_incorrect": "驗證碼錯誤，還剩 {count} 次嘗試機會",
        "verification_verify_error": "驗證時發生錯誤",
        "verification_send_success": "驗證碼已寄到你的信箱",

        # ==================== Project Messages ====================
        "project_create_success": "專案建立成功",
        "project_update_success": "專案更新成功",
        "project_delete_success": "專案刪除成功",

        # ==================== File Messages ====================
        "file_create_success": "檔案建立成功",
        "file_update_success": "檔案更新成功",
        "file_delete_success": "檔案刪除成功",
        "file_move_success": "檔案移動成功",
        "file_title_too_long": "檔案標題最多 {max_length} 個字元",
        "unknown_file": "未知檔案",

        # ==================== Version Messages ====================
        "version_create_success": "版本建立成功",
        "version_delete_success": "版本刪除成功",
        "version_rollback_success": "版本還原成功",

        # ==================== Chat Messages ====================
        "chat_create_success": "對話建立成功",
        "chat_delete_success": "對話刪除成功",

        # ==================== Export Messages ====================
        "export_start_success": "匯出任務已開始",
        "export_complete": "匯出完成",

        # ==================== Feedback & Material Messages ====================
        "feedback_submitted_success": "已送出意見回饋，感謝你的回報",
        "material_upload_started": "素材上傳成功，已開始拆解",
        "material_retry_started": "已重新開始拆解",
    },
    "id": {
        # ==================== Authentication Messages ====================
        "auth_register_success": "Pendaftaran berhasil, silakan periksa kode verifikasi di email Anda untuk mengaktifkan akun",
        "auth_register_delivery_pending": "Akun Anda sudah dibuat, tetapi kode belum terkirim. Kirim ulang atau perbaiki alamat email Anda.",
        "auth_login_success": "Berhasil masuk",
        "auth_logout_success": "Berhasil keluar",
        "auth_token_refresh_success": "Token berhasil diperbarui",
        "auth_email_verified": "Email berhasil diverifikasi",
        "auth_verification_resent": "Kode verifikasi telah dikirim ulang, silakan periksa email Anda",
        "auth_password_reset_requested": "Jika email ini terdaftar di ZenStory, kami telah mengirim kode verifikasi yang berlaku selama {minutes} menit.",
        "auth_password_reset_success": "Kata sandi Anda telah diatur ulang. Silakan masuk dengan kata sandi baru.",

        # ==================== Verification Messages ====================
        "verification_resend_cooldown": "Permintaan kode verifikasi terlalu sering, silakan coba lagi setelah {cooldown_seconds} detik",
        "verification_send_failed": "Gagal mengirim kode verifikasi, silakan coba lagi nanti",
        "verification_email_failed": "Gagal mengirim email, silakan periksa alamat email Anda atau coba lagi nanti",
        "verification_error": "Terjadi kesalahan. Silakan coba lagi nanti",
        "verification_too_many_attempts": "Terlalu banyak percobaan yang salah, silakan minta kode baru",
        "verification_expired": "Kode verifikasi telah kedaluwarsa",
        "verification_not_exist": "Kode verifikasi telah kedaluwarsa atau tidak ditemukan",
        "verification_incorrect": "Kode verifikasi salah, tersisa {count} kali percobaan",
        "verification_verify_error": "Terjadi kesalahan saat memverifikasi",
        "verification_send_success": "Kode verifikasi telah dikirim ke email Anda",

        # ==================== Project Messages ====================
        "project_create_success": "Proyek berhasil dibuat",
        "project_update_success": "Proyek berhasil diperbarui",
        "project_delete_success": "Proyek berhasil dihapus",

        # ==================== File Messages ====================
        "file_create_success": "File berhasil dibuat",
        "file_update_success": "File berhasil diperbarui",
        "file_delete_success": "File berhasil dihapus",
        "file_move_success": "File berhasil dipindahkan",
        "file_title_too_long": "Judul file maksimal {max_length} karakter",
        "unknown_file": "File tidak dikenal",

        # ==================== Version Messages ====================
        "version_create_success": "Versi berhasil dibuat",
        "version_delete_success": "Versi berhasil dihapus",
        "version_rollback_success": "Versi berhasil dipulihkan",

        # ==================== Chat Messages ====================
        "chat_create_success": "Sesi obrolan berhasil dibuat",
        "chat_delete_success": "Sesi obrolan berhasil dihapus",

        # ==================== Export Messages ====================
        "export_start_success": "Proses ekspor telah dimulai",
        "export_complete": "Ekspor selesai",

        # ==================== Feedback & Material Messages ====================
        "feedback_submitted_success": "Masukan berhasil dikirim.",
        "material_upload_started": "Referensi berhasil diunggah. Pembedahan dimulai.",
        "material_retry_started": "Pembedahan dimulai ulang.",
    },
    "pt": {
        # ==================== Authentication Messages ====================
        "auth_register_success": "Cadastro concluído! Confira o código de verificação no seu e-mail para ativar sua conta",
        "auth_register_delivery_pending": "Sua conta foi criada, mas não foi possível enviar o código. Reenvie ou corrija seu e-mail.",
        "auth_login_success": "Login realizado com sucesso",
        "auth_logout_success": "Você saiu da conta",
        "auth_token_refresh_success": "Token atualizado com sucesso",
        "auth_email_verified": "E-mail verificado com sucesso",
        "auth_verification_resent": "O código de verificação foi reenviado. Confira seu e-mail.",
        "auth_password_reset_requested": "Se este e-mail estiver cadastrado no ZenStory, enviamos um código válido por {minutes} minutos.",
        "auth_password_reset_success": "Sua senha foi redefinida. Faça login com a nova senha.",

        # ==================== Verification Messages ====================
        "verification_resend_cooldown": "Muitas tentativas de envio; tente novamente em {cooldown_seconds} segundos",
        "verification_send_failed": "Não foi possível enviar o código de verificação. Tente novamente mais tarde.",
        "verification_email_failed": "Falha ao enviar o e-mail. Verifique o endereço ou tente novamente mais tarde.",
        "verification_error": "Ocorreu um erro. Tente novamente mais tarde",
        "verification_too_many_attempts": "Muitas tentativas incorretas. Solicite um novo código.",
        "verification_expired": "O código de verificação expirou",
        "verification_not_exist": "O código de verificação expirou ou não existe",
        "verification_incorrect": "Código de verificação incorreto (tentativas restantes: {count})",
        "verification_verify_error": "Ocorreu um erro durante a verificação",
        "verification_send_success": "O código de verificação foi enviado para seu e-mail",

        # ==================== Project Messages ====================
        "project_create_success": "Projeto criado com sucesso",
        "project_update_success": "Projeto atualizado com sucesso",
        "project_delete_success": "Projeto excluído com sucesso",

        # ==================== File Messages ====================
        "file_create_success": "Arquivo criado com sucesso",
        "file_update_success": "Arquivo atualizado com sucesso",
        "file_delete_success": "Arquivo excluído com sucesso",
        "file_move_success": "Arquivo movido com sucesso",
        "file_title_too_long": "O título do arquivo pode ter no máximo {max_length} caracteres",
        "unknown_file": "Arquivo desconhecido",

        # ==================== Version Messages ====================
        "version_create_success": "Versão criada com sucesso",
        "version_delete_success": "Versão excluída com sucesso",
        "version_rollback_success": "Versão restaurada com sucesso",

        # ==================== Chat Messages ====================
        "chat_create_success": "Conversa criada com sucesso",
        "chat_delete_success": "Conversa excluída com sucesso",

        # ==================== Export Messages ====================
        "export_start_success": "A exportação foi iniciada",
        "export_complete": "Exportação concluída",

        # ==================== Feedback & Material Messages ====================
        "feedback_submitted_success": "Feedback enviado com sucesso.",
        "material_upload_started": "Upload concluído. A análise foi iniciada.",
        "material_retry_started": "Nova tentativa iniciada.",
    },
    "es": {
        # ==================== Authentication Messages ====================
        "auth_register_success": "Registro exitoso. Revisa el código de verificación en tu correo para activar tu cuenta.",
        "auth_register_delivery_pending": "Tu cuenta fue creada, pero no pudimos enviar el código. Reenvíalo o corrige tu correo.",
        "auth_login_success": "Inicio de sesión exitoso",
        "auth_logout_success": "Sesión cerrada correctamente",
        "auth_token_refresh_success": "Token actualizado correctamente",
        "auth_email_verified": "Correo verificado correctamente",
        "auth_verification_resent": "El código de verificación se reenvió. Revisa tu correo.",
        "auth_password_reset_requested": "Si este correo está registrado en ZenStory, enviamos un código válido por {minutes} minutos.",
        "auth_password_reset_success": "Tu contraseña se restableció.",

        # ==================== Verification Messages ====================
        "verification_resend_cooldown": "Solicitaste el código demasiadas veces. Intenta de nuevo en {cooldown_seconds} segundos.",
        "verification_send_failed": "No se pudo enviar el código de verificación. Intenta de nuevo más tarde.",
        "verification_email_failed": "No se pudo enviar el correo. Revisa la dirección o intenta más tarde.",
        "verification_error": "Ocurrió un error. Intenta de nuevo más tarde",
        "verification_too_many_attempts": "Demasiados intentos incorrectos. Solicita un nuevo código.",
        "verification_expired": "El código de verificación venció",
        "verification_not_exist": "El código de verificación venció o no existe",
        "verification_incorrect": "Código de verificación incorrecto (intentos restantes: {count})",
        "verification_verify_error": "Ocurrió un error durante la verificación",
        "verification_send_success": "El código de verificación fue enviado a tu correo",

        # ==================== Project Messages ====================
        "project_create_success": "Proyecto creado correctamente",
        "project_update_success": "Proyecto actualizado correctamente",
        "project_delete_success": "Proyecto eliminado correctamente",

        # ==================== File Messages ====================
        "file_create_success": "Archivo creado correctamente",
        "file_update_success": "Archivo actualizado correctamente",
        "file_delete_success": "Archivo eliminado correctamente",
        "file_move_success": "Archivo movido correctamente",
        "file_title_too_long": "El título del archivo puede tener como máximo {max_length} caracteres",
        "unknown_file": "Archivo desconocido",

        # ==================== Version Messages ====================
        "version_create_success": "Versión creada correctamente",
        "version_delete_success": "Versión eliminada correctamente",
        "version_rollback_success": "Versión restaurada correctamente",

        # ==================== Chat Messages ====================
        "chat_create_success": "Chat creado correctamente",
        "chat_delete_success": "Chat eliminado correctamente",

        # ==================== Export Messages ====================
        "export_start_success": "La exportación ha comenzado",
        "export_complete": "Exportación completada",

        # ==================== Feedback & Material Messages ====================
        "feedback_submitted_success": "Comentarios enviados correctamente.",
        "material_upload_started": "Carga completada. Se inició el análisis.",
        "material_retry_started": "Se inició un nuevo intento.",
    },
    "ja": {
        # ==================== Authentication Messages ====================
        "auth_register_success": "登録が完了しました。メールに届いた認証コードを確認してアカウントを有効化してください",
        "auth_register_delivery_pending": "アカウントは作成されましたが、認証コードを送信できませんでした。再送信するかメールアドレスを修正してください。",
        "auth_login_success": "ログインしました",
        "auth_logout_success": "ログアウトしました",
        "auth_token_refresh_success": "トークンを更新しました",
        "auth_email_verified": "メールアドレスの確認が完了しました",
        "auth_verification_resent": "認証コードを再送信しました。メールをご確認ください",
        "auth_password_reset_requested": "このメールアドレスがZenStoryに登録されている場合、{minutes}分間有効な認証コードを送信しました。",
        "auth_password_reset_success": "パスワードを再設定しました。新しいパスワードでログインしてください。",

        # ==================== Verification Messages ====================
        "verification_resend_cooldown": "認証コードの送信回数が多すぎます。{cooldown_seconds}秒後にもう一度お試しください",
        "verification_send_failed": "認証コードの送信に失敗しました。しばらくしてからもう一度お試しください",
        "verification_email_failed": "メールの送信に失敗しました。メールアドレスをご確認のうえ再度お試しください",
        "verification_error": "エラーが発生しました。しばらくしてからもう一度お試しください",
        "verification_too_many_attempts": "認証コードの誤入力回数が上限に達しました。新しいコードを送信してください",
        "verification_expired": "認証コードの有効期限が切れています",
        "verification_not_exist": "認証コードが存在しないか、有効期限が切れています",
        "verification_incorrect": "認証コードが正しくありません（残り{count}回）",
        "verification_verify_error": "認証処理中にエラーが発生しました",
        "verification_send_success": "認証コードをメールに送信しました",

        # ==================== Project Messages ====================
        "project_create_success": "プロジェクトを作成しました",
        "project_update_success": "プロジェクトを更新しました",
        "project_delete_success": "プロジェクトを削除しました",

        # ==================== File Messages ====================
        "file_create_success": "ファイルを作成しました",
        "file_update_success": "ファイルを更新しました",
        "file_delete_success": "ファイルを削除しました",
        "file_move_success": "ファイルを移動しました",
        "file_title_too_long": "ファイル名は最大{max_length}文字までです",
        "unknown_file": "不明なファイル",

        # ==================== Version Messages ====================
        "version_create_success": "バージョンを作成しました",
        "version_delete_success": "バージョンを削除しました",
        "version_rollback_success": "バージョンを復元しました",

        # ==================== Chat Messages ====================
        "chat_create_success": "チャットを作成しました",
        "chat_delete_success": "チャットを削除しました",

        # ==================== Export Messages ====================
        "export_start_success": "エクスポートを開始しました",
        "export_complete": "エクスポートが完了しました",

        # ==================== Feedback & Material Messages ====================
        "feedback_submitted_success": "フィードバックを送信しました。ありがとうございます。",
        "material_upload_started": "資料のアップロードが完了しました。分析を開始します。",
        "material_retry_started": "再分析を開始しました。",
    },
    "ko": {
        # ==================== Authentication Messages ====================
        "auth_register_success": "가입이 완료되었어요. 이메일로 보낸 인증 코드를 확인해 계정을 활성화해 주세요",
        "auth_register_delivery_pending": "계정은 생성되었지만 인증 코드를 보내지 못했어요. 다시 보내거나 이메일 주소를 수정해 주세요.",
        "auth_login_success": "로그인했어요",
        "auth_logout_success": "로그아웃했어요",
        "auth_token_refresh_success": "토큰을 갱신했어요",
        "auth_email_verified": "이메일 인증을 완료했어요",
        "auth_verification_resent": "인증 코드를 다시 보냈어요. 이메일을 확인해 주세요",
        "auth_password_reset_requested": "이 이메일이 ZenStory에 등록되어 있다면 {minutes}분 동안 유효한 인증 코드를 보냈어요.",
        "auth_password_reset_success": "비밀번호를 재설정했어요. 새 비밀번호로 로그인해 주세요.",

        # ==================== Verification Messages ====================
        "verification_resend_cooldown": "인증 코드를 너무 자주 요청했어요. {cooldown_seconds}초 후에 다시 시도해 주세요",
        "verification_send_failed": "인증 코드를 보내지 못했어요. 잠시 후 다시 시도해 주세요",
        "verification_email_failed": "이메일을 보내지 못했어요. 이메일 주소를 확인하거나 잠시 후 다시 시도해 주세요",
        "verification_error": "오류가 발생했어요. 잠시 후 다시 시도해 주세요",
        "verification_too_many_attempts": "인증 코드를 너무 많이 틀렸어요. 새 코드를 요청해 주세요",
        "verification_expired": "인증 코드가 만료되었어요",
        "verification_not_exist": "인증 코드가 만료되었거나 존재하지 않아요",
        "verification_incorrect": "인증 코드가 올바르지 않아요. 남은 시도 횟수는 {count}회예요",
        "verification_verify_error": "인증하는 중 오류가 발생했어요",
        "verification_send_success": "인증 코드를 이메일로 보냈어요",

        # ==================== Project Messages ====================
        "project_create_success": "프로젝트를 만들었어요",
        "project_update_success": "프로젝트를 수정했어요",
        "project_delete_success": "프로젝트를 삭제했어요",

        # ==================== File Messages ====================
        "file_create_success": "파일을 만들었어요",
        "file_update_success": "파일을 수정했어요",
        "file_delete_success": "파일을 삭제했어요",
        "file_move_success": "파일을 이동했어요",
        "file_title_too_long": "파일 제목은 최대 {max_length}자까지 입력할 수 있어요",
        "unknown_file": "알 수 없는 파일",

        # ==================== Version Messages ====================
        "version_create_success": "버전을 저장했어요",
        "version_delete_success": "버전을 삭제했어요",
        "version_rollback_success": "버전을 복원했어요",

        # ==================== Chat Messages ====================
        "chat_create_success": "새 대화를 시작했어요",
        "chat_delete_success": "대화를 삭제했어요",

        # ==================== Export Messages ====================
        "export_start_success": "내보내기를 시작했어요",
        "export_complete": "내보내기가 완료되었어요",

        # ==================== Feedback & Material Messages ====================
        "feedback_submitted_success": "피드백을 보냈어요. 소중한 의견 감사해요.",
        "material_upload_started": "자료를 업로드했어요. 분석을 시작할게요.",
        "material_retry_started": "다시 분석을 시작했어요.",
    },
    "vi": {
        # ==================== Authentication Messages ====================
        "auth_register_success": "Đăng ký thành công. Vui lòng kiểm tra mã xác minh trong email để kích hoạt tài khoản",
        "auth_register_delivery_pending": "Tài khoản đã được tạo nhưng chưa gửi được mã xác minh. Hãy gửi lại hoặc sửa địa chỉ email.",
        "auth_login_success": "Đăng nhập thành công",
        "auth_logout_success": "Đã đăng xuất",
        "auth_token_refresh_success": "Làm mới mã truy cập thành công",
        "auth_email_verified": "Xác minh email thành công",
        "auth_verification_resent": "Mã xác minh đã được gửi lại. Vui lòng kiểm tra email",
        "auth_password_reset_requested": "Nếu email này đã đăng ký ZenStory, chúng tôi đã gửi mã xác minh có hiệu lực trong {minutes} phút.",
        "auth_password_reset_success": "Mật khẩu của bạn đã được đặt lại. Hãy đăng nhập bằng mật khẩu mới.",

        # ==================== Verification Messages ====================
        "verification_resend_cooldown": "Yêu cầu gửi mã quá thường xuyên. Vui lòng thử lại sau {cooldown_seconds} giây",
        "verification_send_failed": "Gửi mã xác minh thất bại. Vui lòng thử lại sau",
        "verification_email_failed": "Gửi email thất bại. Vui lòng kiểm tra địa chỉ email hoặc thử lại sau",
        "verification_error": "Đã xảy ra lỗi. Vui lòng thử lại sau",
        "verification_too_many_attempts": "Bạn đã nhập sai quá nhiều lần. Vui lòng yêu cầu mã mới",
        "verification_expired": "Mã xác minh đã hết hạn",
        "verification_not_exist": "Mã xác minh đã hết hạn hoặc không tồn tại",
        "verification_incorrect": "Mã xác minh không đúng, còn {count} lần thử",
        "verification_verify_error": "Đã xảy ra lỗi trong quá trình xác minh",
        "verification_send_success": "Mã xác minh đã được gửi tới email của bạn",

        # ==================== Project Messages ====================
        "project_create_success": "Tạo dự án thành công",
        "project_update_success": "Cập nhật dự án thành công",
        "project_delete_success": "Xóa dự án thành công",

        # ==================== File Messages ====================
        "file_create_success": "Tạo tệp thành công",
        "file_update_success": "Cập nhật tệp thành công",
        "file_delete_success": "Xóa tệp thành công",
        "file_move_success": "Di chuyển tệp thành công",
        "file_title_too_long": "Tiêu đề tệp tối đa {max_length} ký tự",
        "unknown_file": "Tệp không xác định",

        # ==================== Version Messages ====================
        "version_create_success": "Tạo phiên bản thành công",
        "version_delete_success": "Xóa phiên bản thành công",
        "version_rollback_success": "Khôi phục phiên bản thành công",

        # ==================== Chat Messages ====================
        "chat_create_success": "Tạo cuộc trò chuyện thành công",
        "chat_delete_success": "Xóa cuộc trò chuyện thành công",

        # ==================== Export Messages ====================
        "export_start_success": "Đã bắt đầu xuất tệp",
        "export_complete": "Xuất tệp hoàn tất",

        # ==================== Feedback & Material Messages ====================
        "feedback_submitted_success": "Đã gửi phản hồi thành công.",
        "material_upload_started": "Tải lên thành công. Đã bắt đầu phân tích.",
        "material_retry_started": "Đã bắt đầu thử lại.",
    },
}


def get_message(key: str, lang: str = "zh") -> str:
    """
    根据键和语言获取国际化消息

    Args:
        key: 消息键,如 'auth_login_success'
        lang: 语言代码,默认 'zh',支持全部 9 个官方语言

    Returns:
        对应的消息文本。如果键或语言不存在,返回键本身

    Examples:
        >>> get_message('auth_login_success', 'zh')
        '登录成功'
        >>> get_message('auth_login_success', 'en')
        'Login successful'
        >>> get_message('verification_resend_cooldown', 'zh').format(cooldown_seconds=60)
        '验证码发送过于频繁,请在 60 秒后重试'
    """
    from core.i18n import canonical_language

    resolved = "zh" if (not isinstance(lang, str) or not lang.strip()) else (canonical_language(lang) or "en")

    return MESSAGES.get(resolved, MESSAGES["en"]).get(key, key)
