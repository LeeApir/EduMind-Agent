"""Exercise the production-built local runner with all URLs fulfilled offline."""
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ORIGIN = "http://localhost"
ROOT = Path(sys.argv[1]).resolve()


def verify(page):
    requests = []
    messages = []
    blocked = set()

    def serve(route):
        url = urlsplit(route.request.url)
        asset = ROOT / (url.path.lstrip("/") or "index.html")
        requests.append((route.request.url, route.request.method, route.request.post_data))
        if url.hostname == "localhost" and asset.is_file() and not any(
            name in asset.name for name in blocked
        ):
            route.fulfill(path=asset)
        else:
            route.abort()

    page.route("**/*", serve)
    page.on("console", lambda message: messages.append(message.text))
    page.goto(ORIGIN)
    editor = page.get_by_role("textbox", name="代码")
    result = page.locator("#code-output")
    runtime = page.get_by_title("本地编程运行环境")

    examples = {
        "javascript": [
            "function solution(input) { return input + '!'; }",
            "function solution(input) { return ;",
            "function solution(input) { throw Error('practice failure'); }",
            "function solution(input) { while (true) {} }",
            "function solution(input) { return 'a'.repeat(20000); }",
            "function solution(input) { return String([typeof fetch, typeof indexedDB, typeof Worker, typeof postMessage]); }",
        ],
        "python": [
            "def solution(input):\n    return input + '!'",
            "def solution(input)\n    return input",
            "def solution(input):\n    raise ValueError('practice failure')",
            "def solution(input):\n    while True: pass",
            "def solution(input):\n    print('a' * 20000)\n    return input",
            "import js\ndef solution(input):\n    return str(all(getattr(js, k, None) is None for k in ['fetch', 'indexedDB', 'Worker', 'postMessage']))",
        ],
    }

    for language, (changed, syntax, error, loop, limit, capabilities) in examples.items():
        page.get_by_role("button", name=language, exact=True).click()

        def click(name):
            page.get_by_role("button", name=name, exact=True).click()

        def run(program, expected):
            editor.fill(program)
            click("运行")
            expect(result).to_contain_text(expected, timeout=10000)
            expect(runtime).to_have_count(0)

        click("运行公开测试")
        expect(result).to_contain_text("空输入 · 通过", timeout=10000)
        expect(result).to_contain_text("普通输入 · 通过")
        page.get_by_role("textbox", name="输入文本").fill("private-local-input")
        run(changed, "private-local-input!")
        click("运行公开测试")
        expect(result).to_contain_text("空输入 · 结果不符", timeout=10000)
        run(syntax, "语法错误")
        run(error, "运行错误")
        run(loop, "运行超时")
        run(limit, "输出超限")
        if language == "python":
            for ending, expected in [("", "短输出尾段"), ("\n", "短输出\n尾段")]:
                run(
                    "import sys\ndef solution(text):\n"
                    f"    print('短输出', end={ending!r})\n"
                    "    sys.stderr.write('尾段')\n    return text",
                    "运行完成",
                )
                assert result.locator("pre").last.text_content() == expected

            # These programs return the correct answer regardless of output.
            # No partial line, newline, or combination of streams may pass
            # when it exceeds the same limit.
            for writes in [
                "print('x' * 20000, end='')",
                "print('x' * 20000)",
                "sys.stderr.write('x' * 20000)",
                "print('x' * 9000, end=''); sys.stderr.write('y' * 9000)",
            ]:
                editor.fill(
                    "import sys\ndef solution(text):\n"
                    f"    {writes}\n    return text.upper()"
                )
                click("运行公开测试")
                expect(result).to_contain_text("普通输入 · 输出超限", timeout=10000)
                expect(result).to_contain_text("空输入 · 输出超限", timeout=10000)
                expect(result).not_to_contain_text("通过")
                expect(runtime).to_have_count(0)
            editor.fill("def solution(text):\n    return text.upper()")
            click("运行公开测试")
            expect(result).to_contain_text("普通输入 · 通过", timeout=10000)
            expect(result).to_contain_text("空输入 · 通过", timeout=10000)
        editor.fill(loop)
        click("运行")
        expect(runtime).to_have_count(1, timeout=5000)
        click("停止")
        expect(result).to_contain_text("已停止")
        expect(runtime).to_have_count(0)
        run(capabilities, "undefined,undefined,undefined,undefined" if language == "javascript" else "True")
        run(changed, "private-local-input!")
        click("复位")
        expect(result).to_be_empty()
        expect(page.get_by_role("textbox", name="输入文本")).to_have_value("")
        editor.fill(loop)
        click("运行")
        expect(runtime).to_have_count(1, timeout=5000)
        other = "python" if language == "javascript" else "javascript"
        page.get_by_role("button", name=other, exact=True).click()
        expect(runtime).to_have_count(0)
        expect(result).to_be_empty()

    blocked.add(".wasm")
    page.get_by_role("button", name="python", exact=True).click()
    page.get_by_role("button", name="运行", exact=True).click()
    expect(result).to_contain_text("运行环境不可用")
    expect(runtime).to_have_count(0)
    assert all(url.startswith(ORIGIN + "/") and method == "GET" and not data for url, method, data in requests)
    assert not any("private-local-input" in url for url, *_ in requests)
    assert not any("private-local-input" in message for message in messages)
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0


with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    verify(browser.new_page())
    restricted = browser.new_page()

    def serve_with_workers_disabled(route):
        asset = ROOT / (urlsplit(route.request.url).path.lstrip("/") or "index.html")
        route.fulfill(path=asset, headers={"Content-Security-Policy": "worker-src 'none'"})

    restricted.route(ORIGIN + "/**", serve_with_workers_disabled)
    restricted.goto(ORIGIN)
    restricted.get_by_role("button", name="运行", exact=True).click()
    expect(restricted.locator("#code-output")).to_contain_text("运行环境不可用")
    expect(restricted.get_by_title("本地编程运行环境")).to_have_count(0)
    browser.close()
    print("Offline browser: Python and JavaScript execution, feedback, stop, reset, context removal and asset failure passed")
