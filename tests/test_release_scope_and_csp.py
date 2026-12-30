import ast
from pathlib import Path
from application.web_security import content_security_policy

ROOT=Path(__file__).resolve().parents[1]

def test_scope_has_one_pms_and_no_vehicle_recognition_imports():
    assert not (ROOT/'modules/pms').exists()
    for folder in ('application','modules'):
        for p in (ROOT/folder).rglob('*.py'):
            if 'tests' in p.parts:continue
            for node in ast.walk(ast.parse(p.read_text(encoding='utf-8'))):
                if isinstance(node,ast.Import):assert not any(x.name.split('.')[0] in {'cv2','pytesseract'} for x in node.names)
                if isinstance(node,ast.ImportFrom):assert (node.module or '').split('.')[0] not in {'cv2','pytesseract'}
    assert (ROOT/'application/static/vendor/jsqr-1.4.0.js').exists()

def test_csp_uses_surface_specific_hashes():
    policies=[content_security_policy(x) for x in ('customer','agency','admin')]
    assert len(set(policies))==3
    assert all("'unsafe-inline'" not in p and "'sha256-" in p for p in policies)


def test_browser_hash_policy_allows_known_script_and_blocks_unknown():
    from os import getenv
    from playwright.sync_api import sync_playwright
    from application.web_security import _InlineHashes
    script='window.parkflowKnown = true;'
    policy="default-src 'none'; script-src "+_InlineHashes.digest(script)
    with sync_playwright() as p:
        opts={'headless':True,'args':['--no-sandbox','--disable-dev-shm-usage']}
        binary=getenv('PARKFLOW_TEST_CHROMIUM') or ('/usr/bin/chromium' if Path('/usr/bin/chromium').exists() else None)
        if binary:opts['executable_path']=binary
        browser=p.chromium.launch(**opts)
        try:
            page=browser.new_page()
            page.set_content('<meta http-equiv="Content-Security-Policy" content="'+policy+'"><script>'+script+'</script><script>window.parkflowUnknown=true;</script>')
            assert page.evaluate('window.parkflowKnown===true')
            assert page.evaluate('typeof window.parkflowUnknown')=='undefined'
        finally:browser.close()
