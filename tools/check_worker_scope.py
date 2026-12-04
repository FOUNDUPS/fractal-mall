"""Use two temporary loopback origins to check a browser rule, not a deployment."""
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from playwright.sync_api import sync_playwright


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/app/sw.js":
            mime = "text/javascript"
            body = b"self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));"
        elif self.path in ("/app/", "/outside/"):
            mime = "text/html"
            body = b"<!doctype html><title>Origin test</title>"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@contextmanager
def origin():
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def check(browser):
    with ExitStack() as stack:
        a, b = (stack.enter_context(origin()) for _ in range(2))
        assert a != b
        context = browser.new_context()
        stack.callback(context.close)
        page = context.new_page()
        page.set_default_timeout(8000)

        def visit(url):
            page.goto(url)
            return page.evaluate("navigator.serviceWorker.controller?.scriptURL ?? null")

        def register():
            page.evaluate("navigator.serviceWorker.register('/app/sw.js', {scope: '/app/'})")
            page.wait_for_function("navigator.serviceWorker.controller !== null")

        assert visit(a + "/app/") is None
        register()
        assert visit(a + "/app/") == a + "/app/sw.js"
        assert visit(a + "/outside/") is None
        assert visit(b + "/app/") is None
        for script, scope in [(a + "/app/sw.js", "/app/"), ("/app/sw.js", a + "/app/")]:
            error = page.evaluate("""async ([url, scope]) => {
              try { await navigator.serviceWorker.register(url, {scope}); return "accepted"; }
              catch (e) { return e.name; }
            }""", [script, scope])
            assert error == "SecurityError", error
        register()
        assert visit(b + "/app/") == b + "/app/sw.js"
        assert visit(a + "/app/") == a + "/app/sw.js"


if __name__ == "__main__":
    with sync_playwright() as p:
        for engine in (p.chromium, p.webkit):
            with engine.launch() as browser:
                check(browser)
                print(engine.name, browser.version, "passed two-origin scope checks")
