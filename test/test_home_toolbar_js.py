# -*- coding: utf-8 -*-
"""主页顶栏 + 平板布局回归测试 (静态结构断言 + 判定口径真源码镜像)。

覆盖的几起「布局事故」:
  * 顶栏入口文案收短 (监控中心→监控, 交易记录→交易), 刷新按钮只留图标;
  * 顶栏不得因行情数字/秒级时钟变宽窄而在一行/两行之间反复跳 —— 信息组可收缩并
    裁掉尾部次要字段, 宽屏右侧功能组不换行, 秒级时钟定宽;
  * 顶栏/记录栏/指标栏高度变化时图表容器尺寸跟着变, 必须触发 chart.resize
    (否则 ECharts 画布与 overlay 画线层一起和容器错位);
  * 平板周期条默认只显示 3 个周期, 翻页按真实按钮宽度而不是固定像素;
  * 平板 (触屏 或 ≤1536px) 顶栏口径: 不显示秒级时钟、入口只留图标、指标栏固定单行横向滚动
    (换行时栏高随周期在 1/2 行之间跳)、搜索框按 symbol.ex 收窄、下拉长名称限宽省略;
  * isTabletUi 的判定口径、RSI/KDJ 各周期可选 (从 index.html 抽真源码用 node 执行)。

运行:
    venv/Scripts/python.exe -u visual/test/test_home_toolbar_js.py
"""

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

_VISUAL_DIR = Path(__file__).resolve().parents[1]
INDEX_HTML = _VISUAL_DIR / "static" / "index.html"
READOUTS = "const BarReadouts = require(" + json.dumps(str(_VISUAL_DIR / "static/js/bar-readouts.js")) + ");\n"


def _extract_fn(src: str, name: str) -> str:
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", src)
    if not m:
        raise AssertionError(f"index.html 中找不到 function {name}")
    start = src.index("{", m.end() - 1)
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[m.start():i + 1]
    raise AssertionError(f"function {name} 大括号不配对")


def _css_block(src: str, selector: str) -> str:
    """取第一个 `selector { ... }` 规则正文 (CSS 无嵌套, 按大括号配平即可)。"""
    i = src.index(selector + " {")
    start = src.index("{", i)
    depth = 0
    for j in range(start, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[start:j + 1]
    raise AssertionError(f"{selector} 大括号不配对")


def _extract_arrow(src: str, name: str) -> str:
    """抽取 `const NAME = (...) => { ... };` (箭头函数版 _extract_fn)。"""
    m = re.search(r"const\s+" + re.escape(name) + r"\s*=\s*\(", src)
    if not m:
        raise AssertionError(f"index.html 中找不到 const {name} = (...) =>")
    start = src.index("{", src.index("=>", m.end()))
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[m.start():i + 1] + ";"
    raise AssertionError(f"const {name} 箭头函数大括号不配对")


def _extract_formatter(fn_src: str) -> str:
    """从函数源码里取出内联的 `formatter: function(ps) { ... }` 并包成 const。

    tooltip 的 formatter 挂在 option 字面量里, 没有名字, 抽不到就无从执行; 这里按
    大括号配平取出函数体, 再补一个名字方便在 node 里直接调用。
    """
    marker = "formatter: function(ps) {"
    i = fn_src.index(marker)
    start = i + len(marker) - 1
    depth = 0
    for j in range(start, len(fn_src)):
        if fn_src[j] == "{":
            depth += 1
        elif fn_src[j] == "}":
            depth -= 1
            if depth == 0:
                return "const formatter = function(ps) " + fn_src[start:j + 1] + ";"
    raise AssertionError("formatter 大括号不配对")


class ToolbarStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = INDEX_HTML.read_text(encoding="utf-8")
        cls.toolbar = cls.src[cls.src.index('<div id="toolbar">'):cls.src.index('<div id="history-bar"')]

    def test_entry_labels_shortened(self):
        """顶栏入口文案收短; 全称保留在 title 里, 悬浮仍能看全。"""
        for anchor, short, full in (("monitor-entry", "监控", "监控中心"),
                                    ("weekly-entry", "周频", "周频策略账户"),
                                    ("trades-entry", "交易", "交易记录")):
            i = self.toolbar.index(f'id="{anchor}"')
            open_tag = self.toolbar[i:self.toolbar.index(">", i)]
            text_end = self.toolbar.index("</button>", i)
            text = self.toolbar[self.toolbar.index(">", i) + 1:text_end]
            self.assertIn(short, text, f"{anchor} 文案应为 {short}")
            self.assertNotIn(full, text, f"{anchor} 顶栏文案应收短")
            self.assertIn(full, open_tag, f"{anchor} 的 title 应保留全称")

    def test_refresh_button_icon_only(self):
        i = self.toolbar.index('id="btn-refresh"')
        open_tag = self.toolbar[i:self.toolbar.index(">", i)]
        body = self.toolbar[self.toolbar.index(">", i) + 1:self.toolbar.index("</button>", i)]
        self.assertIn('class="icon-btn"', open_tag, "刷新按钮走统一图标按钮样式")
        self.assertIn('aria-label="刷新"', open_tag, "文字去掉后必须有无障碍名")
        self.assertIn("title=", open_tag)
        self.assertIn("<svg", body)
        self.assertNotIn("刷新", body, "按钮内不应再有文字节点")
        # 旧的字+图标样式已无引用, 不该留在样式表里
        self.assertNotIn("icon-text-btn", self.src)

    def test_toolbar_cannot_flip_row_count_on_text_width(self):
        """顶栏行数只由断点决定, 不随行情文字宽度跳 (核心回归点)。

        实测几何: 信息行最长约 1000px (代码/名称/成交额/换手/…), 功能组约 950~1200px
        (搜索+周期条+入口+图标), 而成交额 万↔亿、换手出现/消失、秒级时钟变宽都会改变
        信息行宽度 —— 只要总宽压在阈值上, 功能组就会在一行/两行之间反复切。

        例外: 大宽度触屏 (iPad Pro 13 横屏 1376 这类) 改成实测争取单行, 由 .tb-2row 兜底
        (见 test_wide_touch_can_merge_into_one_row) —— 桌面各断点的规则仍然是定死的。
        """
        narrow = _css_block(self.src, "@media (min-width: 1000px) and (max-width: 1919px)")
        self.assertIn("#toolbar .info-group", narrow)
        self.assertIn("overflow: hidden", narrow, "信息行须可裁掉尾部次要字段")
        self.assertIn("min-width: 0", narrow)
        self.assertIn("flex: 1 1 100%", narrow, "窄于 1920 时功能组独占一行")
        self.assertIn("flex-wrap: nowrap", narrow, "功能组内部不换行")

        wide = _css_block(self.src, "@media (min-width: 1920px)")
        self.assertIn("flex: 1 1 0", wide, "够宽时信息行取剩余宽度, 永不挤走功能组")
        self.assertIn("min-width: 0", wide)
        self.assertIn("overflow: hidden", wide)
        self.assertIn("flex: 0 0 auto", wide, "功能组回到第一行右端")
        self.assertIn("margin-left: auto", wide)
        # 1920 及以上必须是一行: 断点不得再往后拖 (曾经写成 2049, 1920 屏白白多占一行)
        self.assertNotIn("@media (min-width: 2049px)", self.src)

    def test_narrow_screen_keeps_wrapping(self):
        """窄屏保持原有「信息组换行」策略: 宁可多占一行也不裁字段。"""
        info = _css_block(self.src, "#toolbar .info-group")
        self.assertIn("flex-shrink: 0", info, "基础规则仍是窄屏口径")
        self.assertNotIn("overflow: hidden", info)
        narrow = _css_block(self.src, "@media (max-width: 900px)")
        self.assertIn("flex-wrap: wrap", narrow)
        self.assertIn("white-space: normal", narrow)
        self.assertIn("#toolbar .oh, #toolbar #info-time", narrow,
                      "平板宽度就先摘掉次要行情字段, 给功能组留余量")
        self.assertNotIn("@media (max-width: 768px)", self.src, "该断点整块上移到 900px")

    def test_volatile_readouts_have_stable_width(self):
        """逐 tick 重写的字段必须定宽, 否则每次刷新都在重排。"""
        self.assertIn("width: 9ch", _css_block(self.src, "#info-time"))
        self.assertIn("text-align: right", _css_block(self.src, "#info-time"))

    def test_chart_resizes_when_top_strips_change_height(self):
        body = _extract_fn(self.src, "initChart")
        self.assertIn("ResizeObserver", body, "容器尺寸变化必须被监听")
        self.assertIn("STATE.chart.resize", body)
        self.assertIn("redrawDrawings()", body, "overlay 画线层要跟着重投影")


class TabletPeriodStripTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = INDEX_HTML.read_text(encoding="utf-8")

    def test_visible_counts_declared(self):
        self.assertIn("const PERIOD_VISIBLE_TABLET = 3;", self.src)
        self.assertIn("const PERIOD_VISIBLE_DESKTOP = 5;", self.src)
        # 桌面仍是 CSS 的 252px 固定宽度, 平板才由 JS 量出 3 个按钮的宽
        self.assertIn("width: 252px", _css_block(self.src, "#toolbar .period-viewport"))

    def test_layout_viewport_measures_buttons(self):
        body = _extract_fn(self.src, "layoutPeriodViewport")
        self.assertIn("isTabletUi()", body, "只有平板才收窄")
        self.assertIn("periodBtnOffset", body, "按真实按钮宽度算, 不写死像素")
        self.assertIn("innerWidth", body, "极窄视口要有兜底上限")
        # 非平板清掉内联宽度, 回落 CSS
        self.assertIn("viewport.style.width = ''", body)

    def test_shared_offset_helper(self):
        """量宽与滚入视野必须用同一套偏移口径 (两者 offsetParent 相同)。"""
        helper = _extract_fn(self.src, "periodBtnOffset")
        self.assertIn("offsetLeft", helper)
        self.assertIn("periodBtnOffset", _extract_fn(self.src, "ensurePeriodVisible"))
        self.assertIn("periodBtnOffset", _extract_fn(self.src, "initPeriodScroller"))

    def test_scroll_step_follows_button_width(self):
        body = _extract_fn(self.src, "initPeriodScroller")
        self.assertIn("PERIOD_VISIBLE_TABLET", body)
        self.assertIn("PERIOD_VISIBLE_DESKTOP", body)
        self.assertNotIn("Math.max(120, viewport.clientWidth * .8)", body,
                         "旧的固定像素翻页会把按钮滚偏")
        self.assertIn("orientationchange", body, "转屏后要重量宽度")
        self.assertIn("layoutPeriodViewport()", body)
        # 折叠式「更多周期」是废弃方案, 不得回归
        self.assertNotIn("togglePeriodMore", self.src)
        self.assertNotIn('class="extra-period"', self.src)


class TabletLayoutTest(unittest.TestCase):
    """平板 / ≤1536 窄桌面口径: 触屏 或 ≤1536px (与 isTabletUi() 同一条判定)。

    覆盖的事故:
      * 768~1024 的平板掉在 900px 与 1000px 两条断点之间: 秒级时钟照显示、指标栏照换行、
        搜索框跟着触控按钮放大到 38px/16px (比同排按钮还显眼);
      * 指标栏换行时 pill 数量随周期变 (分时少 筹码/动力系统/通道 三个), 栏高就在
        「日K 两行 / 分时 一行」之间跳, 图表跟着上下一截 → 平板改成固定单行 + 横向滚动;
      * 14 寸及以下笔记本 (视口 ≤1536) 原先走桌面「功能组独占一行」口径, 顶栏空间浪费;
        现与 11 寸 pad 同布局 (只动布局, 不动 38px 触控块)。
      * 入口文案 (监控/选股/交易) 在平板/手机上仍占位 → 只留图标, 进度只能写文字层。
      * 信息行的 开/高/低 在平板被截断/被整条摘掉 → 改成「实测一行放不下才收次要读数」
        (见 test_info_row_drops_stats_only_when_it_does_not_fit 与 test_info_drop_plan)。
    """

    TABLET_MQ = "@media (max-width: 1536px), (pointer: coarse)"
    WIDE_MQ = ("@media (min-width: 1025px) and (pointer: coarse), "
               "(min-width: 1025px) and (max-width: 1536px)")

    @classmethod
    def setUpClass(cls):
        cls.src = INDEX_HTML.read_text(encoding="utf-8")
        cls.tablet = _css_block(cls.src, cls.TABLET_MQ)

    def test_same_criteria_and_source_order(self):
        """口径与 isTabletUi() 一致, 且必须排在 640 手机块之前 (手机块要能覆盖它)。"""
        js = _extract_fn(self.src, "isTabletUi")
        self.assertIn("(pointer: coarse)", js)
        self.assertIn("innerWidth <= 1536", js)
        self.assertIn("(pointer: coarse)", self.TABLET_MQ)
        self.assertIn("(max-width: 1536px)", self.TABLET_MQ)
        self.assertLess(self.src.index(self.TABLET_MQ + " {"),
                        self.src.index("@media (max-width: 640px) {"),
                        "平板块排在手机块之后就会把手机的浮层/字号盖坏")

    def test_hides_clock_and_entry_text(self):
        """平板: 不占秒级时钟的空间; 入口只留图标 (文字层隐藏, 图标仍可点)。"""
        self.assertIn("#toolbar #info-time { display: none; }", self.tablet)
        self.assertIn("#toolbar .nav-txt { display: none; }", self.tablet)
        self.assertIn("row-gap: 2px", self.tablet, "两行时行距要收紧 (原本 6px)")
        self.assertIn("#toolbar .nav-btn { padding: 6px 9px; }", self.tablet,
                      "只剩图标后要收成图标按钮的尺寸 (触控那条 8px 14px 会把图标按钮撑胖)")
        # 扫描进度是实时状态, 收起来就看不见了
        self.assertIn("#toolbar .nav-btn.scanning .nav-txt { display: inline; }", self.tablet)

    def test_entry_buttons_are_two_layers_with_accessible_name(self):
        """图标/文字必须是两个节点: 文字层被 CSS 藏掉后, 无障碍名要落在标签上。"""
        for anchor, ico, txt, full in (("monitor-entry", "🛡", "监控", "监控中心"),
                                       ("screener-entry", "🎯", "选股", "条件选股"),
                                       ("weekly-entry", "📅", "周频", "周频策略账户"),
                                       ("trades-entry", "📒", "交易", "交易记录统计")):
            i = self.src.index(f'id="{anchor}"')
            open_tag = self.src[i:self.src.index(">", i)]
            body = self.src[self.src.index(">", i) + 1:self.src.index("</button>", i)]
            self.assertIn('class="nav-btn"', open_tag, anchor)
            self.assertIn(f'aria-label="{full}"', open_tag, f"{anchor} 缺无障碍名 (文字层会隐藏)")
            self.assertIn(f'<span class="nav-ico" aria-hidden="true">{ico}</span>', body, anchor)
            self.assertIn(f'<span class="nav-txt">{txt}</span>', body, anchor)
        self.assertIn("gap: 4px", _css_block(self.src, "#toolbar .nav-btn"),
                      "图标与文字的间距由容器给: 文字层隐藏后间距自动消失")

    def test_screener_badge_only_writes_text_layer(self):
        """进度只写文字层: innerHTML 整体覆写会把图标/文字两层抹平, 平板上又冒出「选股」两字。"""
        fn = _extract_fn(self.src, "refreshScreenerBadge")
        self.assertNotIn("innerHTML", fn)
        self.assertIn("`${pct}%`", fn, "扫描中显示百分比")
        self.assertIn('"排队"', fn, "排队中显示「排队」(任务化后本人任务才有徽章)")
        self.assertIn("选股失败", fn, "失败不能提示成「选股完成: 命中 0 只」")
        self.assertIn("setNavText(btn, '选股')", fn)
        self.assertIn('classList.add("scanning")', fn, "扫描态仍要驱动 CSS 把进度露出来")
        setter = _extract_fn(self.src, "setNavText")
        self.assertIn("querySelector('.nav-txt')", setter)

    def test_indicator_bar_single_row(self):
        """指标栏收起时固定单行 + 隐藏滚动条: 栏高恒定, 切周期不再上下跳。

        换行布局下, 分时比日K 少 筹码/动力系统/通道 三个 pill (见 applyPeriodUI),
        1 行与 2 行之间切换会把图表高度来回改。点「更多」后改换行, 见下一例。"""
        bar = self.tablet[self.tablet.index("#indicator-bar {"):]
        self.assertIn("flex-wrap: nowrap", bar)
        self.assertIn("overflow-x: auto", bar)
        self.assertIn("scrollbar-width: none", bar)
        self.assertIn("-webkit-overflow-scrolling: touch", bar)
        self.assertIn("#indicator-bar::-webkit-scrollbar { display: none; }", bar,
                      "藏不住滚动条的话 Windows 的 17px 横条自己就把栏顶高了")
        self.assertIn("#indicator-bar label,", bar, "nowrap 下 pill 必须先定住宽度")
        self.assertIn("#indicator-bar .cfg-mini,", bar)
        self.assertIn("#indicator-bar select { flex-shrink: 0; }", bar)
        # 触发换行的三个 pill 仍由周期决定显隐 (单行只是把结果藏进横向滚动里)
        ui = _extract_fn(self.src, "applyPeriodUI")
        for lbl in ("lbl-chip", "lbl-impulse", "lbl-channel"):
            self.assertIn(lbl, ui)

    def test_indicator_bar_wraps_when_more_open(self):
        """14 寸笔记本点「更多」必须换行。单行横滑把滚动条藏掉, 鼠标拖拽也不会滚。"""
        self.assertIn("#indicator-bar.show-extra {", self.tablet)
        extra = self.tablet[self.tablet.index("#indicator-bar.show-extra {"):]
        extra = extra[:extra.index("}")]
        self.assertIn("flex-wrap: wrap", extra)
        self.assertIn("overflow-x: visible", extra)
        phone = _css_block(self.src, "@media (max-width: 640px)")
        self.assertIn("#indicator-bar.show-extra {", phone,
                      "手机浮层那一行不能被平板块的 show-extra 换行带偏")
        self.assertIn("position: absolute", extra, "展开后浮在图表上, 不把图表往下推")
        self.assertIn("#ind-slot", self.tablet)
        self.assertIn("height: 40px", self.tablet, "外层占住一行的高度")

    def test_pad_surfaces_checked_extras_and_scroll_hints(self):
        """已勾选的低频副图留在一行里; 放不下时有左右箭头, 不再只靠藏起来的滚动条。"""
        self.assertIn("#indicator-bar .extra-ind.surface:has(input:checked)", self.tablet)
        self.assertIn("#ind-scroll-left", self.src)
        self.assertIn("#ind-scroll-right", self.src)
        for anchor in ('id="chk-atr"', 'id="chk-wr"', 'id="chk-log"'):
            tag = self.src[self.src.rindex("<label", 0, self.src.index(anchor)):self.src.index(">", self.src.index(anchor))]
            self.assertIn("surface", tag, anchor)
        # 缺口/信息/提示框不上浮
        gap = self.src[self.src.rindex("<label", 0, self.src.index('id="lbl-gap"')):self.src.index(">", self.src.index('id="lbl-gap"'))]
        self.assertNotIn("surface", gap)
        self.assertIn('class="ind-tip"', self.src)
        self.assertIn("#indicator-bar:not(.show-extra) .ind-tip { display: none; }", self.tablet)
        fold = _extract_fn(self.src, "isPadFoldUi")
        self.assertIn("isTabletUi()", fold)
        self.assertIn("!isPhoneUi()", fold)
        more = _extract_fn(self.src, "toggleIndMore")
        self.assertIn("isPadFoldUi()", more, "平板展开不写入配置")
        apply = _extract_fn(self.src, "applyConfig")
        self.assertIn("if (!isPadFoldUi())", apply, "平板不恢复上次的展开")

    def test_phone_block_still_wins(self):
        """手机 (≤640) 不能被平板块带坏: 浮层照旧、不被 overflow 裁掉、字号仍 16px。"""
        narrow = _css_block(self.src, "@media (max-width: 640px)")
        self.assertIn("flex-wrap: nowrap", narrow)
        self.assertIn("overflow: visible", narrow,
                      "浮层 #ind-body 是绝对定位子节点, 被 overflow 裁掉就点不到")
        self.assertIn("#indicator-bar.sheet-open #ind-body { display: flex; }", narrow)
        self.assertIn('#toolbar input[type="text"] { width: 120px; font-size: 16px; min-height: 38px; }',
                      narrow, "手机保留 16px 防 iOS 聚焦放大")

    def test_search_input_sized_for_symbol(self):
        """搜索框宽度按 symbol.ex 定 (服务端 symbol 最长 9 字符, 如 688004.SH), 不再 160px。"""
        self.assertIn("width: 120px", self.tablet)
        self.assertIn("font-size: 14px", self.tablet)
        self.assertIn("min-height: 32px", self.tablet)
        # 聚焦抬回 16px 只给触屏 (iOS 防放大); 鼠标窄屏不套用, 免得聚焦时字号跳
        coarse = _css_block(self.src, "@media (pointer: coarse)")
        focus_rule = '#toolbar input[type="text"]:focus { font-size: 16px; }'
        self.assertIn(focus_rule, coarse)
        self.assertNotIn(':focus { font-size: 16px; }', self.tablet)
        # 触控块不得写输入框宽度/高度: 它排在平板块之后, 会把 14px/32px 顶回 16px/38px;
        # 只允许上面那条 :focus 字号
        stripped = coarse.replace(focus_rule, "")
        self.assertNotIn('input[type="text"]', stripped)
        # 120px 放不下原 placeholder → 收短
        self.assertIn('placeholder="代码/名称"', self.src)
        self.assertNotIn("输入代码或名称搜索", self.src)

    def test_info_row_drops_stats_only_when_it_does_not_fit(self):
        """顶栏信息行: 默认全显示, **实测**一行放不下才按优先级收起次要读数。

        回归点: 原先按设备档收 (平板块固定隐藏三个统计读数), 宽屏明明放得下也收; 而 开/高/低
        在 DOM 尾部, 1000~1919 那条「装不下就裁尾部」正好把它截断 (iPad Mini 横屏), 900 那条
        更是在竖屏把它整条摘掉。
        """
        # 布局侧走类, 数据侧继续写内联 display; 绝不 !important 盖掉数据侧「没数据就不显示」的闸门
        self.assertIn("#toolbar .info-group > .rd-drop { display: none; }", self.src)
        self.assertNotIn(".rd-drop { display: none !important", self.src)
        self.assertIn("const INFO_DROP_ORDER = ['info-pledge', 'info-shares', 'info-amount', "
                      "'info-premium', 'info-turnover'];", self.src, "收起顺序即优先级, 顺序变了要写进用例")
        plan = _extract_fn(self.src, "infoDropPlan")
        self.assertIn("INFO_DROP_ORDER", plan)
        self.assertIn("return null;", plan, "收光仍放不下 → 交回 CSS (窄屏换行), 而不是硬收")
        fit = _extract_fn(self.src, "fitInfoRow")
        self.assertIn("infoRowBudget(", fit, "预算来自顶栏可用宽度, 不是信息行自己的框宽")
        self.assertNotIn("group.getBoundingClientRect().width, gap", fit,
                         "拿信息行自己的框宽当预算是错的: flex-basis:auto 时它等于内容宽, "
                         "收过字段后更小 → 会把「已收」判成「放不下」, 字段再也放不回来")
        self.assertIn("el.getBoundingClientRect().width", fit,
                      "逐项宽度要用小数值: offsetWidth 取整后十来项累加能凭空多出 1px (实测过)")
        self.assertIn("r.bottom > gt.top + 1 && r.top < gt.bottom - 1", fit,
                      "只算同一行的兄弟项, 高矮不一要比纵向重叠而不是 top")
        self.assertIn("const INFO_FIT_SLACK = ", self.src, "亚像素容差常量 (取值由 test_info_drop_plan 用例锁)")
        self.assertIn("classList.remove('rd-drop')", fit, "先全放回再从头量: 幂等, 变宽会自动放回来")
        self.assertIn("classList.add('rd-drop')", fit)
        self.assertIn("scheduleFitInfoRow", _extract_fn(self.src, "wireInfoRowFit"),
                      "尺寸一变就重算 (ResizeObserver 盯信息行本身)")
        self.assertIn("wireInfoRowFit();", self.src, "启动时要接上")
        self.assertIn("scheduleFitInfoRow", _extract_fn(self.src, "scheduleFitInfoRow"),
                      "rAF 合并 (行情每秒重写读数, 不必每帧都量)")
        # 挂钩点: 行情快照与换股/换周期都过 updateFundInfo; 质押是异步到的;
        # 持仓中徽章显隐会改宽度; resize/转屏/字体就绪都走 initPeriodScroller 的 relayout
        for fn in ("updateFundInfo", "syncPosition", "initPeriodScroller"):
            self.assertIn("scheduleFitInfoRow()", _extract_fn(self.src, fn), f"{fn} 应重算顶栏信息行")
        pledge = self.src[self.src.index("/api/pledge"):]
        pledge = pledge[:pledge.index("}).catch")]   # 整个回调 (它同时还会把质押并进面板)
        self.assertIn("scheduleFitInfoRow()", pledge, "质押响应回来要重算")
        # 平板块: 开/高/低 放回来 + 901~999 那道缝补上可收缩; 但不再按断点收字段
        self.assertIn("#toolbar .oh { display: inline-block; }", self.tablet,
                      "竖屏 768 也要看得到 开/高/低")
        self.assertIn("#toolbar .info-group { flex: 0 1 auto; min-width: 0; }", self.tablet,
                      "901~999 无可收缩规则 → 整行溢出视口被 body 裁掉")
        for pid in ("info-pledge", "info-shares", "info-amount", "info-premium", "info-turnover"):
            self.assertNotIn(f"#{pid}", self.tablet, f"平板块不该再按断点收 {pid} (交给实测)")

    def test_wide_touch_can_merge_into_one_row(self):
        """大宽度触屏 (iPad Pro 13 横屏 1376) / ≤1536 窄桌面: 允许把功能组并回信息行做成一行。

        宽桌面 (≥1537 且鼠标) 仍是「功能组独占一行」的既定设计 (行数只由断点定);
        触屏大宽度与 ≤1536 窄桌面上改成实测争取单行 —— 为此可以收掉几个次要读数,
        连收光都放不下才退回那条两行规则 (.tb-2row)。
        """
        css = _css_block(self.src, self.WIDE_MQ)
        self.assertIn("#toolbar .toolbar-right { flex: 0 0 auto; flex-wrap: nowrap; margin-left: auto;",
                      css, "默认并排: 功能组保持自然宽, 不被压扁")
        self.assertIn("#toolbar.tb-2row .toolbar-right { flex: 1 1 100%; margin-left: 0; "
                      "justify-content: flex-end; }", css, "退回两行时与桌面 1000~1919 同口径")
        # 11 寸 (1180) / 14 寸并成一行靠这段「非信息部分」挤紧约 140px: 间距/内边距/分隔线/搜索框/顶栏内边距/GitHub
        for rule in ("#toolbar { padding: 4px 8px; column-gap: 4px; }",
                     "#toolbar .info-group { column-gap: 4px; }",
                     "#toolbar .icon-btn { padding: 6px 7px; }",
                     "#toolbar .nav-btn { padding: 6px 7px; }",
                     "#toolbar .separator { display: none; }",
                     "#toolbar .github-link { display: none; }",
                     '#toolbar input[type="text"] { width: 100px; }'):
            self.assertIn(rule, css, f"11 寸一行少了这条紧凑规则: {rule}")
        self.assertNotIn("font-size: 12px", css, "这一轮不动字号 (你选的: 只收紧间距/内边距)")
        # GitHub 入口只在大宽度块与 ≤640 手机块里隐藏, 宽桌面断点不得被波及
        for band in ("@media (min-width: 1000px) and (max-width: 1919px)", "@media (min-width: 1920px)"):
            self.assertNotIn("github-link", _css_block(self.src, band), band)
        self.assertIn("#toolbar .github-link { display: none; }",
                      _css_block(self.src, "@media (max-width: 640px)"), "手机一直是隐藏的")
        # JS 与样式同一条查询 (同 isPhoneUi 的做法), 免得又出现「样式生效/判定不生效」的漂移
        wide_q = ("(min-width: 1025px) and (pointer: coarse), "
                  "(min-width: 1025px) and (max-width: 1536px)")
        wide = _extract_fn(self.src, "isWideTouchUi")
        self.assertIn(wide_q, wide)
        self.assertIn(self.WIDE_MQ + " {", self.src,
                      "样式块的查询串要与 isWideTouchUi 逐字一致")
        # 源序: 必须排在桌面 1000~1919 与平板块之后 (要靠后者覆盖它们), 在手机块之前
        self.assertLess(self.src.index("@media (min-width: 1000px) and (max-width: 1919px)"),
                        self.src.index(self.WIDE_MQ))
        self.assertLess(self.src.index(self.WIDE_MQ),
                        self.src.index("@media (max-width: 640px) {"))
        row = _extract_fn(self.src, "toolbarRowPlan")
        self.assertIn("rows: 1", row)
        self.assertIn("rows: 2", row, "单行收光也放不下要能退回两行")
        self.assertIn("|| []", row, "退回两行时字段全放回 (而不是继续收)")
        fit = _extract_fn(self.src, "fitInfoRow")
        self.assertIn("isWideTouchUi()", fit, "只有大宽度触屏/≤1536 窄桌面才争取单行")
        self.assertIn("toolbarRowPlan(", fit)
        self.assertIn("fnNaturalWidth(", fit, "功能组的自然宽: 与当前排几行无关, 不必先改类再量")
        self.assertIn("classList.toggle('tb-2row', wideTouch && twoRows)", fit,
                      "只在「宽触屏/窄桌面 + 两行」时加退回类")

    def test_narrow_desktop_shares_pad_layout_not_touch_sizing(self):
        """1025~1536 鼠标设备走 pad 布局, 但 38px 触控目标仍只在 (pointer: coarse)。"""
        self.assertIn(self.WIDE_MQ + " {", self.src)
        self.assertIn("(max-width: 1536px)", self.WIDE_MQ)
        coarse = _css_block(self.src, "@media (pointer: coarse)")
        self.assertIn("min-height: 38px", coarse, "加大触控目标仍只给触屏")
        # 宽度口径不得混进触控块 (否则鼠标窄屏也会被撑到 38px)
        self.assertNotIn("max-width", coarse)
        self.assertNotIn("min-width", coarse)
        self.assertNotIn("1536", coarse)

    def test_search_dropdown_contained(self):
        """长名称: 名称走省略号 (代码/徽章不被裁), 浮层宽度有上限且按位置限位不出屏。"""
        dd = _css_block(self.src, ".search-dropdown")
        self.assertIn("min-width: 300px", dd)
        self.assertIn("max-width: min(360px, calc(100vw - 24px))", dd)
        item = _css_block(self.src, ".search-dropdown .item")
        self.assertIn("display: flex", item)
        self.assertIn("gap: 6px", item)
        name = _css_block(self.src, ".search-dropdown .item .name")
        for rule in ("flex: 1 1 auto", "min-width: 0", "overflow: hidden",
                     "text-overflow: ellipsis", "white-space: nowrap"):
            self.assertIn(rule, name, rule)
        self.assertIn("flex: 0 0 auto", _css_block(self.src, ".search-dropdown .item .code"),
                      "代码是识别项, 不能被名称挤掉")
        render = _extract_fn(self.src, "renderDropdown")
        self.assertIn('<span class="name">', render, "名称要能单独省略号")
        self.assertIn("applyDropdownBox()", render)


@unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
class HomeToolbarBehaviorTest(unittest.TestCase):
    """抽 index.html 真源码执行判定函数 (抽不到即失败)。"""

    @classmethod
    def setUpClass(cls):
        cls.src = INDEX_HTML.read_text(encoding="utf-8")

    def _run(self, script, payload):
        proc = subprocess.run(["node", "-e", script, json.dumps(payload)],
                              capture_output=True, check=True)
        return json.loads(proc.stdout.decode("utf-8"))

    def test_is_tablet_ui(self):
        script = _extract_fn(self.src, "isTabletUi") + """
const cases = JSON.parse(process.argv[1]);
process.stdout.write(JSON.stringify(cases.map(c => {
  globalThis.window = c.noMM ? { innerWidth: c.w }
    : { innerWidth: c.w, matchMedia: () => ({ matches: !!c.coarse }) };
  return isTabletUi();
})));
"""
        out = self._run(script, [
            {"coarse": True, "w": 1366},    # 触屏平板: 即便够宽也算平板
            {"coarse": False, "w": 1440},   # 14 寸笔记本: ≤1536 走平板布局
            {"coarse": False, "w": 800},    # 窄窗口也算平板布局
            {"coarse": False, "w": 1536},   # 边界含在平板内
            {"coarse": False, "w": 1537},   # 边界外是桌面
            {"coarse": False, "w": 1920},   # 宽桌面
            {"coarse": False, "w": 1440, "noMM": True},  # 无 matchMedia 时靠宽度兜底
            {"coarse": False, "w": 1600, "noMM": True},  # >1536 无 matchMedia → 桌面
        ])
        self.assertEqual(out, [True, True, True, True, False, False, True, False])

    def test_is_phone_ui(self):
        """手机口径 = CSS 的 @media (max-width: 640px), JS 与样式必须同一条查询。"""
        script = _extract_fn(self.src, "isPhoneUi") + """
const cases = JSON.parse(process.argv[1]);
process.stdout.write(JSON.stringify(cases.map(c => {
  globalThis.window = c.noMM ? {} : { matchMedia: () => ({ matches: !!c.m }) };
  return isPhoneUi();
})));
"""
        out = self._run(script, [
            {"m": True},     # 命中 640px 查询
            {"m": False},    # 更宽的窗口 / 桌面
            {"m": False, "noMM": True},   # 无 matchMedia (老环境) → 不当作手机
        ])
        self.assertEqual(out, [True, False, False])
        # 同一条媒体查询出现在 CSS 断点里
        self.assertIn("@media (max-width: 640px)", self.src)
        self.assertIn("(max-width: 640px)", _extract_fn(self.src, "isPhoneUi"))

    def test_draw_entry_hidden_on_phone(self):
        """手机不提供画线入口 (窄屏点选精度不够), 且画线模式没有别的入口。"""
        narrow = _css_block(self.src, "@media (max-width: 640px)")
        self.assertIn("#toolbar #btn-draw { display: none; }", narrow)
        self.assertNotIn("draw.enabled = true", _extract_fn(self.src, "buildConfig"))
        # toggleDrawMode 只由按钮触发, 无快捷键
        self.assertIn('id="btn-draw"', self.src)
        self.assertIn('onclick="toggleDrawMode()"', self.src)

    def test_intraday_panel_labels_use_shared_path(self):
        """分时 VOL/MACD 标签与其他周期同一条绘制路径 + 同一坐标口径 (回归点)。"""
        intra = _extract_fn(self.src, "renderIntraday")
        self.assertIn("redrawDrawings(igraphics)", intra, "交给 overlay 层统一画")
        self.assertIn("spanPx(g.left, iCw, false) + 6", intra, "x 口径与其他周期一致")
        self.assertIn("spanPx(g.top, iCh, false) + 15", intra, "y 口径与其他周期一致")
        self.assertIn("bold 11px monospace", intra)
        self.assertNotIn("type: 'text', left: 10", intra, "旧的 ECharts graphic 写死位置已删除")
        self.assertNotIn("setOption({ graphic: igraphics })", self.src)
        # 其他周期的面板标签仍是同一套 (grid.left + 6 / grid.top + 15)
        chart = _extract_fn(self.src, "updateChart")
        self.assertIn("x: gridLeft + 6, y: gridTop + 15", chart)
        # 无画线上下文时 (分时) 也要画标签, 且不能把日线图例带上分时
        now = _extract_fn(self.src, "_renderDrawingsNow")
        self.assertIn("if (!dctx) { paintLabels(c2, STATE.draw._labels);", now)
        self.assertLess(now.index("paintLabels(c2, STATE.draw._labels)"),
                        now.index("paintLegend("), "图例仍只在有画线上下文时画")

    def test_phone_history_bar_hidden_until_search_focus(self):
        """手机: 搜索记录默认不占位, 聚焦搜索框才展开。"""
        body = _extract_fn(self.src, "renderHistoryTags")
        self.assertIn("isPhoneUi()", body)
        self.assertIn("STATE._histFocus", body)
        wire = _extract_fn(self.src, "wireHistoryBarFocus")
        self.assertIn("'focus'", wire)
        self.assertIn("'blur'", wire)
        self.assertIn("isPhoneUi()", wire)
        self.assertIn("setTimeout", wire, "失焦要留宽限, 免得点标签时先收起")
        self.assertIn("wireHistoryBarFocus();", self.src)

    def test_phone_shows_ohlc_in_toolbar(self):
        """手机顶栏要显示 开/高/低 (900px 那条为宽屏防跳行摘掉的字段, 手机放回来)。"""
        narrow = _css_block(self.src, "@media (max-width: 640px)")
        self.assertIn("#toolbar .oh { display: inline-block; }", narrow)
        self.assertIn("#toolbar .oh, #toolbar #info-time", _css_block(self.src, "@media (max-width: 900px)"),
                      "宽屏那条隐藏规则保持不变")

    def test_phone_hides_github_entry(self):
        """手机不显示 GitHub 入口。"""
        narrow = _css_block(self.src, "@media (max-width: 640px)")
        self.assertIn("#toolbar .github-link { display: none; }", narrow)
        self.assertIn('class="github-link"', self.src, "桌面仍有该入口")

    def test_toolbar_readouts_split_label_and_value(self):
        """顶部栏读数: 属性名保持次要灰, 数值用强对比文本 (以前名称+数值同一个颜色)。
        时钟本身仍是强对比文本。"""
        self.assertIn("var(--strong-text)", _css_block(self.src, "#info-time"))
        self.assertIn("color: var(--text-secondary)", _css_block(self.src, "#toolbar .info-lbl"))
        self.assertIn("#toolbar .info-val { color: var(--strong-text); }", self.src)
        fn = _extract_fn(self.src, "setReadout")
        self.assertIn("info-lbl", fn)
        self.assertIn("info-val", fn)
        self.assertNotIn("innerHTML", fn, "值来自行情, 用 createElement/textContent 更稳")
        for call in ("setReadout(turnoverEl, '换手'", "setReadout(sharesEl, '份额'",
                     "setReadout(sharesEl, '流通'", "setReadout(amountEl, '额'",
                     "setReadout(el, '质押'"):
            self.assertIn(call, self.src, call)
        self.assertIn("setReadout(document.getElementById('info-premium'), `溢价", self.src)
        # 三个 span 的颜色交给子元素; OHLC 不动
        for pid in ("info-pledge", "info-shares", "info-amount"):
            i = self.src.index(f'id="{pid}"')
            tag = self.src[self.src.rindex("<span", 0, i):self.src.index(">", i)]
            self.assertNotIn("color:", tag, f"{pid} 的颜色应由 .info-lbl/.info-val 决定")
        for pid in ("info-open", "info-high", "info-low"):
            i = self.src.index(f'id="{pid}"')
            tag = self.src[self.src.rindex("<span", 0, i):self.src.index(">", i)]
            self.assertIn('class="oh"', tag, f"{pid} (OHLC) 不应被改动")

    def test_chip_summary_labels_muted_values_strong(self):
        """筹码峰: 左列标签/标题走次要灰, 右侧数值 (90%/70% 等无色的) 走强对比文本。"""
        chart = _extract_fn(self.src, "updateChart")
        chip = chart[chart.index("if (chipOn) {"):]
        chip = chip[:chip.index("loadDrawings()")]
        self.assertEqual(chip.count("fill: chipColors.muted"), 2, "标题 + 标签两处走 muted")
        self.assertIn("chipColors[row.color] || chipColors.text", chip,
                      "数值: 有语义色用语义色, 没有的 (90%/70%) 用强对比文本")
        self.assertNotIn("fill: chipColors.text,", chip, "标签不该再用强对比文本")

    def test_phone_tooltip_confined_and_wrapped(self):
        """手机提示框: 贴屏内 + 限宽换行 + 小一号字; 日K 与分时两个都要。"""
        chart = _extract_fn(self.src, "updateChart")
        self.assertIn("const phoneTip = isPhoneUi();", chart)
        self.assertIn("confine: true, position: placeBarTooltip", chart)
        self.assertIn("calc(100vw - 22px)", _css_block(self.src, ".trade-axis-tooltip"))
        self.assertIn("const tipFontSize = phoneTip ? 11 : 12", chart)
        self.assertIn("fontSize: tipFontSize", chart)
        intra = _extract_fn(self.src, "renderIntraday")
        self.assertIn("confine: true, position: placeBarTooltip", intra)
        self.assertIn("max-width: calc(100% - 12px)", intra)
        self.assertIn("fontSize: isPhoneUi() ? 11 : 12", intra)

    def test_shared_readout_precision_and_units(self):
        out = self._run(READOUTS + """
const {compact, value, price, change, macd, period} = BarReadouts;
process.stdout.write(JSON.stringify([
  [0,1234,200000,16820000,215000000,2e12,null,NaN].map(compact),
  [0,12.34,1.072,5432.106].map(price),
  [macd(-.00000016),macd(.01500041,.01500049),macd(.01500049,.01500041),
   macd(0),macd(null),macd(-.001)],
  [value('atr20',0),value('atr14',undefined),value('bias6',-.00001),value('premium',2.54)],
  [change(12.86,12.64),change(1,0),change(1,null),change(99.999,100),change(90,100)],
  ['1d','1w','1M','30m','intraday'].map(period)
]));
""", [])
        self.assertEqual(out[0], ['0','1,234','20万','1,682万','2.15亿','2万亿','—','—'])
        self.assertEqual(out[1], ['0.00','12.34','1.072','5,432.106'])
        self.assertEqual(out[2], ['-0.00000016','0.01500041','0.01500049','0.000','—','-0.001'])
        self.assertEqual(out[3], ['0.000','—','0.00%','+2.54%'])
        self.assertEqual(out[4], ['+1.74%','','','0.00%','-10.00%'])
        self.assertEqual(out[5], ['日线','周线','月线','30分钟','分时'])

    def test_kline_tooltip_groups_fields_and_uses_hovered_bar(self):
        """实际 formatter 读取悬停柱。主图与副图独立，手机在完整字段间换行。"""
        self.assertIn('white-space: nowrap', _css_block(self.src, '.trade-tip-field'))
        script = (READOUTS + _extract_fn(self.src, "barTooltip") + _extract_fn(self.src, "fmtVolume")
                  + _extract_formatter(_extract_fn(self.src, "updateChart"))) + """
const C = () => new Proxy({}, { get: () => '#111' });
const STATE = { hoveredGrid: 0, period:'1d', maPeriods: [5, 10, 20] };
const panels = ['atr', 'bias', 'rsi', 'wr', 'cci', 'dmi', 'obv'];
const indicatorStartGi = 2, hasVolume = true;
const first = {date: '2026-12-14', open: 10.2, high: 10.65, low: 10.1, close: 10.5,
  atr14: 0.382, atr20: 0.415, rsi6: 61.2, rsi12: 55, rsi24: 50.1,
  bias6: 1.23, bias12: -3.4, bias24: null, amount: 1.1e8, volume: 1234};
const klines = [first, {...first, atr14: 0, atr20: null},
  {...first, atr14: Infinity, atr20: NaN}, {...first, atr20: 0.999}];
const ANNUAL_MA_PERIOD = 250;
const maColors = [], isRepeatedAnnualMa = () => false;
const effectiveMaBoll = () => ({ ma: [[10.32], [10.21], [10.05]], annualMa: [null] });
const escHtml = String, haltLabel = () => '', tradeTipsHtml = () => '', tradeGroups = new Map();
const drawingCrossTooltipHtml = () => '';
let showAtr = true, tipFontSize = 12;
const document = {getElementById: id => ({checked: id === 'tip-atr' ? showAtr : id === 'tip-rsi'})};
const output = JSON.parse(process.argv[1]).map(([index, grid, enabled, phone]) => {
  STATE.hoveredGrid = grid;
  showAtr = enabled;
  tipFontSize = phone ? 11 : 12;
  return formatter([{dataIndex: index}]).replace(/<\\/span>/g, '|').replace(/<[^>]+>/g, '');
});
process.stdout.write(JSON.stringify(output));
"""
        out = self._run(script, [[0, 0, True, False], [0, 0, True, True], [1, 0, True], [2, 0, True],
                                 [0, 0, False], [0, 2, False], [0, 3], [0, 4], [4, 0, True]])
        self.assertEqual(out[0], out[1])
        self.assertIn("2026-12-14日线开 10.20|高 10.65|量 1,234|收 10.50|低 10.10|额 1.1亿|", out[0])
        self.assertNotIn("%", out[0])
        self.assertIn("MA5 10.32|MA10 10.21|MA20 10.05|MA250 —", out[0])
        self.assertIn("RSI6 61.2|RSI12 55.0|RSI24 50.1|ATR14 0.382|ATR20 0.415", out[0])
        self.assertIn("ATR14 0.000|ATR20 —", out[2])
        self.assertIn("ATR14 —|ATR20 —", out[3])
        self.assertNotIn("ATR", out[4])
        self.assertIn("ATR14 0.382", out[5])
        self.assertNotIn("ATR20", out[5])
        self.assertIn("BIAS6 1.23%|BIAS12 -3.40%|BIAS24 —", out[6])
        self.assertIn("RSI6 61.2|RSI12 55.0|RSI24 50.1", out[7])
        self.assertEqual(out[8], "")

    def test_intraday_tooltip_switches_by_panel(self):
        """分时提示框按悬停面板切换, 文案与日K 对应面板分支同口径。

        回归点: 分时的 tooltip formatter 不读 STATE.hoveredGrid, 于是悬停成交量 /
        MACD / KDJ / RSI / ATR 面板看到的提示框和悬停 K 线一模一样; 日K 那边是分面板的。
        """
        intra = _extract_fn(self.src, "renderIntraday")
        chart = _extract_fn(self.src, "updateChart")
        # 日K 从成交量分支往后切，确保副图走独立的单面板读数。
        chart_panels = chart[chart.index("// Volume (only if enabled)"):]
        self.assertIn("const pi = STATE.hoveredGrid - (showVolume ? 2 : 1);", intra,
                      "面板下标基准与画面板名标签同源 (showVolume ? 2 : 1)")
        self.assertIn("const panel = pi >= 0 && pi < subList.length ? subList[pi] : null;", intra,
                      "面板名直接取建图顺序的 subList, 不另建映射")
        self.assertIn("if (showVolume && STATE.hoveredGrid === 1)", intra, "成交量面板")

        # 面板分支必须提前 return, 不能拼在 K 线全套后面
        branches = intra[intra.index("const panelCard = "):
                         intra.index("const prevBar = intradayBarAtOrBefore(slot - 1);")]
        self.assertEqual(branches.count("return panelCard("), 5,
                         "成交量 + MACD/KDJ/RSI/ATR 五个面板分支")
        self.assertNotIn("tip-", branches,
                         "面板分支只看面板本身 (由 chk-* 决定画不画), 不受 K 线 extras 复选框影响")
        self.assertIn("return tip.card(b.time, 'intraday'", intra, "主图与未命中时兜底")

        # 两条路径用同一套文案，ATR 副图仍只读 14。
        for frag in ("tip.volumePanel()", "tip.macd()", "tip.kdj()", "tip.rsi()", "tip.atr()"):
            self.assertIn(frag, branches, f"分时面板分支缺少「{frag}」")
            self.assertIn(frag, chart_panels,
                          f"日K 的面板分支缺少「{frag}」(两处口径必须一致)")

    def test_intraday_tooltip_panel_output(self):
        """跑真 formatter: 悬停哪个面板就只出哪个面板的数据。

        上面那条是源码结构断言; 这条把内联 formatter 抽出来在 node 里按不同
        STATE.hoveredGrid 实跑, 覆盖 showVolume 开关导致的面板下标平移, 以及
        K 线面板/指针在图外时的兜底。
        """
        script = READOUTS + _extract_fn(self.src, "barTooltip") + _extract_formatter(_extract_fn(self.src, "renderIntraday")) + """
const escHtml = String;
const C = () => new Proxy({}, { get: () => '#000000' });
const STATE = { hoveredGrid: 0, intradayData: { bars: [] } };
const BAR = { time: '09:31', open: 10, high: 10.5, low: 9.9, close: 10.4,
              volume: 12345, amount: 1.5e8, avg_price: 10.21,
              vol_ma5: 10000, vol_ma10: 20000, vol_ma20: 30000,
              macd_dif: 0.012, macd_dea: 0.008, macd_hist: 0.004,
              kdj_k: 45.2, kdj_d: 52.1, kdj_j: 31.4,
              rsi6: 61.2, rsi12: 55.0, rsi24: 50.1, atr14: 0.123, atr20: 0.415 };
const tradeGroups = new Map(), tradeTipsHtml = () => '';
// 固定窗口下 formatter 按**槽位**从 STATE.intradayData 取 bar (未启用固定窗口时
// 槽位即下标, 这里就是那条老口径); 未启用的情形另见 test_intraday_window_js.py
function intradayBarAt(slot) {
  if (slot == null) return null;
  return (STATE.intradayData.bars || [])[slot] || null;
}
function intradayBarAtOrBefore(slot) {
  return intradayBarAt(slot);
}
function fmtVolume(v) {
  if (v == null) return '';
  const a = Math.abs(v);
  if (a >= 1e8) return (v / 1e8).toFixed(1) + '亿';
  if (a >= 1e4) return (v / 1e4).toFixed(0) + '万';
  return v.toFixed(0);
}
function haltLabel() { return ''; }
let extras = false;
const document = { getElementById: () => ({ checked: extras }) };
// formatter 从闭包里取这几个量, 所以必须声明在外层, 逐例改写。
// showMacd 与 macd 面板同源 (真页面上都由 chk-macd 决定), 别拆成两个开关。
let showVolume = true, showMacd = true, subList = [];
const avgLabel = '均价';
const cases = JSON.parse(process.argv[1]);
process.stdout.write(JSON.stringify(cases.map(c => {
  showVolume = c.vol;
  showMacd = c.macd;
  subList = [c.macd && 'macd', c.kdj && 'kdj', c.rsi && 'rsi', c.atr && 'atr'].filter(Boolean);
  STATE.hoveredGrid = c.g;
  extras = !!c.extras;
  STATE.intradayData.bars = c.nobar ? [] : [BAR, null, {...BAR, time: '09:33', atr20: null}];
  return formatter([{ dataIndex: c.slot || 0 }]).replace(/<\\/span>/g, '|').replace(/<[^>]+>/g, '');
})));
"""
        allPanels = {"vol": True, "macd": True, "kdj": True, "rsi": True, "atr": True}
        out = self._run(script, [
            dict(allPanels, g=0),          # K 线面板: 全套
            dict(allPanels, g=1),          # 成交量面板
            dict(allPanels, g=2),          # MACD
            dict(allPanels, g=3),          # KDJ
            dict(allPanels, g=4),          # RSI
            dict(allPanels, g=5),          # ATR
            dict(allPanels, g=6),          # 超出面板范围: 回到 K 线全套
            dict(allPanels, g=-1),         # 指针不在任何面板上
            dict(allPanels, vol=False, g=1),   # 关掉成交量后, 下标整体前移一位
            dict(allPanels, g=1, nobar=True),  # 数据还没到
            dict(allPanels, g=0, extras=True, atr=False),
            dict(allPanels, g=0, extras=True, slot=1),
            dict(allPanels, g=0, extras=True, slot=2),
        ])

        self.assertIn("开 10.00", out[0])
        self.assertIn("收 10.40", out[0])
        self.assertIn("均价 10.21", out[0], "K 线面板要报分时均线 (均价) 读数")
        self.assertNotIn("成交量", out[0], "K 线面板不该出现成交量面板的专属行")
        self.assertNotIn("均价", out[1], "成交量面板只报成交量/成交额")

        self.assertEqual(out[1], "09:31分时成交量 1.23万|成交额 1.5亿|VOL MA5 1万|VOL MA10 2万|VOL MA20 3万|")
        self.assertNotIn("开", out[1], "成交量面板只报成交量/成交额")

        self.assertEqual(out[2], "09:31分时DIF 0.012|DEA 0.008|柱 0.004|")
        self.assertEqual(out[3], "09:31分时K 45.20|D 52.10|J 31.40|")
        self.assertEqual(out[4], "09:31分时RSI6 61.2|RSI12 55.0|RSI24 50.1|")
        self.assertEqual(out[5], "09:31分时ATR14 0.123|")

        for i, name in ((6, "超出面板范围"), (7, "指针不在面板上")):
            self.assertIn("开 10.00", out[i], f"{name} → 兜底回 K 线全套")
        self.assertEqual(out[8], out[2],
                         "关掉成交量面板后, 第一个指标面板就是 grid 1")
        self.assertEqual(out[9], "", "没有 bar 时返回空串")
        self.assertNotIn("ATR", out[0])
        self.assertIn("ATR14 0.123|ATR20 0.415", out[10])
        self.assertIn("RSI6 61.2|RSI12 55.0|RSI24 50.1", out[10])
        self.assertEqual(out[11], "", "分时空槽不出提示框")
        self.assertIn("ATR14 0.123|ATR20 —", out[12])

    def test_chip_band_geometry(self):
        """手机筹码带按「可用宽度」取像素, 没地方时返回 null 不画。

        回归点: 手机上左侧让位是绝对 px (展开侧栏 234px), 带宽若按整屏百分比给,
        360px 屏上 234 + 0.35*360 正好相等 → K 线网格被挤成 0 宽。"""
        fn = _extract_fn(self.src, "chipBandFor")
        self.assertIn("isPhoneUi()", fn)
        self.assertIn("CHIP_MIN_BAND_PX", fn)
        script = (_extract_fn(self.src, "isPhoneUi") + "\n"
                  + _extract_fn(self.src, "spanPx") + "\n"
                  + "const CHIP_MIN_BAND_PX = 80, CHIP_MAX_BAND_PX = 140;\n"
                  + fn + """
const cases = JSON.parse(process.argv[1]);
process.stdout.write(JSON.stringify(cases.map(c => {
  globalThis.window = { innerWidth: c.vw, matchMedia: q => ({ matches: q.indexOf('640px') >= 0 ? !!c.phone : false }) };
  return chipBandFor(c.w, c.gl);
})));
""")
        out = self._run(script, [
            {"phone": False, "vw": 1440, "w": 1440, "gl": "288px"},   # 桌面: 历史取值逐字不变
            {"phone": True, "vw": 390, "w": 390, "gl": "8%"},          # 手机 + 侧栏折叠: 地方够
            {"phone": True, "vw": 360, "w": 360, "gl": "234px"},       # 手机 + 侧栏展开: 没地方
            {"phone": True, "vw": 390, "w": 390, "gl": "234px"},       # 390px + 展开: 地方仍不够
        ])
        self.assertEqual(out[0], {"klineRight": "17%", "bandLeft": "83%", "bandRight": "3%"},
                         "桌面/平板几何不得漂移")
        self.assertTrue(out[1] and out[1]["klineRight"].endswith("px"), "手机带宽按像素给")
        bandW = int(out[1]["klineRight"][:-2]) - 6
        self.assertGreaterEqual(bandW, 80)
        self.assertLessEqual(bandW, 140)
        self.assertEqual(int(out[1]["bandLeft"][:-2]), 390 - bandW - 2, "带左缘 = 宽 - 带宽 - 右边距")
        self.assertIsNone(out[2], "没地方 → 本次不画筹码带 (否则 K 线归零)")
        self.assertIsNone(out[3], "390px + 侧栏展开同样没地方: 宁可不画带, 也不把 K 线挤没"
                                  " (折叠侧栏 / 关掉筹码后自动恢复, 见 out[1])")
        # 调用方: 「画不了」并进 chipOn, 几何传下去; 摘要列单位无关
        chart = _extract_fn(self.src, "updateChart")
        self.assertIn("chipBandFor(chart.getWidth(), panelGridLeft())", chart)
        self.assertIn("&& !!chipBand;", chart, "没地方时 chipOn 必须为假")
        self.assertIn("calcGridLayout(panels, chipOn, chipBand)", chart)
        self.assertIn("chipOn && chipBand ? chipBand.klineRight : '2%'",
                      _extract_fn(self.src, "calcGridLayout"))
        self.assertNotIn("left: '83%', right: '3%'", self.src, "几何不再写死")
        self.assertIn("spanPx(cband.bandLeft, cw, false) + cw * 0.005", chart)
        self.assertIn("spanPx(cband.bandRight, cw, true) - cw * 0.002", chart)

    def test_phone_indicator_sheet_wrappers_transparent_on_desktop(self):
        """包装层在桌面必须对布局透明 (display:contents) → 桌面 DOM 只深一层, 视觉与顺序不变。"""
        self.assertIn("#ind-body, #adj-slot, #adj-group { display: contents; }", self.src)
        self.assertIn("#btn-ind-sheet, #btn-ind-sheet-done { display: none; }", self.src)
        bar = self.src[self.src.index('id="indicator-bar"'):self.src.index('id="btn-ind-more"')]
        for anchor in ('id="ind-body"', 'id="btn-ind-sheet"', 'id="adj-slot"', 'id="adj-group"'):
            self.assertIn(anchor, bar, anchor)
        # 复权那一对仍夹在风控线与 BOLL 之间 (桌面顺序不变)
        self.assertLess(bar.index('id="lbl-risk"'), bar.index('id="adj-group"'))
        self.assertLess(bar.index('id="adj-group"'), bar.index('id="chk-boll"'))

    def test_phone_indicator_bar_no_horizontal_scroll(self):
        """手机指标栏不再横向滑动: 一行只剩「面板」+ 复权, 其余进下拉浮层。"""
        narrow = _css_block(self.src, "@media (max-width: 640px)")
        self.assertNotIn("overflow-x: auto", narrow, "手机指标栏不能再靠右滑")
        self.assertIn("#indicator-bar.sheet-open #ind-body { display: flex; }", narrow)
        self.assertIn("position: absolute", narrow, "浮层悬浮在图表上, 不推挤图表高度")
        self.assertIn("max-height: 58vh", narrow)
        self.assertIn("z-index: 30", narrow)
        self.assertIn("#btn-ind-more { display: none; }", narrow, "手机用浮层滚动替代「更多」两级折叠")
        self.assertIn("#indicator-bar .extra-ind { display: inline-flex; }", narrow)
        self.assertIn("#indicator-bar label { white-space: nowrap; flex-shrink: 0; }", narrow)

    def test_phone_indicator_sheet_interactions(self):
        """开合/关闭三个入口/分组标题/复权挪位/计数标签 接线完整。"""
        self.assertIn('onclick="toggleIndSheet()"', self.src)
        self.assertIn('aria-expanded="false"', self.src)
        self.assertIn('aria-controls="ind-body"', self.src)
        self.assertIn('onclick="closeIndSheet()"', self.src)
        wire = _extract_fn(self.src, "wireIndSheet")
        self.assertIn("bar.contains(e.target)", wire, "点浮层外才收起")
        self.assertIn("'Escape'", wire)
        groups = _extract_fn(self.src, "syncIndSheetGroups")
        self.assertIn("副图指标", groups)
        self.assertIn("高级", groups)
        self.assertIn("cur.remove()", groups, "切回桌面要移除段标题")
        apply = _extract_fn(self.src, "applyIndSheet")
        self.assertIn("bar.appendChild(group)", apply,
                      "手机: 复权挪到栏内必须用 appendChild")
        self.assertNotIn("insertBefore", apply,
                         "禁止「参照物」插入: 参照物不属于该父节点就抛 NotFoundError, "
                         "而本函数被点面板/勾选/切周期/启动调用, 抛出去会连带打断这些流程")
        self.assertIn("try {", apply, "DOM 操作要吞异常, 不能外溢打断调用方")
        self.assertIn("slot.appendChild(group)", apply, "桌面: 复权归位 (无锚点依赖)")
        self.assertIn("closeIndSheet();", apply, "切回桌面时浮层要收起")
        self.assertIn("getIndicatorPanels().length", apply)
        # 触发按钮 / 周期切换 / 启动 三处都要刷新
        self.assertIn("applyIndSheet()", _extract_fn(self.src, "onConfigChange"))
        self.assertIn("applyIndSheet()", _extract_fn(self.src, "applyPeriodUI"))
        self.assertIn("applyIndSheet();", self.src)

    def test_ind_sheet_label(self):
        """触发按钮文案: 已开副图个数 (不展开也知道状态)。"""
        script = _extract_fn(self.src, "indSheetLabel") + """
const ns = JSON.parse(process.argv[1]);
process.stdout.write(JSON.stringify(ns.map(n => indSheetLabel(n))));
"""
        out = self._run(script, [0, 3, 12])
        self.assertEqual(out, ["面板 ▾", "面板 3 ▾", "面板 12 ▾"])
        self.assertEqual(self._run(script, ["x"])[0], "面板 ▾", "脏值按 0 处理")

    def test_apply_ind_sheet_survives_hostile_dom(self):
        """回归: 用最小假 DOM 跑真源码 applyIndSheet, 复现线上那次 NotFoundError。

        现场: 手机上点「面板」报 NotFoundError(参照物不是该父节点的子节点), 面板打不开且
        切周期/勾选也一起断。这里构造「#ind-body 不在 #indicator-bar 之下」的宿主环境
        (假 DOM 的 insertBefore 对越界参照物显式抛错), 断言:
          ① 不抛异常  ② 复权仍被挪进栏内  ③ 计数标签照写。
        """
        helper = """
// ── 最小假 DOM: insertBefore 严格校验参照物归属, 越界即抛 NotFoundError ──
class FakeNode {
  constructor(tag) { this.tagName = tag; this.children = []; this.parentNode = null;
    this.textContent = ''; this.title = ''; this.className = ''; this.setAttribute = (k, v) => { this[k] = v; }; }
  get firstChild() { return this.children[0] || null; }
  contains(n) { return n === this || this.children.some(c => c.contains(n)); }
  appendChild(n) { if (n.parentNode) n.parentNode.removeChild(n); n.parentNode = this; this.children.push(n); return n; }
  removeChild(n) { this.children = this.children.filter(c => c !== n); n.parentNode = null; return n; }
  insertBefore(n, ref) {
    if (ref.parentNode !== this) {
      const e = new Error("Failed to execute 'insertBefore' on 'Node'");
      e.name = 'NotFoundError';
      throw e;
    }
    const i = this.children.indexOf(ref);
    this.children.splice(i, 0, n);
    n.parentNode = this;
    return n;
  }
}
const ids = {};
const mk = (id) => { const n = new FakeNode('div'); n.id = id; ids[id] = n; return n; };
// 真实结构: bar 里只有触发按钮; #ind-body 被放在了别处 (宿主环境异常时就是这样)
const bar = mk('indicator-bar'), btn = mk('btn-ind-sheet');
const slot = mk('adj-slot'), group = mk('adj-group'), orphanBody = mk('ind-body');
bar.appendChild(btn);
slot.appendChild(group);
const outside = new FakeNode('div');
outside.appendChild(orphanBody);
// 段标题要插在 MACD 的 label 与 lbl-info 之前 → 它们在 #ind-body 里
const body = orphanBody;
const macdLabel = new FakeNode('label'), infoLabel = new FakeNode('label');
macdLabel.appendChild(mk('chk-macd'));
infoLabel.appendChild(mk('lbl-info'));
body.appendChild(macdLabel);
body.appendChild(infoLabel);
// closest('label') 支持: 段标题插入锚点要用 (真代码路径, 不桩掉)
FakeNode.prototype.closest = function (sel) {
  let n = this;
  while (n) { if (sel === 'label' && n.tagName === 'label') return n; n = n.parentNode; }
  return null;
};
globalThis.document = {
  getElementById: (id) => ids[id] || null,
  createElement: (tag) => new FakeNode(tag),
  querySelectorAll: () => [],
};
globalThis.isPhoneUi = () => true;
globalThis.getIndicatorPanels = () => ['macd', 'kdj', 'atr'];
globalThis.closeIndSheet = () => { globalThis._closed = true; };
// 注意: 这里不桩 syncIndSheetGroups —— 跑真实现, 覆盖线上失败路径的相邻代码
"""
        script = (_extract_fn(self.src, "indSheetLabel") + "\n"
                  + _extract_fn(self.src, "syncIndSheetGroups") + "\n"
                  + _extract_fn(self.src, "applyIndSheet") + "\n"
                  + helper + """
let thrown = null;
try { applyIndSheet(); } catch (e) { thrown = e.name + ': ' + e.message; }
process.stdout.write(JSON.stringify({
  thrown,
  groupParent: group.parentNode && group.parentNode.id,
  barChildren: bar.children.map(c => c.id),
  btnText: btn.textContent,
  groupHeaders: body.children.filter(c => c.className === 'ind-group').map(c => c.textContent),
}));
""")
        out = self._run(script, {})
        self.assertIsNone(out["thrown"], f"applyIndSheet 不应把异常抛给调用方: {out['thrown']}")
        self.assertEqual(out["groupParent"], "indicator-bar", "复权仍要被挪进栏内")
        self.assertIn("adj-group", out["barChildren"])
        self.assertEqual(out["btnText"], "面板 3 ▾")
        # 真 syncIndSheetGroups 也跑过了: 两个段标题就地插在各自锚点前, 不抛异常
        self.assertEqual(out["groupHeaders"], ["副图指标", "高级"])

    def test_put_segs_backing_and_guard(self):
        """图例底衬必须盖住省略号; 网格被挤到没有宽度时不画 (否则负宽底衬 + 文字外溢)。"""
        segs = _extract_arrow(self.src, "putSegs")
        self.assertIn("const tail = truncated ? ' …' : '';", segs)
        self.assertIn("widthOf(drawn) + 10", segs, "底衬宽度要算上省略号")
        self.assertIn("if (!(maxW > 0)) return;", segs, "无宽度直接不画")
        script = """
const calls = [];
const c2 = {
  measureText: (t) => ({ width: String(t).length * 7 }),
  fillRect: (x, y, w, h) => calls.push({ op: 'rect', x, y, w, h }),
  fillText: (t, x, y) => calls.push({ op: 'text', t, x, y }),
  set fillStyle(v) {}, set globalAlpha(v) {}, get fillStyle() { return '#000'; },
};
const C = () => ({ bg: '#fff', text: '#000' });
const SEG_GAP = '  ';
const hoverBoxes = [];
""" + segs + """
const grid = JSON.parse(process.argv[1]);
STATE = { _gridRects: grid };
putSegs(0, [{ text: 'MA5 11.1', fill: '#111111' }, { text: 'MA10 11.2', fill: '#222222' }], 31);
const rects = calls.filter(c => c.op === 'rect');
const texts = calls.filter(c => c.op === 'text');
const lastText = texts[texts.length - 1];
const rect = rects[0];
process.stdout.write(JSON.stringify({
  rect, texts: texts.length,
  coversEllipsis: rect ? (rect.x + rect.w) >= (lastText.x + 7 * lastText.t.length) : null,
}));
"""
        # 窄网格: 两段放不下 → 丢第二段 + 省略号, 底衬仍要盖住省略号
        out = self._run(script, [{"top": 0, "bottom": 300, "left": 0, "right": 100}])
        self.assertEqual(out["texts"], 2, "一段文字 + 一个省略号")
        self.assertTrue(out["coversEllipsis"], "省略号必须落在底衬内")
        # 宽度为 0 (maxW = -14): 一律不画
        out0 = self._run(script, [{"top": 0, "bottom": 300, "left": 200, "right": 206}])
        self.assertEqual(out0["texts"], 0, "无宽度时不画文字")
        self.assertNotIn("rect", out0, "无宽度时连底衬都不画")

    def test_info_row_budget(self):
        """信息行这一行能用多少宽度 (纯函数): 顶栏内宽 − 内边距 − 同行其它项及间距。"""
        script = _extract_fn(self.src, "infoRowBudget") + """
const cases = JSON.parse(process.argv[1]);
process.stdout.write(JSON.stringify(cases.map(c => infoRowBudget(c.innerW, c.pad, c.sibs, c.gap))));
"""
        out = self._run(script, [
            {"innerW": 768, "pad": 24, "sibs": [], "gap": 6},          # 信息行独占一行 (自己换行时)
            {"innerW": 768, "pad": 24, "sibs": [32], "gap": 6},        # 同行只有 GitHub 入口
            {"innerW": 1024, "pad": 24, "sibs": [32], "gap": 6},
            {"innerW": 1920, "pad": 24, "sibs": [32, 606], "gap": 6},  # ≥1920: 功能组也在同一行
            {"innerW": 390, "pad": 20, "sibs": [], "gap": 6},          # ≤640 GitHub 入口已隐藏
        ])
        self.assertEqual(out[0], 744)
        self.assertEqual(out[1], 706)
        self.assertEqual(out[2], 962)
        self.assertEqual(out[3], 1246, "1920 - 24 内边距 - (32+606) 同行两项 - 2*6 间距")
        self.assertEqual(out[4], 370)

    def test_toolbar_row_plan(self):
        """顶栏排几行 (抽真源码跑): 大宽度触屏先争取单行, 收尽量少的次要读数; 收光还不行才两行。

        信息行权重同 test_info_drop_plan (全显示 need = 854 + 11*6 = 920), 功能组自然宽取 680。
        """
        m = re.search(r"const INFO_DROP_ORDER = (\[[^\]]*\]);", self.src)
        slack = re.search(r"const INFO_FIT_SLACK = ([0-9.]+);", self.src)
        self.assertIsNotNone(m, "index.html 中找不到 INFO_DROP_ORDER")
        self.assertIsNotNone(slack, "index.html 中找不到 INFO_FIT_SLACK")
        order = json.loads(m.group(1).replace("'", '"'))
        script = ("const INFO_DROP_ORDER = " + m.group(1) + ";\n"
                  + "const INFO_FIT_SLACK = " + slack.group(1) + ";\n"
                  + _extract_fn(self.src, "infoRowBudget") + "\n"
                  + _extract_fn(self.src, "infoDropPlan") + "\n"
                  + _extract_fn(self.src, "toolbarRowPlan") + """
const cases = JSON.parse(process.argv[1]);
process.stdout.write(JSON.stringify(cases.map(c => toolbarRowPlan(c.items, c.innerW, c.pad, c.gap, c.githubW, c.fnW))));
""")
        items = [{"id": i, "w": w, "on": True} for i, w in
                 [("info-sym", 150), ("info-holding", 50), ("info-price", 48), ("info-change", 68),
                  ("info-open", 53), ("info-high", 53), ("info-low", 53), ("info-pledge", 66),
                  ("info-shares", 98), ("info-amount", 69), ("info-premium", 66), ("info-turnover", 80)]]

        def case(innerW, fnW=680):
            return {"items": items, "innerW": innerW, "pad": 24, "gap": 6, "githubW": 32, "fnW": fnW}

        cases = [
            case(1920),          # 很宽: 一行就够, 一个都不收
            case(1376),          # iPad Pro 13 横屏: 收到只剩 换手 才刚好并排
            case(1300),          # 更窄: 连 换手 也要收 (行情字段永不收)
            case(1025),          # 一行收光也放不下 → 退回两行, 两行够住 → 字段全放回
            case(1376, 0),       # 功能组量不到 (0) → 预算更宽松, 一个都不用收
            case(1032, 680),     # 竖屏 1032: 同样退回两行
        ]
        out = self._run(script, cases)
        self.assertEqual(out[0], {"rows": 1, "plan": []}, "1920 一行就够")
        self.assertEqual(out[1], {"rows": 1, "plan": ["info-pledge", "info-shares",
                                                      "info-amount", "info-premium"]},
                         "1376: 单行预算 628 → 收到只剩 换手 才塞得进一行")
        self.assertEqual(out[2], {"rows": 1, "plan": order},
                         "1300: 单行预算 552 → 连 换手 也要收")
        self.assertEqual(out[3], {"rows": 2, "plan": []},
                         "1025: 单行最小宽 511 也塞不进 (预算 277) → 退回两行, 字段全放回来")
        self.assertEqual(out[4], {"rows": 1, "plan": []}, "功能组量不到时按 0 算, 更宽松")
        self.assertEqual(out[5], {"rows": 2, "plan": []}, "竖屏 1032 仍走两行")
        for row in out:
            self.assertIn(row["rows"], (1, 2))
            self.assertTrue(all(p in order for p in row["plan"]),
                            f"收起名单里出现了非统计字段: {row['plan']}")

    def test_info_drop_plan(self):
        """信息行收起决策 (抽真源码跑): 只在放不下时收, 且只可能收那 5 个统计读数。

        权重按实测观的量级给: 代码+名称 150 / 持仓 50 / 现价 48 / 涨跌 68 / 开高低 各 53 /
        质押 66 / 流通份额 98 / 成交额 69 / 溢价 66 / 换手 80, 项间距 6。
        12 项全显示时 need = 854 + 11*6 = 920。
        """
        m = re.search(r"const INFO_DROP_ORDER = (\[[^\]]*\]);", self.src)
        self.assertIsNotNone(m, "index.html 中找不到 INFO_DROP_ORDER")
        slack = re.search(r"const INFO_FIT_SLACK = ([0-9.]+);", self.src)
        self.assertIsNotNone(slack, "index.html 中找不到 INFO_FIT_SLACK")
        order = json.loads(m.group(1).replace("'", '"'))
        script = ("const INFO_DROP_ORDER = " + m.group(1) + ";\n"
                  + "const INFO_FIT_SLACK = " + slack.group(1) + ";\n"
                  + _extract_fn(self.src, "infoDropPlan") + """
const cases = JSON.parse(process.argv[1]);
process.stdout.write(JSON.stringify(cases.map(c => infoDropPlan(c.items, c.avail, c.gap))));
""")
        keep = [("info-sym", 150), ("info-holding", 50), ("info-price", 48), ("info-change", 68),
                ("info-open", 53), ("info-high", 53), ("info-low", 53)]
        stats = [("info-pledge", 66), ("info-shares", 98), ("info-amount", 69),
                 ("info-premium", 66), ("info-turnover", 80)]
        items = [{"id": i, "w": w, "on": True} for i, w in keep + stats]
        no_pledge = [dict(it, on=(it["id"] != "info-pledge")) for it in items]

        def case(avail, its=None):
            return {"items": its or items, "avail": avail, "gap": 6}

        cases = [case(1000),                      # 放得下 → 一个都不收
                 case(920),                       # 正好卡住 → 也不收
                 case(919.9),                     # 0.1 的浮点/取整噪声被容差吸收
                 case(919.6),                     # 0.4 的真实短缺: 浏览器真会为这点差额折行
                 case(900),                       # 差一点 → 只收最次要的质押
                 case(800),                       # 差得多 → 质押 + 流通份额
                 case(700),                       # 再差 → 再收成交额
                 case(520),                       # 收满 5 个才刚好放下
                 case(500),                       # 收满 5 个仍放不下 → null (全放回)
                 case(900, no_pledge),            # 质押本来就没数据 (数据侧隐藏) → 不用收
                 case(10)]                        # 极端窄 → null, 且绝不能返回行情字段
        out = self._run(script, cases)
        self.assertEqual(out[0], [])
        self.assertEqual(out[1], [], "need 正好等于可用宽度就算放得下")
        self.assertEqual(out[2], [], "0.1px 的浮点噪声不能算成放不下")
        self.assertEqual(out[3], ["info-pledge"], "0.4px 的真实短缺要收 (768 实测: 0.48px 的短缺就折行)")
        self.assertEqual(out[4], ["info-pledge"])
        self.assertEqual(out[5], ["info-pledge", "info-shares"])
        self.assertEqual(out[6], ["info-pledge", "info-shares", "info-amount"])
        self.assertEqual(out[7], order, "收满 5 个才放下时顺序必须与 INFO_DROP_ORDER 一致")
        self.assertIsNone(out[8], "收光仍放不下 → 交回 CSS (窄屏换行), 而不是把行情字段也收掉")
        self.assertEqual(out[9], [], "数据侧已经隐藏的项既不计入也不该被\"收\"")
        self.assertIsNone(out[10])
        for plan in out:
            self.assertTrue(plan is None or all(p in order for p in plan),
                            f"收起名单里出现了非统计字段: {plan}")

    def test_info_drop_plan_reserves_button_width(self):
        """「⋯ +N」的宽度要先从预算里扣掉, 否则按钮一出现这一行又会挤爆。"""
        m = re.search(r"const INFO_DROP_ORDER = (\[[^\]]*\]);", self.src)
        slack = re.search(r"const INFO_FIT_SLACK = ([0-9.]+);", self.src)
        script = ("const INFO_DROP_ORDER = " + m.group(1) + ";\n"
                  + "const INFO_FIT_SLACK = " + slack.group(1) + ";\n"
                  + _extract_fn(self.src, "infoRowBudget") + "\n"
                  + _extract_fn(self.src, "infoDropPlan") + "\n"
                  + _extract_fn(self.src, "toolbarRowPlan") + """
const cases = JSON.parse(process.argv[1]);
process.stdout.write(JSON.stringify(cases.map(c => ({
  drop: infoDropPlan(c.items, c.avail, c.gap, c.reserve),
  row: toolbarRowPlan(c.items, c.innerW, c.pad, c.gap, c.githubW, c.fnW, c.reserve),
}))));
""")
        items = [{"id": i, "w": w, "on": True} for i, w in
                 [("info-sym", 150), ("info-holding", 50), ("info-price", 48), ("info-change", 68),
                  ("info-open", 53), ("info-high", 53), ("info-low", 53), ("info-pledge", 66),
                  ("info-shares", 98), ("info-amount", 69), ("info-premium", 66), ("info-turnover", 80)]]
        out = self._run(script, [
            {"items": items, "avail": 920, "gap": 6, "reserve": 0,
             "innerW": 1920, "pad": 24, "githubW": 32, "fnW": 680},
            {"items": items, "avail": 920, "gap": 6, "reserve": 40,
             "innerW": 1920, "pad": 24, "githubW": 32, "fnW": 680},
        ])
        self.assertEqual(out[0]["drop"], [], "不预留时 920 正好放下")
        self.assertEqual(out[1]["drop"], ["info-pledge"], "预留 40px 后要多收质押")
        self.assertEqual(out[0]["row"], {"rows": 1, "plan": []})
        # 1920 的单行预算很宽, 扣 40 仍放得下; 用一条更紧的单行验证 reserve 传到 toolbarRowPlan
        tight = self._run(script, [
            {"items": items, "avail": 1, "gap": 6, "reserve": 0,
             "innerW": 1376, "pad": 24, "githubW": 32, "fnW": 680},
            {"items": items, "avail": 1, "gap": 6, "reserve": 80,
             "innerW": 1376, "pad": 24, "githubW": 32, "fnW": 680},
        ])
        self.assertNotIn("info-turnover", tight[0]["row"]["plan"],
                         "1376 不预留时换手还留得下 (与 test_toolbar_row_plan 一致)")
        self.assertIn("info-turnover", tight[1]["row"]["plan"],
                      "再扣按钮宽度后换手也得收")

    def test_dropdown_box_stays_in_viewport(self):
        """搜索下拉的限位几何 (抽真源码跑): 搜索框在工具栏行里的左缘随入口按钮数/断点变
        (手机上行内左缘约 150px), 只靠 CSS 的 left:0 锚不住, 300px 的浮层必然伸出右缘。"""
        script = _extract_fn(self.src, "dropdownBox") + """
const cases = JSON.parse(process.argv[1]);
process.stdout.write(JSON.stringify(cases.map(c => dropdownBox(c.left, c.vw))));
"""
        cases = [
            {"left": 350, "vw": 1024},   # 平板: 宽度上限即装得下, 不用移位
            {"left": 148, "vw": 390},    # 手机: 右缘顶出 → 整体左移
            {"left": 148, "vw": 320},    # 极窄: 宽度先收到 vw-16
            {"left": 10, "vw": 390},     # 贴左: 不动
            {"left": 0, "vw": 390},      # 左缘为 0: 夹到左边距, 不越界
            {"left": 148, "vw": 0},      # 取不到视口宽 → 回落 CSS
        ]
        out = self._run(script, cases)
        self.assertEqual(out[0], {"width": 360, "left": 0})
        self.assertEqual(out[1], {"width": 360, "left": -126})
        self.assertEqual(out[2], {"width": 304, "left": -140})
        self.assertEqual(out[3], {"width": 360, "left": 0})
        self.assertEqual(out[4], {"width": 360, "left": 8})
        self.assertIsNone(out[5], "无视口宽度时交回 CSS (left:0 + max-width)")
        for c, box in zip(cases, out):
            if box is None:
                continue
            self.assertLessEqual(box["width"], 360, "宽度上限别涨")
            self.assertGreaterEqual(c["left"] + box["left"], 8, "左缘不得出屏")
            self.assertLessEqual(c["left"] + box["left"] + box["width"], c["vw"] - 8, "右缘不得出屏")

    def test_panel_grid_right(self):
        """K线右边距: 五档栏可见时让位, 否则回落 (供筹码/默认取值)。"""
        fn = _extract_fn(self.src, "panelGridRight")
        self.assertIn("depth-dock", fn)
        self.assertIn("offsetWidth", fn)
        script = (
            "const els = {};\n"
            "globalThis.document = { getElementById: (id) => els[id] || null };\n"
            + fn + """
const cases = JSON.parse(process.argv[1]);
process.stdout.write(JSON.stringify(cases.map(c => {
  els['depth-dock'] = c.has ? { style: { display: c.display }, offsetWidth: c.w } : null;
  return panelGridRight();
})));
""")
        out = self._run(script, [
            {"has": False},                                   # 没有该节点
            {"has": True, "display": "none", "w": 118},       # 隐藏 (桌面/非分时)
            {"has": True, "display": "block", "w": 0},        # 还没布局出宽度
            {"has": True, "display": "block", "w": 118},      # 手机分时: 让位
        ])
        self.assertEqual(out[:3], [None, None, None], "没显示/没宽度时回落")
        self.assertEqual(out[3], "122px", "可见时返回面板宽 + 4px")

    def test_rsi_kdj_available_across_period_switches(self):
        """切周期后开关仍可用, 副图始终遵循勾选状态。"""
        script = """
const ALL_PERIODS = JSON.parse(process.argv[1]);
const STATE = {};
const els = {
  'lbl-rsi': { style: { display: '' } },
  'lbl-kdj': { style: { display: '' } },
};
globalThis.document = { getElementById: id => {
  if (id.startsWith('chk-')) return els[id] || (els[id] = { checked: false });
  return els[id] || null;
} };
function ensurePeriodVisible() {}
function isPhoneUi() { return false; }
function applySidePanels() {}
function applyIndSheet() {}
""" + "\n".join(_extract_fn(self.src, fn) for fn in (
            "isChipPeriod", "isElderPeriod", "applyPeriodUI", "getIndicatorPanels", "syncHistoryLoading")) + """
const out = [];
for (const rsi of [false, true]) {
  for (const kdj of [false, true]) {
    document.getElementById('chk-rsi').checked = rsi;
    document.getElementById('chk-kdj').checked = kdj;
    for (const period of ALL_PERIODS) {
      applyPeriodUI(period);
      out.push({ rsi: els['lbl-rsi'].style.display, kdj: els['lbl-kdj'].style.display,
                 panels: getIndicatorPanels() });
    }
  }
}
process.stdout.write(JSON.stringify(out));
"""
        periods = ["1d", "1w", "1M", "intraday", "1m", "5m", "15m", "30m", "60m", "1d"]
        out = self._run(script, periods)
        expected = []
        for rsi in (False, True):
            for kdj in (False, True):
                panels = (["kdj"] if kdj else []) + (["rsi"] if rsi else [])
                expected.extend({"rsi": "", "kdj": "", "panels": panels} for _ in periods)
        self.assertEqual(out, expected)

    def test_folding_applied_on_first_paint(self):
        """不带 ?period= 直接开首页也要过一次 applyPeriodUI, 同步周期相关控件。"""
        idx = self.src.index("const jumpPeriod = bootParams.get('period');")
        seg = self.src[idx:idx + 400]
        self.assertIn("applyPeriodUI(jumpPeriod)", seg)
        self.assertIn("else applyPeriodUI(STATE.period)", seg)


if __name__ == "__main__":
    unittest.main(verbosity=2)
