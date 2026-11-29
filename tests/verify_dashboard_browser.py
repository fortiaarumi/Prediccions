"""Run explicitly to capture the dashboard using local data and intercepted HTTP."""
import functools
import json
import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

def run():
    server = ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Quiet, directory=str(ROOT/'web')))
    threading.Thread(target=server.serve_forever,daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    out = ROOT/'reports'/'dashboard'
    out.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        for name,width,height in [('ordinador',1366,900),('tauleta',768,1024),('mobil',390,844)]:
            page=browser.new_page(viewport={'width':width,'height':height},reduced_motion='reduce')
            print(name,'obrint pàgina',flush=True)
            errors=[]
            page.on('pageerror',lambda e: errors.append(str(e)))
            profile_rows=[]
            def intercept(route):
                req=route.request
                if not req.url.startswith(base+'/'):
                    if '/auth/v1/token' in req.url:
                        route.fulfill(status=200,content_type='application/json',body=json.dumps({
                            'access_token':'offline-profile-session','expires_in':3600,'user':{'email':'fortia@example.test'}
                        }));return
                    if '/rest/v1/profile_bets' in req.url:
                        if req.method=='GET': route.fulfill(status=200,content_type='application/json',body=json.dumps(profile_rows));return
                        if req.method=='POST':
                            body=req.post_data_json;body.update(id='sample-record',placed_at='2026-11-29T12:00:00Z',revision=1);profile_rows.append(body)
                            route.fulfill(status=201,content_type='application/json',body=json.dumps([body]));return
                    route.abort();return
                route.continue_()
            page.route('**/*',intercept)
            page.goto(base)
            page.wait_for_function("typeof appData !== 'undefined' && appData?.daily_combos")
            print(name,'dades carregades',flush=True)
            for section in ['novetats','rankings','predictions','value','guia','combos','bankroll','surebets']:
                if width<=800: page.locator('#nav-toggle').click()
                page.locator('#tab-btn-'+section).click()
                assert page.locator('.tab-content:visible').count()==1
                assert page.locator('#section-'+section).is_visible()
                assert page.locator('#tab-btn-'+section+'.active[aria-selected=true]').count()==1
                overflow=page.evaluate("document.documentElement.scrollWidth-innerWidth")
                assert overflow<=1,(name,section,overflow)
                print(name,'pestanya',section,flush=True)
            page.evaluate("""() => {
              const row={id:'demo',market_key:'HANDICAP:points:ft:4.5',matchup:'Xina vs Líban',sport:'basketball',phase:'prematch',competition:'Exemple visual',net_roi_pct:2.4,
                bookmakers:['HOME','AWAY'].map((s,i)=>({bookmaker:['Winamax','Bet365'][i],selection:s,selection_line:i?-4.5:4.5,odd:2.048,captured_at:new Date().toISOString()}))};
              appData.arbitrage.surebets=[mapSupabaseSurebetRow(row)];renderArbitrage();
            }""")
            for section in ['novetats','rankings','predictions','value','guia','combos','bankroll']:
                if width<=800: page.locator('#nav-toggle').click()
                page.locator('#tab-btn-'+section).click()
                assert page.locator('.arb-card:visible').count()==0, (name,section,'Surebet leaked outside its tab')
            if width<=800: page.locator('#nav-toggle').click()
            page.locator('#tab-btn-surebets').click()
            assert page.locator('#tab-btn-surebets.active[aria-selected=true]').count()==1
            page.locator('.arb-card:visible').first.wait_for()
            print(name,'surebet només a la seva pestanya',flush=True)
            page.screenshot(path=out/(name+'.png'))
            page.locator('.arb-card:visible').first.get_by_text('+ Afegir al perfil').click()
            assert page.locator('#ledger-auth-form').is_visible()
            page.locator('#profile-email').fill('fortia@example.test')
            page.locator('#profile-password').fill('offline-test-password')
            page.locator('#ledger-auth-form button[type=submit]').click()
            page.locator('#ledger-fields fieldset').nth(1).wait_for()
            print(name,'registre de surebet obert',flush=True)
            assert page.locator('#ledger-dialog[open]').is_visible()
            assert 'Xina +4,5 punts' in page.locator('#ledger-fields').inner_text()
            for fieldset in page.locator('#ledger-fields fieldset').all():
                fieldset.locator('[name=stake]').fill('20.00')
            page.locator('#ledger-form button[type=submit]').click()
            page.locator('.ledger-entry').wait_for()
            print(name,'registre desat',flush=True)
            assert page.locator('.ledger-entry').count()==1
            page.locator('#ledger-logout').click()
            assert not errors,(name,errors)
            print(name,'OK')
            page.close()
        browser.close()
    server.shutdown()

if __name__=='__main__':
    run()

