"""Serve the real gateway through a loopback client when CI browser policy blocks it.
No API responses are mocked. Cookies and CSRF are kept by the HTTP session.
"""
import httpx

STORAGE_SHIM = """<script>
function __pfCreateStorage() {
  const values = new Map();
  return {
    getItem: key => values.has(String(key)) ? values.get(String(key)) : null,
    setItem: (key, value) => values.set(String(key), String(value)),
    removeItem: key => values.delete(String(key)),
    clear: () => values.clear(),
    key: index => Array.from(values.keys())[index] ?? null,
    get length() { return values.size; }
  };
}
Object.defineProperty(window, 'sessionStorage', { configurable: true, value: __pfCreateStorage() });
Object.defineProperty(window, 'localStorage', { configurable: true, value: __pfCreateStorage() });
</script>"""

def attach_gateway(page):
    client = httpx.Client(base_url='http://127.0.0.1:8000', timeout=60, trust_env=False)

    def forward(route):
        request = route.request
        path = request.url.split('http://parkflow.test', 1)[-1]
        headers = {k: v for k, v in request.headers.items()
                   if k.lower() in {'content-type', 'x-csrf-token', 'accept'}}
        response = client.request(request.method, path, content=request.post_data_buffer, headers=headers)
        route.fulfill(status=response.status_code, body=response.content,
                      headers={k: v for k, v in response.headers.items()
                               if k.lower() in {'content-type', 'cache-control', 'content-security-policy', 'x-content-type-options'}})

    page.route('http://parkflow.test/**', forward)
    # Chromium in restricted CI blocks top-level navigation to test hostnames.
    # Fetch the real gateway HTML with httpx, then let Chromium load its scripts,
    # styles and API calls through the same route bridge.
    response = client.get('/')
    response.raise_for_status()
    html = response.text
    injection = '<base href="http://parkflow.test/">' + STORAGE_SHIM
    if '<head>' in html:
        html = html.replace('<head>', '<head>' + injection, 1)
    else:
        html = injection + html
    page.set_content(html, wait_until='load')
    return client
