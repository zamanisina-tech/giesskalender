import json
import pathlib
import sys

import pytest
from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import serve  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
LABELS = json.loads((ROOT / "tests" / "labels.json").read_text())

# Records CSP violations, dialogs (alert = XSS) and notifications shown by the app.
INIT_SCRIPT = """
window.__cspViolations = [];
document.addEventListener('securitypolicyviolation', e => window.__cspViolations.push(e.violatedDirective + ' ' + e.blockedURI));
window.__notifications = [];
if (window.ServiceWorkerRegistration) {
  const orig = ServiceWorkerRegistration.prototype.showNotification;
  ServiceWorkerRegistration.prototype.showNotification = function (title, opts) {
    window.__notifications.push({ title, body: opts && opts.body });
    return orig.call(this, title, opts).catch(() => {});
  };
}
if (window.Notification) {
  const N = window.Notification;
  const Wrapped = function (title, opts) { window.__notifications.push({ title, body: opts && opts.body }); try { return new N(title, opts); } catch (e) { return {}; } };
  Wrapped.requestPermission = (...a) => N.requestPermission(...a);
  Object.defineProperty(Wrapped, 'permission', { get: () => N.permission, configurable: true });
  window.Notification = Wrapped;
}
"""


@pytest.fixture(scope="session")
def server():
    srv = serve.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture(scope="session")
def pw():
    with sync_playwright() as p:
        yield p


BROWSERS = ["chromium", "webkit"]


@pytest.fixture(scope="session", params=BROWSERS)
def browser(pw, request):
    b = getattr(pw, request.param).launch()
    yield b
    b.close()


@pytest.fixture
def context(browser, pw, server):
    # iPhone-sized viewport, German locale, touch.
    iphone = dict(pw.devices["iPhone 13"])
    iphone.pop("default_browser_type", None)
    if browser.browser_type.name == "chromium":
        iphone.pop("is_mobile", None)  # keep desktop Chromium semantics for SW support
    ctx = browser.new_context(**iphone, locale="de-DE", timezone_id="Europe/Berlin", accept_downloads=True)
    if browser.browser_type.name == "chromium":
        ctx.grant_permissions(["notifications"], origin=server)
    ctx.add_init_script(INIT_SCRIPT)
    yield ctx
    ctx.close()


@pytest.fixture
def page(context, server):
    pg = context.new_page()
    pg.errors = []
    pg.requests = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("request", lambda r: pg.requests.append(r.url))
    def on_dialog(d):
        if d.type == "confirm":
            d.accept()  # the app only uses confirm() for "really delete?"
        else:
            pg.errors.append(f"unexpected {d.type}: {d.message}")  # e.g. alert() from XSS
            d.dismiss()
    pg.on("dialog", on_dialog)
    yield pg


def wait_js(page, fn, timeout=30.0):
    """CSP-safe replacement for page.wait_for_function (which polls via eval – blocked by our CSP)."""
    import time
    end = time.time() + timeout
    while True:
        if page.evaluate(f"async () => !!(await ({fn})())"):
            return
        if time.time() > end:
            raise AssertionError(f"timeout waiting for {fn}")
        page.wait_for_timeout(100)
