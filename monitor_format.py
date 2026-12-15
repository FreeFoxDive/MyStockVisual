"""站内监控与推送共用的价格、标的和单行文本格式。"""
import html
import re

if __package__:
    from .logger import redact_message
else:
    from logger import redact_message


def display_price(price):
    """保留 ETF 的厘位和趋势线阈值的小数，避免现价和触发价被舍入成同一个数。"""
    return f"{price:,.2f}" if round(price, 2) == round(price, 6) else f"{price:,.6f}".rstrip("0")


def md_text(value):
    """共享推送中的用户名、标的名等只作一行文本，不能插入链接或另起标题。"""
    text = " ".join(str(value or "").split())
    if redact_message(text) != text or re.search(r"https?://", text, re.I):
        return "（已隐藏）"
    return re.sub(r"([\\*_\x60\[\]])", r"\\\1", html.escape(text, quote=False))


def public_name(value):
    """Reject missing or private text before trying the next public name source."""
    if not isinstance(value, str) or value.strip().casefold() in {"", "none", "null", "nan", "nat", "<na>", "-", "—"}:
        return None
    if (redact_message(value) != value or re.search(r"[\x00-\x1f\x7f/\\:<>\[\]@=\u2028-\u202e\u2066-\u2069]", value)
            or re.fullmatch(r"(?i)(?:SH|SZ|BJ)?\d{6}(?:\.(?:SH|SZ|BJ))?", value.strip())):
        return None
    return value.strip()


def md_symbol(pos):
    name, symbol = md_text(pos.get("name")), md_text(pos["symbol"])
    return f"{name}（{symbol}）" if name and name != symbol else symbol


# 钉钉有的客户端会忽略颜色。保留文字结论、加粗和可见缩进。
RED, GREEN, BLUE, AMBER, PURPLE = "#dc2626", "#16a34a", "#2563eb", "#ca8a04", "#9333ea"
INDENT = "\u2060\u3000"
MAX_BODY_BYTES = 4096


def strong(text, color=None):
    value = f"**{text}**"
    return f'<font color="{color}">{value}</font>' if color else value


def field(label, value, color=None):
    return f"{label} {strong(value, color)}"


def paired(left, right):
    """窄屏时整字段换行，保留单位、价格和颜色标签。"""
    line = left + " ｜ " + right
    visible = re.sub(r"</?font[^>]*>|\*\*", "", line)
    return [line] if sum(1 if c.isascii() else 2 for c in visible) <= 34 else [left, right]


def card(heading, when, entries, *, icon="🚨", intro=""):
    """entries 依次为账户名、标的、详情行。空行分段，匿名条件不显示账户。"""
    blocks = [f"### {icon} {heading}\n{when}"]
    if intro:
        blocks.append(intro)
    previous = None
    for number, (user, pos, lines) in enumerate(entries, 1):
        account = (pos.get("user_id"), user) if user else ()
        if account != previous:
            blocks.append("---" + (f"\n\n#### 账户 · {md_text(user)}" if user else ""))
            previous = account
        label = strong(f"#{number:02d} · {md_symbol(pos)}")
        detail = "  \n".join(INDENT + line if line else "" for line in lines)
        blocks.append(label + "\n\n" + detail.replace("  \n  \n", "\n\n"))
    return "\n\n".join(blocks)


def _split_entry(entry, room):
    """极长的合并提醒按完整行续页，重列标的。普通记录原样返回。"""
    raw = entry.encode("utf-8")
    if len(raw) <= room:
        yield entry
        return
    if entry.startswith("**#"):
        label, _, detail = entry.partition("\n\n")
        prefix = label + "\n\n"
        available = room - len(prefix.encode("utf-8"))
        # 正常业务字段均为有界单行，优先完整保留价格、单位和颜色标签。
        if detail and all(len(line) <= available for line in detail.encode("utf-8").splitlines(True)):
            for chunk in _split_entry(detail, available):
                if chunk.strip():
                    yield prefix + chunk.rstrip()
            return
    # 非结构化纯文本的兜底，按完整 UTF-8 字符切开。
    while len(raw) > room:
        end = raw.rfind(b"\n", 0, room) + 1
        piece = raw[:end or room].decode("utf-8", errors="ignore")
        yield piece
        raw = raw[len(piece.encode("utf-8")):]
    yield raw.decode("utf-8")


def notification_pages(title, markdown, *, has_intro=False):
    """按完整标的分页，保留标的内部的段落和换行。

    续页重复说明和所属账户。每页按最终 UTF-8 字节数限长，含正文页码和分隔符。
    """
    size = len(markdown.encode("utf-8"))
    if size <= MAX_BODY_BYTES:
        yield title, markdown
        return

    if "\n\n**#01 · " in markdown:
        header, *blocks = re.split(r"\n\n(?=---\n\n|\*\*#\d+ · )", markdown)
        heading, _, rest = header.partition("\n")
        intro = "\n" + rest
    else:
        heading, *blocks = markdown.split("\n\n")
        intro = "\n\n" + blocks.pop(0) if has_intro and blocks else ""
    # 页数不会超过原文字节数。先预留页码，避免从 9 页变 10 页时溢出。
    reserved = f"（{size}/{size}）"
    capacity = MAX_BODY_BYTES - len((heading + reserved + intro).encode("utf-8"))
    # 防止异常格式的长标题或账户行挤掉整页。此时保留原文，页码只放在推送标题。
    max_account = max((len(b.encode("utf-8")) + 2 for b in blocks if b.startswith(("---", "账户 **"))), default=0)
    if not blocks or capacity - max_account - 2 < 4:
        pieces = list(_split_entry(markdown, MAX_BODY_BYTES))
        for index, body in enumerate(pieces, 1):
            yield f"{title}（{index}/{len(pieces)}）", body
        return
    pages = []
    current = ""
    account = ""
    page_account = ""
    for block in blocks:
        if block.startswith(("---", "账户 **")):
            account = "\n\n" + block
            continue
        prefix = account if account != page_account else ""
        addition = prefix + "\n\n" + block
        if current and len((current + addition).encode("utf-8")) > capacity:
            pages.append(current)
            current = ""
        if not current:
            # 标题和说明只含程序生成的文字，账户名在入库时限制为 32 字符。
            room = capacity - len(account.encode("utf-8")) - 2
            pieces = list(_split_entry(block, room))
            pages.extend(account + "\n\n" + piece for piece in pieces[:-1])
            current = account + "\n\n" + pieces[-1]
        else:
            current += addition
        page_account = account
    if current:
        pages.append(current)
    for index, body in enumerate(pages, 1):
        suffix = f"（{index}/{len(pages)}）"
        yield title + suffix, heading + suffix + intro + body
