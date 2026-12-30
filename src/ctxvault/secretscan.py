"""Find passwords and keys in text. Best effort: it knows formats and wording, not whether a word is your password.

FORMATS are unmistakable and are removed anywhere. LABELLED values (password = ..., "api_key": "...") are removed when
they look like a value and not like code, because chats are full of harmless `token = get_token()`."""
import re

MARK = "[redacted secret]"

FORMATS = re.compile("|".join((
    r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----|\Z)",
    r"\bAGE-SECRET-KEY-1[0-9A-Z]{50,}",
    r"\bsk-[A-Za-z0-9_\-]{20,}", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",                                    # OpenAI, Anthropic, OpenRouter; AWS
    r"\bgh[pousr]_[A-Za-z0-9]{30,}", r"\bgithub_pat_[A-Za-z0-9_]{30,}", r"\bglpat-[0-9A-Za-z_\-]{20,}",
    r"\bxox[abeprs]-[A-Za-z0-9\-]{10,}", r"\bxapp-[0-9A-Za-z\-]{20,}",
    r"https://hooks\.slack\.com/services/[A-Za-z0-9/]{20,}", r"https://(?:\w+\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w\-]{30,}",
    r"\b\d{8,10}:AA[0-9A-Za-z_\-]{33}", r"\b[MNO][A-Za-z\d_\-]{23,25}\.[A-Za-z\d_\-]{6}\.[A-Za-z\d_\-]{27,}",  # Telegram, Discord bots
    r"\bAIza[0-9A-Za-z_\-]{35}", r"\bGOCSPX-[0-9A-Za-z_\-]{20,}", r"\bya29\.[0-9A-Za-z_\-]{20,}", r"\b1//0[0-9A-Za-z_\-]{30,}",  # Google
    r"\b[srp]k_live_[0-9A-Za-z]{16,}", r"\brk_(?:live|test)_[0-9A-Za-z]{16,}", r"\bsk_test_[0-9A-Za-z]{16,}", r"\bwhsec_[0-9A-Za-z+/=]{20,}",
    r"\bcfsk_[a-z]+_[0-9A-Za-z_]{20,}", r"\brzp_live_[0-9A-Za-z]{14,}",                                # Cashfree, Razorpay
    r"\bSG\.[\w\-]{16,}\.[\w\-]{16,}", r"\bkey-[0-9a-f]{32}\b", r"\bre_[A-Za-z0-9]{6,}_[A-Za-z0-9]{16,}",  # SendGrid, Mailgun, Resend
    r"\bnpm_[0-9A-Za-z]{36}", r"\bpypi-[0-9A-Za-z_\-]{50,}", r"\bdckr_pat_[0-9A-Za-z_\-]{20,}", r"\bhf_[0-9A-Za-z]{30,}",
    r"\bgsk_[0-9A-Za-z]{40,}", r"\bxai-[0-9A-Za-z]{40,}", r"\bpplx-[0-9A-Za-z]{40,}", r"\bnvapi-[0-9A-Za-z_\-]{40,}",
    r"\bdop_v1_[0-9a-f]{60,}", r"\bshp(?:at|ca|pa|ss)_[0-9a-fA-F]{32}", r"\bsbp_[0-9a-f]{40}", r"\blin_api_[0-9A-Za-z]{32,}",
    r"\bntn_[0-9A-Za-z]{40,}", r"\bfigd_[0-9A-Za-z_\-]{30,}", r"\bATATT3[0-9A-Za-z_\-=]{50,}", r"\bhvs\.[0-9A-Za-z_\-]{24,}",
    r"\bPMAK-[0-9a-f]{24}-[0-9a-f]{34}", r"\bdapi[0-9a-f]{32}\b", r"\bEAA[0-9A-Za-z]{60,}", r"\bcfut_[0-9A-Za-z_\-]{30,}",
    r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}",                             # JWT: sessions, Supabase, Turso
)), re.S)

_WORD = (r"(?:pass(?:word|wd|phrase|code)|pwd|secret(?:[_\- ]?(?:access[_\- ]?)?key)?|api[_\- ]?key|(?:access|auth|refresh|bot|bearer|session|id|api)[_\- ]?token"
         r"|token|private[_\- ]?key|client[_\- ]?secret|account[_\- ]?key|credentials?|webhook[_\- ]?secret|encryption[_\- ]?key|signing[_\- ]?key)")
_LABELLED = re.compile(
    # .env line: NAME_TOKEN=value
    r"(?P<env>(?m:^)[ \t>$]*(?:export\s+|set\s+|\$env:)?[A-Z0-9_]{0,60}?(?:PASSWORD|PASSWD|PASS|PWD|SECRET|TOKEN|KEY|CREDENTIALS?|DSN)[A-Z0-9_]{0,40}[ \t]*=[ \t]*)(?P<env_v>\"[^\"\n]{6,}\"|'[^'\n]{6,}'|[^\s\"'$<{(][^\s]{5,})"
    # quoted value: "password": "...", api_key='...'
    r"|(?P<q>(?i:" + _WORD + r"[\w\-]{0,40})[\"'`]?[ \t]{0,20}(?::=|:|=>|=)[ \t]{0,20})(?P<q_v>\"[^\"\n]{6,}\"|'[^'\n]{6,}'|`[^`\n]{6,}`)"
    # plain value: password: x, the password is x
    r"|(?P<p>(?i:" + _WORD + r"[\w\-]{0,40})(?:(?i:[ \t]{1,3}(?:is|was|to))[ \t]{0,3}:?|[ \t]{0,20}[:=])[ \t]{0,20})(?P<p_v>[^\s\"'`,;<>()\[\]{}]{6,})"
    # command line: --password x, --token=x, curl -u user:x
    r"|(?P<f>--(?i:[\w\-]{0,30}?" + _WORD + r")[= ]\s*)(?P<f_v>[^\s$<\-][^\s]{4,})"
    r"|(?P<c>\bcurl\b[^\n]{0,120}?\s(?:-u|--user)\s*[\"']?[^\s:\"']+:)(?P<c_v>[^\s\"'$]{4,300})"
    # passwords and keys inside links and headers
    r"|(?P<u>\b[a-z][a-z0-9+.\-]{0,20}://[^\s:/@]{0,100}:)(?P<u_v>[^\s/@$<{]{3,300})(?=@)"
    r"|(?P<g>[?&](?i:[\w\-]{0,40}?(?:token|key|secret|password|signature|sig|code))=)(?P<g_v>[^\s&\"'#<>{$]{12,})"
    r"|(?P<l>/c/)(?P<l_v>[A-Za-z0-9_\-]{40,})(?=/mcp)"
    r"|(?P<b>(?i:\b(?:bearer|basic)\s+))(?P<b_v>[A-Za-z0-9._~+/=\-]{20,})"
    r"|(?P<k>(?i:\b(?:set-)?cookie:\s*))(?P<k_v>[^\n]{12,})"
    r"|(?P<x>(?i:\bx-[\w\-]{0,40}?(?:key|token|secret)\s*:\s*))(?P<x_v>[^\s\"']{8,})")

_PLACEHOLDER = re.compile(r"(?i)^(?:your|my|the|change|example|sample|dummy|fake|placeholder|redacted|xxx|\*{3}|\.{3}|<|\$|%|\{|process\.|os\.|env\b|import\.|string|undefined|required|optional)")


def _random_looking(v: str) -> bool:
    """`password: hunter2xyz` yes; `token: undefined`, `api_key = settings.key` no."""
    if re.search(r"[A-Za-z_]\w*\.[a-z_]\w*", v) and not re.search(r"\d", v):
        return False  # attribute access
    return bool(re.search(r"\d", v) or re.search(r"[!@#$%^&*+~?]", v)) and bool(re.search(r"[A-Za-z]", v))


def _swap(m) -> str:
    kind = next(k for k in ("env", "q", "p", "f", "c", "u", "g", "l", "b", "k", "x") if m[k] is not None)
    head, value = m[kind], m[kind + "_v"]
    quote = value[0] if value[:1] in "\"'`" and value[-1:] == value[:1] else ""
    bare = value.strip("\"'`")
    if MARK in m[0] or value.startswith("[redacted") or _PLACEHOLDER.search(bare):
        return m[0]
    if kind == "p":
        bare = bare.rstrip(".!?:")
        if not _random_looking(bare):
            return m[0]
        return head + MARK + value[len(bare):]
    if kind == "q" and " " in bare and not re.search(r"\d", bare):
        return m[0]  # a label such as "password": "Enter your password"
    if kind == "env" and re.search(r"KEY\w*\s*=", head) and not _random_looking(bare):
        return m[0]  # SORT_KEY=created_at
    if kind == "env" and bare.isdigit() and len(bare) < 8:
        return m[0]  # MAX_TOKENS=128000
    return head + quote + MARK + quote


def scrub(text: str) -> str:
    return _LABELLED.sub(_swap, FORMATS.sub(MARK, text))


def found(text: str) -> bool:
    return bool(FORMATS.search(text)) or scrub(text) != text
