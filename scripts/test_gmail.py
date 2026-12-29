"""Offline Gmail regression check. Requires Playwright with Chromium installed."""

from pathlib import Path

from playwright.sync_api import sync_playwright


EXTENSION = Path(__file__).resolve().parents[1] / "PAI-TR" / "extension"
MESSAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<body class="notranslate"><main role="listitem">
  <h3>发件人</h3>
  <div class="ii gt"><div class="a3s aiL">
    <div id="intro">Thank you for joining us.<p>See you again soon.</p></div>
    <div>See <a>details</a> and <a>prices</a> here.</div>
    <div id="later"></div>
    <blockquote hidden>ご確認ください。</blockquote>
    <div translate="no">Do not translate this.</div>
  </div></div>
  <div role="textbox" contenteditable="true">Private draft</div>
</main></body></html>"""

# Run the extension's normal message handler without a backend or a Gmail account.
RUNTIME = """() => {
  window.requests = [];
  const runtime = {
    onMessage: {addListener(fn) { window.receive = fn; }},
    sendMessage(message, reply) {
      requests.push(message.text);
      if (message.text === 'Pending message.') return;
      if (message.text === 'Failed message.') return reply({ok: false, error: 'test'});
      reply({ok: true, result: {translation: '已翻译'}});
    }
  };
  Object.defineProperty(window, 'chrome', {value: {runtime}});
  window.action = type => {
    let status;
    receive({type}, {}, response => { status = response; });
    return status;
  };
}"""


def check(page):
    page.set_default_timeout(5000)
    page.route("**/*", lambda route: route.fulfill(body=MESSAGE, content_type="text/html")
               if route.request.resource_type == "document" else route.abort())
    page.goto("https://mail.google.com/mail/u/0/#inbox/fixture")
    page.evaluate(RUNTIME)
    for script in ("layout.js", "content.js"):
        page.add_script_tag(path=EXTENSION / script)

    page.evaluate("action('PAI_TR_TRANSLATE')")
    page.wait_for_function("document.querySelectorAll('main [data-paitr]').length === 3")
    assert sorted(page.evaluate("requests")) == sorted([
        "Thank you for joining us.", "See you again soon.", "See details and prices here."
    ])
    page.evaluate("action('PAI_TR_TRANSLATE')")
    assert page.locator("main [data-paitr]").count() == 3
    page.evaluate("""() => {
      document.querySelector('blockquote').hidden = false;
      document.querySelector('#later').textContent = 'Failed message.';
      document.querySelector('[role=textbox]').append(document.querySelector('#intro').cloneNode(true));
    }""")
    page.wait_for_selector("blockquote [data-paitr]")
    page.wait_for_function("action('PAI_TR_STATUS').mode === 'error'")
    assert page.locator("[role=textbox] [data-paitr]").count() == 0
    assert page.locator("[role=textbox]").inner_text().startswith("Private draft")

    page.evaluate("document.querySelector('#later').textContent = 'Pending message.'")
    page.wait_for_function("requests.includes('Pending message.')")
    page.evaluate("document.querySelector('main').innerHTML = '<div class=a3s>New thread.</div>'")
    page.wait_for_selector(".a3s [data-paitr]")
    assert page.evaluate("requests.at(-1)") == "New thread."
    page.evaluate("action('PAI_TR_CLEAR')")
    assert page.locator("main").inner_html() == '<div class="a3s">New thread.</div>'


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chromium", headless=True)
        try:
            check(browser.new_page())
        finally:
            browser.close()
    print("Gmail message regression checks passed")
