"""前端静态检查的共用辅助（UI 测试用，不含数据）。

正则版的注释剥离（re.sub(r"/\\*.*?\\*/", …)）会把字符串里的 "image/*" 当成注释开头，
一路删到下一个文件的 "*/"，使"某文案不应出现"一类断言变成空检查。这里改为按字符扫描：
跳过 /* … */ 和 // … 注释，字符串、模板字符串（含 ${…} 嵌套）原样保留。
"""

from __future__ import annotations


def _scan_code(text: str, i: int, out: list[str], stop_at_brace: bool) -> int:
    """复制 JS 代码到 out，跳过注释；字符串、模板字符串（含 ${…} 嵌套）原样保留。
    stop_at_brace：在与开头配对的 "}" 处返回（用于模板里的 ${…}）。"""
    depth = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if text.startswith("//", i) and (i == 0 or text[i - 1] in " \t\n;{}(),"):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if ch in "'\"":
            j = i + 1
            while j < n and text[j] != ch and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
            continue
        if ch == "`":
            out.append(ch)
            i += 1
            while i < n and text[i] != "`":
                if text[i] == "\\":
                    out.append(text[i : i + 2])
                    i += 2
                elif text.startswith("${", i):
                    out.append("${")
                    i = _scan_code(text, i + 2, out, True)
                else:
                    out.append(text[i])
                    i += 1
            out.append("`")
            i += 1
            continue
        if stop_at_brace:
            if ch == "{":
                depth += 1
            elif ch == "}":
                if depth == 0:
                    out.append("}")
                    return i + 1
                depth -= 1
        out.append(ch)
        i += 1
    return i


def strip_js_comments(text: str) -> str:
    """去掉 JS 注释（/* … */ 和 // …），字符串里的 "image/*"、"://" 不受影响。"""
    out: list[str] = []
    _scan_code(text, 0, out, False)
    return "".join(out)
