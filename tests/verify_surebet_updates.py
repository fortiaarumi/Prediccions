"""Offline browser regression and screenshots. Run with the system Chrome or Chromium."""
import argparse
import functools
import json
import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SECTIONS = ["novetats", "rankings", "predictions", "value", "guia", "bankroll", "combos", "surebets"]


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def snapshot(page, ids, odd=1.63, reverse=False, expired=False):
    page.evaluate("""({ids,odd,reverse,expired}) => {
      const rows = makeReviewRows({ids, odd, reverse, expired});
      if (typeof applyOpportunityRows === 'function') { applyOpportunityRows(rows, ++opportunityRequest); return; }
      Object.assign(appData.arbitrage,{verified_fresh_surebets:[], potentially_stale_surebets:[], recent_historical_surebets:[],
        stale_surebets:[],near_arbs:[],surebets:rows.map(mapSupabaseSurebetRow)}); renderArbitrage();
    }""", dict(ids=ids, odd=odd, reverse=reverse, expired=expired))


def check_contract_cycle(page):
    page.add_script_tag(path=ROOT/"tests/fixtures/surebet-cycle.js")
    if not page.locator(".opportunity-filters").evaluate("el => el.open"):
        page.locator(".opportunity-filters > summary").click()
    page.clock.pause_at(page.evaluate("new Date(Date.now()+1000).toISOString()"))
    rows = page.evaluate("makeContractCycle()")
    apply = lambda batch: page.evaluate("rows => applyOpportunityRows(rows, ++opportunityRequest)", batch)
    fresh = page.locator("#surebets-container .arb-card")
    near = page.locator("#near-arbs-container .arb-card")
    for row in rows[:4]:
        for leg in row["bookmakers"]:
            del leg["verification_status"]
    apply(rows)
    assert fresh.count() == 0 and near.count() == 13
    assert page.locator("#arb-contract-diagnostic").is_visible() and "4 positives pendents" in page.locator("#arb-contract-diagnostic").text_content()
    rows = page.evaluate("makeContractCycle()")
    for i, cap in enumerate([10, 20, 25, None]):
        rows[i]["bookmakers"][0].update(is_boosted=True, boost_label="Supercuota QA", max_stake=cap)
    apply(rows + [rows[0]])
    assert fresh.count() == 4 and near.count() == 13
    assert "4 actives" in page.locator("#surebet-job-opps").text_content()
    assert "Robatoris + Taps" in fresh.filter(has_text="Donovan Clingan").text_content()
    assert fresh.locator(".arb-promo:visible").count() == 4
    page.select_option("#arb-filter-market","PLAYER_PROP")
    assert fresh.count() == 1 and near.count() == 0
    page.select_option("#arb-filter-market","all")
    page.select_option("#arb-filter-sport","basketball")
    assert fresh.count() == 2
    page.select_option("#arb-filter-sport","all")
    page.select_option("#arb-filter-bookmaker","paf")
    assert fresh.count() == 2
    page.select_option("#arb-filter-bookmaker","all")
    page.fill("#arb-filter-min-roi","1.5")
    page.locator("#arb-filter-min-roi").dispatch_event("change")
    assert fresh.count() == 2
    page.fill("#arb-filter-min-roi","0")
    page.locator("#arb-filter-min-roi").dispatch_event("change")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
    assert page.evaluate("""() => {
      const row = makeContractCycle()[1], now = Date.now(), m = mapSupabaseSurebetRow(row);
      const current = (age,phase) => isPublishedSurebetCurrent({...m,phase,
        legs:m.legs.map(l=>({...l,captured_at:new Date(now-age).toISOString()}))}, now);
      const bad = field => !isPublishedSurebetCurrent({...m,legs:[{...m.legs[0],...field},m.legs[1]]},now);
      return current(479999,'prematch') && !current(480000,'prematch') && current(14999,'live')
        && !current(15000,'live') && !current(-6000,'prematch')
        && bad({captured_at:null}) && bad({verification_status:'pending'}) && bad({verification_status:null});
    }""")
    assert page.evaluate("""() => {
      const arb = mapSupabaseSurebetRow(makeContractCycle()[1]);
      return [10,20,25].every(cap => {
        arb.legs[0].max_stake=cap;
        const r=simulateStakes(arb,100,'decimal');
        return r && r.roundStakes[0]<=cap && r.bankroll<100;
      }) && simulateStakes(arb,3,'integer').netProfit<0
        && !simulateStakes({...arb,legs:arb.legs.map(l=>({...l,min_stake:10}))},3,'integer');
    }""")
    page.clock.fast_forward(57000)
    assert fresh.count() == 4  # 60 s exactes
    page.clock.fast_forward(1)
    assert fresh.count() == 0 and page.locator("#surebet-job-opps").text_content().startswith("4 actives")
    page.clock.fast_forward(414000)
    assert page.locator(".arb-card:visible").count() == 0
    apply([])


def run(args):
    with ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(QuietHandler, directory=ROOT/"web")) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
            for width in (390, 768, 1024, 1440, 1920):
                page = browser.new_page(viewport={"width":width,"height":900}, reduced_motion="no-preference" if width == 1024 else "reduce")
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)

                def intercept(route):
                    url = route.request.url
                    if url.startswith(base+"/"):
                        if args.data and urlparse(url).path == "/data/data.json":
                            route.fulfill(path=args.data, content_type="application/json")
                        else:
                            route.continue_()
                    else:
                        route.fulfill(status=200, body="", content_type="text/css" if route.request.resource_type=="stylesheet" else "application/javascript")

                page.route("**/*", intercept)
                page.goto(base)
                page.wait_for_function("typeof appData !== 'undefined' && appData?.daily_combos")
                assert page.evaluate("!window.SUPABASE_CONFIG?.userJwt"), "La prova ha d'executar-se sense una sessió autenticada"
                assert not page.evaluate("performance.getEntriesByType('resource').some(r => r.name.includes('/rest/v1/surebet_sessions'))"), "No s'ha de consultar la sessió privada sense JWT"
                page.add_script_tag(path=ROOT/"tests/fixtures/surebet-browser.js")
                assert "Prediccions" in page.title()
                if width > 800:
                    first_tab = page.locator("#tab-btn-novetats")
                    first_tab.focus()
                    page.keyboard.press("ArrowDown")
                    if not args.baseline:
                        assert page.locator("#tab-btn-rankings").get_attribute("aria-selected") == "true"
                for section in SECTIONS + ["combos", "surebets"]:
                    if width <= 800:
                        page.locator("#nav-toggle").click()
                    page.locator("#tab-btn-"+section).click()
                    panel = page.locator("#section-"+section)
                    assert panel.is_visible() and panel.inner_text().strip()
                    assert page.locator(".tab-content:visible").count() == 1
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1"), (width, section)
                    if args.diagnosis and section == "combos":
                        expected_coverage = page.evaluate("""() => {
                          const daily=appData.combos?.DAILY || appData.daily_combos;
                          const date=daily.active_date || daily.date || '';
                          const day=daily.by_date?.[date] || daily;
                          const d=day.diagnostics;
                          return d ? {
                            header:`${Number(d.matches_with_odds)} de ${Number(d.matches_count)} partits amb quotes vàlides`,
                            excluded:(d.excluded_matches || []).length,
                            errors:(d.excluded_matches || []).map(m=>m.fetch_error || m.error).filter(Boolean)
                          } : null;
                        }""")
                        assert expected_coverage, "Cal tenir diagnòstics del dia per validar la cobertura de combinades"
                        panel.locator(".combo-coverage strong").get_by_text(expected_coverage["header"], exact=True).wait_for()
                        disclosure = panel.locator(".combo-coverage details")
                        if expected_coverage["excluded"] and not disclosure.evaluate("d=>d.open"):
                            disclosure.locator("summary").click()
                        assert disclosure.locator("li").count() == expected_coverage["excluded"]
                        if expected_coverage["errors"]:
                            assert any(error in disclosure.inner_text() for error in expected_coverage["errors"])
                    if args.out and width in (390, 1440):
                        args.out.mkdir(parents=True, exist_ok=True)
                        page.screenshot(path=args.out/f"{width}-{section}.png")
                snapshot(page, [])
                assert page.locator(".arb-card:visible").count() == 0
                snapshot(page, [1])
                card = page.locator(".arb-card").filter(has_text="Ucraïna").first
                leg = card.locator(".arb-leg-box").filter(has_text="PAF")
                card.scroll_into_view_if_needed()
                if args.out:
                    card.screenshot(path=args.out/f"{width}-targeta.png")
                leg.locator("summary").click()
                card.locator(".card-calculator summary").click()
                amount = card.locator('[data-sim="amount"]')
                amount.fill("137.50")
                amount.focus()
                amount.press("Home")
                amount.press("ArrowRight")
                old_roi = card.locator("[data-roi]").inner_text()
                page.evaluate("window.qaInput=document.activeElement;window.qaScroll=scrollY")
                snapshot(page, [2,1,3], odd=1.70, reverse=True)
                retained = amount.evaluate("e=>e===window.qaInput && e===document.activeElement")
                if args.baseline:
                    print(width,"baseline input retained:",retained, flush=True)
                else:
                    assert retained and amount.input_value()=="137.50", width
                    assert leg.locator("details").evaluate("d=>d.open")
                    assert card.locator(".card-calculator").evaluate("d=>d.open")
                    assert old_roi != card.locator("[data-roi]").inner_text()
                    assert card.get_by_text("Quotes actualitzades",exact=True).is_visible()
                    assert abs(page.evaluate("scrollY-window.qaScroll")) <= 2
                    amount.press("9")
                    assert amount.input_value() == "1937.50", (width, amount.input_value())
                    # A superseded response cannot bring withdrawn prices back.
                    page.evaluate("applyOpportunityRows([], opportunityRequest-1)")
                    assert card.count() == 1
                if not args.baseline:
                    page.evaluate("""Object.defineProperty(navigator,'clipboard',{configurable:true,
                      value:{writeText:async text=>{window.qaClipboard=text}}})""")
                    card.locator(".btn-copy-arb").click()
                    assert "Ucraïna" in page.evaluate("qaClipboard")
                snapshot(page, list(range(1,21)))
                assert page.locator(".arb-card:visible").count()==20
                if not args.baseline:
                    samples = page.evaluate("""() => Array.from({length:7}, () => {
                      const t=performance.now(); renderArbitrage(); return performance.now()-t;
                    }).sort((a,b)=>a-b)""")
                    print(width,"20 cards median render (ms):",round(samples[3], 1),flush=True)
                    rows = page.evaluate("makeReviewRows({ids:[1,2]})")
                    rows[0]["bookmakers"][0]["verification_status"] = "pending"
                    page.evaluate("rows=>applyOpportunityRows(rows,++opportunityRequest)",rows)
                    assert card.count() == 0
                snapshot(page,[1,2],expired=True)
                assert page.locator(".arb-card:visible").count()==1 and card.count()==0
                if not args.baseline:
                    page.clock.install()
                    snapshot(page,[1])
                    page.clock.fast_forward(46000)
                    assert page.locator(".arb-card:visible").count() == 0
                if not args.baseline:
                    check_contract_cycle(page)
                assert not errors, (width,errors)
                print(width, "OK",flush=True)
                page.close()
            browser.close()
        server.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out",type=Path)
    parser.add_argument("--data",type=Path)
    parser.add_argument("--diagnosis",action="store_true")
    parser.add_argument("--baseline",action="store_true")
    run(parser.parse_args())
