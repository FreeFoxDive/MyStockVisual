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


def md_symbol(pos):
    name, symbol = md_text(pos.get("name")), md_text(pos["symbol"])
    return f"{name}（{symbol}）" if name and name != symbol else symbol


# 两个通道共用一份 Markdown。ntfy 超过此大小会转为附件。
MAX_BODY_BYTES = 4096


def _split_entry(entry, room):
    """只在单条记录本身过长时拆行。异常长的单行也按完整 UTF-8 字符切开。"""
    raw = entry.encode("utf-8")
    while len(raw) > room:
        end = raw.rfind(b"\n", 0, room) + 1
        piece = raw[:end or room].decode("utf-8", errors="ignore")
        yield piece
        raw = raw[len(piece.encode("utf-8")):]
    yield raw.decode("utf-8")


def notification_pages(title, markdown, *, has_intro=False):
    """监控模板用空行分隔标题、可选说明、账户和逐条提醒，条内换行用单换行。

    续页重复说明和所属账户。每页按最终 UTF-8 字节数限长，含正文页码和分隔符。
    """
    size = len(markdown.encode("utf-8"))
    if size <= MAX_BODY_BYTES:
        yield title, markdown
        return

    heading, *blocks = markdown.split("\n\n")
    intro = "\n\n" + blocks.pop(0) if has_intro and blocks else ""
    # 页数不会超过原文字节数。先预留页码，避免从 9 页变 10 页时溢出。
    reserved = f"（{size}/{size}）"
    capacity = MAX_BODY_BYTES - len((heading + reserved + intro).encode("utf-8"))
    # 防止异常格式的长标题或账户行挤掉整页。此时保留原文，页码只放在推送标题。
    max_account = max((len(b.encode("utf-8")) + 2 for b in blocks if b.startswith("账户 **")), default=0)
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
        if block.startswith("账户 **"):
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
