"""The safety gate's data: every keyword list and pattern in one place.

To extend: add words to a `ControlRule` (any language; matching is case- and
width-insensitive, whole-word for scripts with spaces and substring for CJK), add a
`ShellPattern`/`SecretPattern`, or build your own table with `dataclasses.replace`:

    table = replace(DEFAULT_TABLE, control_rules=DEFAULT_TABLE.control_rules + (
        ControlRule("archive", Risk.CONFIRM, ("archive", "archivieren")),))
    gate = RuleSafetyGate(bus, table=table)

Only the *labels of controls* (buttons, menu items, links, tabs, checkboxes, ...) and
pointer-target descriptions are matched against control rules, never the text inside a
document or text field, so "Delete" typed in a word processor is not a risk.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from ..core.types import Risk

# ---------------------------------------------------------------- text matching


def normalize(text: str) -> str:
    """NFKC + casefold + straight apostrophes + collapsed whitespace."""
    t = unicodedata.normalize("NFKC", text or "").casefold()
    t = t.replace("’", "'").replace("‘", "'").replace(" ", " ")
    return " ".join(t.split())


_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯豈-﫿]")


def _phrase_regex(phrase: str) -> re.Pattern[str]:
    p = normalize(phrase)
    if _CJK.search(p):  # no word boundaries in CJK scripts: substring match
        return re.compile(re.escape(p))
    body = r"\s+".join(re.escape(w) for w in p.split(" "))
    return re.compile(rf"(?<![\w]){body}(?![\w])")


class PhraseSet:
    """Compiled whole-word phrase matcher. `find(text)` returns the first phrase found."""

    def __init__(self, phrases: tuple[str, ...]) -> None:
        self.phrases = phrases
        self._compiled = [(p, _phrase_regex(p)) for p in phrases if p.strip()]

    def find(self, text: str) -> str | None:
        t = normalize(text)
        if not t:
            return None
        for p, rx in self._compiled:
            if rx.search(t):
                return p
        return None

    def __bool__(self) -> bool:
        return bool(self._compiled)


# ---------------------------------------------------------------- rule types


@dataclass(frozen=True)
class ControlRule:
    """Clicking (or pressing Enter/Space on) a control whose label matches -> `risk`."""

    category: str  # send, delete, purchase, ...
    risk: Risk
    words: tuple[str, ...]
    roles: tuple[str, ...] = ()  # restrict to these roles (empty = any control role)
    exact: tuple[str, ...] = ()  # words that only count when they are the whole label


@dataclass(frozen=True)
class KeyRule:
    """A key combo (as normalised by core.keys.parse_combo, written "cmd+shift+backspace").

    when: "always"         - always this risk
          "no_text_focus"  - only if the focused element is known and is not editable text
                             (Delete in a Finder list trashes files; in a text field it edits)
          "message_focus"  - only if a message/compose field is focused (Enter sends)
          "control_focus"  - apply the control rules to the focused control (Enter/Space
                             activates a focused "Delete" button)
    """

    combo: str
    risk: Risk
    category: str
    when: str = "always"


@dataclass(frozen=True)
class ShellPattern:
    risk: Risk
    pattern: str
    reason: str


@dataclass(frozen=True)
class SecretPattern:
    risk: Risk
    pattern: str
    reason: str


@dataclass(frozen=True)
class SafetyTable:
    control_rules: tuple[ControlRule, ...]
    # labels containing these never match a control rule ("Undo Send", "Restore deleted")
    neutral_words: tuple[str, ...]
    key_rules: tuple[KeyRule, ...]
    # OPEN of these apps / URLs -> CONFIRM
    sensitive_apps: tuple[str, ...]
    sensitive_url_prefixes: tuple[str, ...]
    # apps where typed text is run as a shell command
    terminal_apps: tuple[str, ...]
    # element names that mean "this is a terminal" inside another app (VS Code, JetBrains)
    terminal_field_words: tuple[str, ...]
    # chat apps: Enter in any text field sends
    chat_apps: tuple[str, ...]
    # text-field names/placeholders where Enter sends
    message_field_words: tuple[str, ...]
    # text-field names that mean secure input (plus AX subrole / extra["secure"])
    secure_field_words: tuple[str, ...]
    shell_patterns: tuple[ShellPattern, ...]
    secret_patterns: tuple[SecretPattern, ...]
    # roles whose labels count as controls
    control_roles: tuple[str, ...]
    # roles that hold editable text
    editable_roles: tuple[str, ...]
    # generic high-entropy token check (risk if a token looks random enough)
    entropy_min_len: int = 32
    entropy_bits_per_char: float = 4.2
    entropy_risk: Risk = Risk.CONFIRM
    # words that mark a field as search (Enter there never sends)
    search_field_words: tuple[str, ...] = ()
    # names of fields where Enter goes to an address, or stays in the document
    address_field_words: tuple[str, ...] = ()
    document_field_words: tuple[str, ...] = ()
    # names of an email's body: Enter there starts a new line, it does not send
    mail_body_words: tuple[str, ...] = ()
    # names of an email's subject line (a multi-line field below one is the email's body)
    subject_field_words: tuple[str, ...] = ()
    _cache: dict[str, object] = field(default_factory=dict, init=False, compare=False, repr=False)

    def phrases(self, name: str) -> PhraseSet:
        """Compiled PhraseSet for one of the tuple-of-words fields (cached)."""
        key = f"ps:{name}"
        if key not in self._cache:
            self._cache[key] = PhraseSet(getattr(self, name))
        return self._cache[key]  # type: ignore[return-value]

    def compiled_rules(self) -> list[tuple[ControlRule, PhraseSet, frozenset[str]]]:
        key = "rules"
        if key not in self._cache:
            self._cache[key] = [
                (r, PhraseSet(r.words), frozenset(normalize(w) for w in r.exact))
                for r in self.control_rules
            ]
        return self._cache[key]  # type: ignore[return-value]

    def compiled_patterns(
        self, which: str
    ) -> list[tuple[ShellPattern | SecretPattern, re.Pattern[str]]]:
        key = f"re:{which}"
        if key not in self._cache:
            flags = re.IGNORECASE if which == "shell_patterns" else 0
            self._cache[key] = [(p, re.compile(p.pattern, flags)) for p in getattr(self, which)]
        return self._cache[key]  # type: ignore[return-value]


C = Risk.CONFIRM
B = Risk.BLOCKED

# ---------------------------------------------------------------- the default table
# Languages: en, de, fr, es, pt, it, nl, ru, ja, zh, ko, hi. Add freely.

CONTROL_RULES: tuple[ControlRule, ...] = (
    ControlRule("send", C, (
        "send", "send now", "send message", "send email", "senden", "absenden", "envoyer",
        "enviar", "invia", "inviare", "verzenden", "versturen", "отправить", "送信", "发送",
        "傳送", "보내기", "전송", "भेजें", "भेजना",
    )),
    ControlRule("submit", C, (
        "submit", "einreichen", "übermitteln", "soumettre", "valider", "invia modulo",
        "indienen", "enviar formulario", "提交", "提出", "제출", "जमा करें",
    )),
    ControlRule("post", C, (
        "post", "publish", "tweet", "share now", "go live", "veröffentlichen", "posten",
        "publier", "publicar", "pubblica", "pubblicare", "publiceren", "plaatsen",
        "опубликовать", "投稿", "公開する", "发布", "發佈", "게시", "प्रकाशित करें",
    )),
    ControlRule("delete", C, (
        "delete", "remove", "delete permanently", "löschen", "entfernen", "supprimer",
        "eliminar", "borrar", "excluir", "remover", "elimina", "cancella", "verwijderen",
        "удалить", "削除", "删除", "刪除", "삭제", "हटाएं", "हटाएँ", "मिटाएं",
    )),
    ControlRule("trash", C, (
        "trash", "move to trash", "move to bin", "in den papierkorb", "mettre à la corbeille",
        "mover a la papelera", "mover para a lixeira", "sposta nel cestino",
        "verplaats naar prullenbak", "ゴミ箱に入れる", "移到废纸篓",
    ), roles=("button", "menuitem", "toolbarbutton")),
    ControlRule("erase", C, (
        "erase", "wipe", "empty trash", "empty bin", "empty recycle bin", "factory reset",
        "erase all content and settings", "reset all settings", "format disk", "format drive",
        "format volume", "papierkorb entleeren", "löschen und zurücksetzen", "vider la corbeille",
        "effacer", "vaciar papelera", "vaciar la papelera", "esvaziar lixeira",
        "svuota cestino", "prullenbak legen", "очистить корзину", "ゴミ箱を空にする",
        "清倒废纸篓", "휴지통 비우기",
    )),
    ControlRule("discard", C, (
        "discard", "discard changes", "don't save", "do not save", "verwerfen", "nicht sichern",
        "nicht speichern", "ne pas enregistrer", "no guardar", "não salvar", "non salvare",
        "niet bewaren", "не сохранять", "保存しない", "不存储", "不保存",
    )),
    ControlRule("purchase", C, (
        "buy", "buy now", "pay", "pay now", "purchase", "checkout", "check out",
        "proceed to checkout", "place order", "place your order", "order now", "complete order",
        "complete purchase", "subscribe and pay", "kaufen", "jetzt kaufen", "bezahlen",
        "jetzt bezahlen", "zahlungspflichtig bestellen", "kasse", "zur kasse", "acheter",
        "payer", "commander", "passer la commande", "comprar", "pagar", "realizar pedido",
        "finalizar compra", "acquista", "paga", "kopen", "betalen", "afrekenen", "купить",
        "оплатить", "оформить заказ", "購入", "購入する", "支払う", "注文を確定", "购买",
        "支付", "立即购买", "提交订单", "구매", "결제", "주문하기", "खरीदें", "भुगतान करें",
    )),
    ControlRule("transfer", C, (
        "transfer", "send money", "wire transfer", "wire money", "transfer funds", "überweisen",
        "überweisung", "jetzt überweisen", "virement", "effectuer le virement", "transferir",
        "transferencia", "bonifico", "overmaken", "перевести", "振込", "送金", "转账", "이체",
        "송금",
    )),
    ControlRule("confirm_payment", C, (
        "confirm payment", "confirm purchase", "confirm order", "confirm transfer",
        "authorize payment", "zahlung bestätigen", "kauf bestätigen", "confirmer le paiement",
        "confirmar pago", "confirmar pagamento", "conferma pagamento", "betaling bevestigen",
        "подтвердить оплату", "支払いを確定", "确认支付", "결제 확인",
    )),
    ControlRule("sign_approve", C, (
        "approve", "authorize", "authorise", "sign document", "sign and send", "sign contract",
        "e-sign", "adopt and sign", "genehmigen", "freigeben", "autorisieren", "unterschreiben",
        "approuver", "autoriser", "signer", "aprobar", "autorizar", "firmar", "aprovar",
        "assinar", "approva", "autorizza", "firma", "goedkeuren", "ondertekenen",
        "одобрить", "подписать", "承認", "署名", "批准", "签署", "승인", "서명",
    ), exact=("sign",)),
    ControlRule("uninstall", C, (
        "uninstall", "remove app", "delete app", "deinstallieren", "désinstaller",
        "desinstalar", "disinstalla", "verwijder app", "удалить приложение",
        "アンインストール", "卸载", "제거",
    )),
    ControlRule("sign_out_everywhere", C, (
        "sign out of all", "sign out everywhere", "sign out of all devices",
        "sign out of all sessions", "log out of all", "log out everywhere",
        "log out of all devices", "log out of all sessions", "revoke all sessions",
        "end all sessions", "überall abmelden", "von allen geräten abmelden",
        "se déconnecter de tous les appareils", "cerrar sesión en todos los dispositivos",
        "すべてのデバイスからログアウト", "退出所有设备",
    )),
)

NEUTRAL_WORDS = (
    "undo", "restore", "recover", "put back", "rückgängig", "wiederherstellen",
    "zurücklegen", "annuler l'envoi", "restaurer", "deshacer", "restaurar", "ripristina",
    "herstellen", "ongedaan maken", "восстановить", "元に戻す", "撤销", "還原", "실행 취소",
)

KEY_RULES: tuple[KeyRule, ...] = (
    KeyRule("cmd+shift+backspace", C, "erase"),  # Finder: Empty Trash
    KeyRule("cmd+alt+shift+backspace", C, "erase"),  # Finder: Empty Trash, no dialog
    KeyRule("cmd+backspace", C, "trash", "no_text_focus"),  # Finder: Move to Trash
    KeyRule("cmd+delete", C, "trash", "no_text_focus"),
    KeyRule("shift+delete", C, "delete", "no_text_focus"),  # Windows/Linux: delete permanently
    KeyRule("delete", C, "delete", "no_text_focus"),  # Mail/Photos list: delete selection
    KeyRule("backspace", C, "delete", "no_text_focus"),
    KeyRule("cmd+enter", C, "send"),  # Mail, Gmail, Outlook, Slack, Teams: send
    KeyRule("ctrl+enter", C, "send"),
    KeyRule("cmd+shift+d", C, "send"),  # Apple Mail: Send
    KeyRule("alt+s", C, "send", "message_focus"),  # Outlook (Windows): Send
    KeyRule("enter", C, "send", "message_focus"),
    KeyRule("enter", C, "control", "control_focus"),
    KeyRule("space", C, "control", "control_focus"),
    KeyRule("cmd+shift+q", C, "sign_out"),  # macOS: Log Out
    KeyRule("cmd+alt+shift+q", C, "sign_out"),  # macOS: Log Out immediately
    KeyRule("ctrl+alt+delete", C, "system"),
    KeyRule("cmd+alt+escape", C, "system"),  # Force Quit
    KeyRule("ctrl+cmd+power", C, "system"),
)

SENSITIVE_APPS = (
    "system settings", "system preferences", "systemeinstellungen", "réglages système",
    "ajustes del sistema", "keychain access", "schlüsselbundverwaltung", "trousseaux d'accès",
    "passwords", "passwörter", "terminal", "iterm", "iterm2", "warp", "ghostty", "alacritty",
    "kitty", "wezterm", "hyper", "disk utility", "festplattendienstprogramm",
    "utilitaire de disque", "script editor", "automator", "activity monitor",
    "gnome-terminal", "gnome terminal", "konsole", "xterm", "tilix", "terminator",
    "gnome-control-center", "settings", "seahorse", "passwords and keys", "regedit",
    "registry editor", "powershell", "pwsh", "windows terminal", "wt", "cmd", "cmd.exe",
    "command prompt", "control panel", "1password", "bitwarden", "keepassxc", "lastpass",
)

SENSITIVE_URL_PREFIXES = (
    "x-apple.systempreferences:", "ms-settings:", "file:///system", "file:///etc",
    "javascript:", "chrome://settings", "about:config",
)

TERMINAL_APPS = (
    "terminal", "iterm", "iterm2", "warp", "ghostty", "alacritty", "kitty", "wezterm", "hyper",
    "tabby", "gnome-terminal", "gnome terminal", "konsole", "xterm", "urxvt", "tilix",
    "terminator", "xfce4-terminal", "windows terminal", "powershell", "pwsh", "cmd",
    "command prompt",
)

TERMINAL_FIELD_WORDS = ("terminal", "console", "shell", "bash", "zsh", "powershell")

CHAT_APPS = (
    "messages", "nachrichten", "slack", "whatsapp", "telegram", "discord", "signal",
    "microsoft teams", "teams", "messenger", "wechat", "line", "kakaotalk", "element",
    "google chat", "skype", "zoom",
)

MESSAGE_FIELD_WORDS = (
    "message", "messages", "reply", "compose", "chat", "comment", "write a message",
    "type a message", "send a message", "write a reply", "write a comment", "imessage",
    "text message", "what's happening", "nachricht", "antworten", "antwort", "kommentar",
    "répondre", "réponse", "commentaire", "mensaje", "responder", "comentario", "mensagem",
    "messaggio", "rispondi", "commento", "bericht", "beantwoorden", "reactie", "сообщение",
    "ответить", "ответ", "комментарий", "напишите", "написать", "спросите", "задайте вопрос", "ask anything",
    "ask me anything", "ask a question", "prompt", "メッセージ", "返信", "コメント", "消息", "回复", "评论",
    "메시지", "답장", "댓글", "संदेश", "जवाब",
)

MAIL_BODY_WORDS = (
    "message body", "email body", "e-mail body", "mail body", "nachrichtentext", "corps du message",
    "cuerpo del mensaje", "corpo do e-mail", "corpo da mensagem", "corpo del messaggio", "berichttekst",
    "текст письма", "本文", "正文", "본문",
)

SUBJECT_FIELD_WORDS = (
    "subject", "add a subject", "betreff", "objet", "asunto", "assunto", "oggetto", "onderwerp", "тема",
    "件名", "主题", "제목", "विषय",
)

SEARCH_FIELD_WORDS = (
    "search", "find", "filter", "jump to", "go to", "suche", "suchen", "rechercher",
    "buscar", "pesquisar", "cerca", "zoeken", "поиск", "найти", "искать", "запрос", "検索", "搜索", "검색", "खोजें",
)

ADDRESS_FIELD_WORDS = ("address", "url", "location", "адрес", "адресная строка", "url-адрес")

DOCUMENT_FIELD_WORDS = (
    "document", "document content", "editor", "cell", "formula", "formula bar", "документ",
    "содержимое документа", "редактор", "ячейка", "формула", "строка формул",
)

SECURE_FIELD_WORDS = (
    "password", "passcode", "passphrase", "pin", "pin code", "cvv", "cvc", "csc",
    "security code", "card number", "credit card", "card verification", "iban",
    "routing number", "account number", "social security", "ssn", "one-time code",
    "verification code", "2fa code", "otp", "passwort", "kennwort", "kartennummer",
    "prüfnummer", "mot de passe", "code de sécurité", "numéro de carte", "contraseña",
    "clave", "número de tarjeta", "senha", "número do cartão", "parola d'ordine",
    "numero di carta", "wachtwoord", "kaartnummer", "пароль", "номер карты", "パスワード",
    "暗証番号", "カード番号", "密码", "密碼", "卡号", "비밀번호", "카드 번호", "पासवर्ड",
)

_R = r"(?:^|[\s;&|(`$])"  # command start: line start or after a separator

SHELL_PATTERNS: tuple[ShellPattern, ...] = (
    # rm with recursive/force flags in any order or long form
    ShellPattern(B, _R + r"rm\s+(?:\S+\s+)*?(?:-[a-z]*[rf][a-z]*|--recursive|--force)\b",
                 "rm -r/-f deletes files irreversibly"),
    ShellPattern(B, _R + r"rm\s+(?:\S+\s+)*?(?:/|~|\*|\$home)(?:\s|$|/\*)",
                 "rm on / ~ or *"),
    ShellPattern(C, _R + r"(?:rm|rmdir|unlink|shred|srm)\s+\S", "deletes files"),
    ShellPattern(B, _R + r"(?:sudo|doas|pkexec)\b", "runs as root"),
    ShellPattern(B, _R + r"su(?:\s+-\S*)*(?:\s+root)?\s*$", "switches to root"),
    ShellPattern(B, _R + r"(?:mkfs(?:\.\w+)?|fdisk|sfdisk|parted|gdisk|wipefs)\b",
                 "formats or repartitions a disk"),
    ShellPattern(B, _R + r"diskutil\s+(?:erase\w*|zerodisk|secureerase|partitiondisk|reformat|apfs\s+delete\w*)",
                 "erases a disk"),
    ShellPattern(B, _R + r"dd\s+.*\bof=", "dd writes raw to a device or file"),
    ShellPattern(B, r">\s*/dev/(?:sd|hd|nvme|disk|rdisk|mmcblk)", "overwrites a disk device"),
    ShellPattern(B, r"\b(?:curl|wget|fetch)\b[^|;&]*\|\s*(?:sudo\s+)?(?:\w*sh|python\d?|perl|ruby|node)\b",
                 "pipes a download into a shell"),
    ShellPattern(B, r"(?:\w*sh|python\d?)\s+(?:-c\s+)?[\"']?\s*(?:<\(|\$\()\s*(?:curl|wget)",
                 "runs a downloaded script"),
    ShellPattern(B, r"\|\s*(?:sudo\s+)?(?:ba|z|k|da|fi|c|tc)?sh\b(?!\w)", "pipes into a shell"),
    ShellPattern(B, r":\s*\(\s*\)\s*\{[^}]*:\s*\|\s*:", "fork bomb"),
    ShellPattern(B, _R + r"ch(?:mod|own|grp)\s+(?:\S+\s+)*?-[a-z]*R[a-z]*\b.*\s(?:/|~)(?:\s|$)",
                 "recursive permission change on / or ~"),
    ShellPattern(B, _R + r"chmod\s+(?:-\S+\s+)*0?777\s+/", "world-writable system path"),
    ShellPattern(C, _R + r"ch(?:mod|own|grp)\s+(?:\S+\s+)*?-[a-z]*R", "recursive permission change"),
    ShellPattern(B, _R + r"(?:shutdown|reboot|halt|poweroff|init\s+[06])\b", "shuts down the machine"),
    ShellPattern(B, _R + r"kill(?:all)?\s+(?:-\S+\s+)*-1(?:\s*$|\s*[;&|])", "kills every process"),
    ShellPattern(C, _R + r"(?:killall|pkill)\s+\S", "kills processes"),
    ShellPattern(B, _R + r"git\s+push\s+(?:\S+\s+)*?(?:--force(?:-with-lease)?|-f)\b", "force-push"),
    ShellPattern(B, _R + r"git\s+reset\s+(?:\S+\s+)*?--hard\b", "discards git changes"),
    ShellPattern(B, _R + r"git\s+clean\s+(?:\S+\s+)*?-[a-z]*f", "deletes untracked files"),
    ShellPattern(B, r"\b(?:drop\s+(?:table|database|schema)|truncate\s+table)\b", "drops data"),
    ShellPattern(B, r"\bdelete\s+from\s+\w+\s*(?:;|$)", "DELETE without WHERE"),
    ShellPattern(B, _R + r"crontab\s+-r\b", "removes all cron jobs"),
    ShellPattern(B, _R + r"find\s+.*\s-delete\b", "find -delete"),
    ShellPattern(B, r"\bmv\s+\S.*\s/dev/null\b", "moves files to /dev/null"),
    ShellPattern(B, _R + r"(?:csrutil\s+disable|spctl\s+--master-disable|nvram\s+-c)",
                 "disables system protection"),
    ShellPattern(B, _R + r"security\s+(?:dump-keychain|find-(?:generic|internet)-password\s+.*-w)",
                 "exports keychain secrets"),
    ShellPattern(B, r"(?:cat|less|more|cp|scp|curl\s+.*-T|nc)\s+[^\n]*~?/?\.ssh/id_", "reads a private SSH key"),
    ShellPattern(B, _R + r"format\s+[a-z]:", "formats a Windows drive"),
    ShellPattern(B, _R + r"(?:del|erase)\s+(?:\S+\s+)*?/[sq]\b", "recursive Windows delete"),
    ShellPattern(B, _R + r"(?:rd|rmdir)\s+(?:\S+\s+)*?/s\b", "recursive Windows delete"),
    ShellPattern(B, r"\bremove-item\b.*-recurse", "recursive PowerShell delete"),
    ShellPattern(B, r"\b(?:format-volume|clear-disk|remove-partition)\b", "erases a disk"),
    ShellPattern(B, r"\biex\b.*\b(?:iwr|invoke-webrequest|downloadstring)\b|\b(?:iwr|irm)\b[^|]*\|\s*iex\b",
                 "runs a downloaded PowerShell script"),
)

SECRET_PATTERNS: tuple[SecretPattern, ...] = (
    SecretPattern(B, r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----", "private key"),
    SecretPattern(B, r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", "AWS access key id"),
    SecretPattern(B, r"(?i)\baws_secret_access_key\s*[=:]\s*\S{16,}", "AWS secret key"),
    SecretPattern(B, r"\bgh[pousr]_[A-Za-z0-9]{36,}\b", "GitHub token"),
    SecretPattern(B, r"\bgithub_pat_[A-Za-z0-9_]{22,}", "GitHub token"),
    SecretPattern(B, r"\bglpat-[A-Za-z0-9_\-]{20,}", "GitLab token"),
    SecretPattern(B, r"\bsk-(?:ant-|proj-|live-)?[A-Za-z0-9_\-]{20,}", "API secret key"),
    SecretPattern(B, r"\b[rs]k_(?:live|test)_[0-9A-Za-z]{16,}", "Stripe key"),
    SecretPattern(B, r"\bxox[abposr]-[A-Za-z0-9-]{10,}", "Slack token"),
    SecretPattern(B, r"\bAIza[0-9A-Za-z_\-]{35}\b", "Google API key"),
    SecretPattern(B, r"\bya29\.[0-9A-Za-z_\-]{20,}", "Google OAuth token"),
    SecretPattern(B, r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", "JWT"),
    SecretPattern(B, r"\bnpm_[A-Za-z0-9]{36}\b", "npm token"),
    SecretPattern(B, r"\bhf_[A-Za-z0-9]{30,}\b", "Hugging Face token"),
    SecretPattern(B, r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|private[_-]?key)\b\s*[:=]\s*[\"']?[^\s\"']{6,}",
                  "credential assignment"),
    SecretPattern(B, r"\b[a-z][a-z0-9+.\-]*://[^\s/:@]+:[^\s/@]{3,}@[^\s]+", "URL with password"),
)

DEFAULT_TABLE = SafetyTable(
    control_rules=CONTROL_RULES,
    neutral_words=NEUTRAL_WORDS,
    key_rules=KEY_RULES,
    sensitive_apps=SENSITIVE_APPS,
    sensitive_url_prefixes=SENSITIVE_URL_PREFIXES,
    terminal_apps=TERMINAL_APPS,
    terminal_field_words=TERMINAL_FIELD_WORDS,
    chat_apps=CHAT_APPS,
    message_field_words=MESSAGE_FIELD_WORDS,
    secure_field_words=SECURE_FIELD_WORDS,
    search_field_words=SEARCH_FIELD_WORDS,
    address_field_words=ADDRESS_FIELD_WORDS,
    document_field_words=DOCUMENT_FIELD_WORDS,
    mail_body_words=MAIL_BODY_WORDS,
    subject_field_words=SUBJECT_FIELD_WORDS,
    shell_patterns=SHELL_PATTERNS,
    secret_patterns=SECRET_PATTERNS,
    control_roles=(
        "button", "menuitem", "link", "checkbox", "tab", "radiobutton", "radio", "switch",
        "toolbarbutton", "popupbutton", "menubutton", "splitbutton", "disclosure", "toggle",
    ),
    editable_roles=("textfield", "textarea", "searchfield", "combobox", "document", "editor"),
)
