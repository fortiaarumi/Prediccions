# Contracte de surebets del frontend

El frontend consumeix oportunitats agregades de Supabase, no quotes brutes. La visibilitat d'una positiva exigeix un contracte explícit per pota:

1. Almenys dues cases/potes.
2. `verification_status` igual a `confirmed` a **totes** les potes.
3. `captured_at` vàlid, no futur i dins del llindar; `expires_at` no ha vençut.
4. Oportunitat no stale ni sintètica, i camps de mercat coherents.

Els timestamps de captura provenen de la quota observada. `source_updated_at` o l'heartbeat de casa no els substitueixen. Una pota no confirmada amaga la positiva; el filtre de diagnostics indica la raó. Les `NEAR_ARB` es compten separadament.

`web/surebet-markets.js` tracta mercats 1X2/moneyline, handicaps, over/under, totals per equip, props de jugador, doble oportunitat, parell/senar i variants de període. Conserva signes i perspectiva de cada handicap, subjecte de props i línia. Clau o variant desconeguda es manté descriptiva i no es declara equivalent sense evidència. Creuaments 1X2/doble oportunitat són sintètics i exigeixen cobrir totes les sortides. Boosts, límits d'aposta i regla de devolució es propaguen com a metadades; límit desconegut no vol dir il·limitat.

La regressió offline és `tests/fixtures/surebet-cycle.js` (4 positives + 13 `NEAR_ARB`) i `tests/test_monitor_contract.cjs`. Les dades de fixture no s'han publicat. Revisar també `PROJECT_CONTEXT.md` per la causa arrel, migració, cobertura de Playwright i limitacions d'entorn.
