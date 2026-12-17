"""共享主题在首帧、简单页面初始化及手动切换时使用同一偏好。"""
import unittest
from pathlib import Path

from js_test_util import run_node


class ThemePreferenceTest(unittest.TestCase):
    def test_system_fallback_and_explicit_overrides(self):
        theme = Path(__file__).resolve().parents[1] / "static/js/theme.js"
        run_node(r"""
const assert = require('node:assert/strict');
global.window = global;
const prefs = new Map();
global.localStorage = {getItem:key=>prefs.get(key), setItem:(k,v)=>prefs.set(k,v)};
global.matchMedia = query => ({matches:query === '(prefers-color-scheme: dark)'});
const root = {getAttribute(k){return this[k];}, setAttribute(k,v){this[k]=v;}};
const button = {setAttribute:root.setAttribute};
global.document = {documentElement:root, getElementById:()=>button};
require(process.argv[1]);
const opts = {buttonId:'btn-theme'};
assert.equal(VisualTheme.init(opts).theme, 'dark');
assert.match(button['aria-label'], /浅色/);
assert.equal(prefs.size, 0);
prefs.set(VisualTheme.LEGACY_KEY, 'light');
assert.equal(VisualTheme.init(opts).theme, 'light');
assert.match(button['aria-label'], /深色/);
prefs.set(VisualTheme.KEY, JSON.stringify({theme:'dark', auto:true}));
assert.deepEqual(VisualTheme.load(), {theme:'dark', auto:true});
VisualTheme.init(opts);
VisualTheme.toggle(opts);
assert.deepEqual(VisualTheme.load(), {theme:'light', auto:false});
assert.equal(prefs.get(VisualTheme.LEGACY_KEY), 'light');
""", str(theme))
