# PrediccionsLliga — context del contracte SurebetMonitor

Actualitzat el 2026-12-04. Aquest document registra només la integració de surebets; no descriu ni canvia el pipeline de prediccions o combinades.

## Contracte positiu i frescor

- Una fila `SUREBET` només és elegible al web si porta almenys dues potes i **cada** pota té `verification_status: "confirmed"`. Una comprovació positiva de quotes ha de precedir aquesta marca al monitor. La web no converteix camps absents en confirmació.
- Les potes han d'incloure casa, selecció, quota i `captured_at`; `source_updated_at` i `last_success` són metadades i no substitueixen el timestamp de captura per pota. El frontend rebutja timestamps absents, futurs o fora de la finestra, oportunitats caducades, stale o sintètiques, i mercats amb camps contradictoris.
- La vista remota limita les files a les oportunitats vigents; la targeta torna a comprovar frescor i `expires_at` en cada actualització. L'edat de captura és diferent del temps des de l'últim cicle. No s'utilitza l'edat d'una fila com a prova de confirmació.
- Les `NEAR_ARB` es mostren al panell de marge estret i no es compten com a positives. Una marca de verificació de l'oportunitat no s'hereta entre potes.

## Mercats i imports

`web/surebet-markets.js` normalitza les claus `1X2`, `MONEYLINE`, `HANDICAP`, `OVER_UNDER`, `PLAYER_PROP`, `DOUBLE_CHANCE`, `ODD_EVEN` i `MARKET_OTHER`, amb períodes i variants com `ft`, `1h`, `q3`, `set_2`, `incl_ot` i `dnb`. Interpreta línies positives, negatives, decimals i zero; no inverteix signes d'hàndicap sense identificar la perspectiva del participant. Els totals per equip i els props mantenen subjecte i selecció. La línia o variant desconeguda es pot descriure, però no valida una equivalència d'arbitratge.

Els creuaments de doble oportunitat són sintètics i només es calculen amb les tres sortides 1/X/2 compatibles del mateix mercat. Detecció de boost, límit màxim i import mínim/màxim són metadades de cada pota; no s'interpreten imports desconeguts com a il·limitats. Els mercats amb push/devolució requereixen regles compatibles i poden no donar un retorn garantit.

## Supabase i migració

- El client consulta `v_active_surebets` i l'estat `surebet_monitor_state`; no consulta quotes brutes. El rol `anon` no té lectura de quota ni de dades protegides; la lectura d'agents autenticats continua restringida per RLS.
- `migrations/010_safe_partial_monitor_cycles_and_shared_quota.sql` i la còpia CLI `supabase/migrations/20261204120000_safe_partial_monitor_cycles_and_shared_quota.sql` són idèntiques. El 2026-12-04 el dry-run de producció va proposar només aquesta migració i `migration list` va confirmar `20261204120000` aplicada a `pxgaxqpuqbayhufestmv`.
- La migració estableix topall mensual 500 i tall preventiu compartit 480 sense reiniciar comptadors. `publish_monitor_cycle` conserva oportunitats omeses quan el cicle és buit o alguna casa implicada no declara estat `active`; només marca obsoletes les omissions cobertes per un cicle completament actiu. Això manté compatibilitat amb RPC i rols existents.
- Lectura remota posterior: desembre 2026, `internal_used=39`, `external_used=0`, `api_reported_used=null`, `shared_quota_verified=false`. Aquests valors no demostren l'ús global de l'API.

## Causa i regressió

Els 17 registres històrics de l'exemple eren 4 `SUREBET` i 13 `NEAR_ARB`; la vista SQL no seleccionava el bloc visual i no demostrava que les positives tinguessin confirmació. Les positives històriques tenien potes sense `verification_status: "confirmed"`; el frontend ja les filtrava correctament. També s'han observat potes positives amb 61–225 s d'edat, fora del llindar visual de 60 s. La vista remota consultada ja no contenia oportunitats actives perquè havien caducat o excedit la finestra de 30 minuts. No es van publicar fixtures a producció.

`tests/fixtures/surebet-cycle.js` conté offline 4 positives confirmades i 13 quasi-arbitratges, inclosos 1X2, totals de futbol, punts de primera meitat i prop de jugador. `tests/test_monitor_contract.cjs` comprova filtre, comptadors, caducitat, duplicats, dos agents, RPC/migracions i permisos. Es va passar Playwright amb fixtures locals a 390, 768, 1024, 1440 i 1920 px, sense crides externes.

## Desplegament i rollback

Estat final verificat el 2026-12-04: Supabase aplicat; PR [#12](https://github.com/fortiaarumi/Prediccions/pull/12) integrada a `main` pel commit `33bbc3efd06e9a16ab5f022f343820c60217b725` (squash de `ca9a844`). El check de Vercel és `success`, el web de producció retorna HTTP 200 i `web/app.js` servit coincideix byte a byte amb el mateix fitxer de `main` (SHA-256 `8424a7b9ee9f258c4ccef004c159cc2f0d8ee1b32aa064c47d48d4eaf3a7d452`). La consulta remota de `v_active_surebets` va retornar 0 files en aquell moment; per tant, les positives s'han validat amb fixtures offline, no amb una surebet real activa.

Per revertir el web, revertir el commit de codi i desplegar el revert. Per recuperar el contracte SQL, fer una nova migració compensatòria revisada; no esborrar files ni executar `db reset`. La migració quota més restrictiva es pot mantenir com a protecció encara que es faci rollback del frontend.

## Verificació i límits

- Node: 28/28 proves de contracte i notificacions superades; `git diff --check` net abans d'afegir aquesta documentació.
- Suite completa frontend a la worktree: 754 superades, 23 fallades, 2 omeses i 1 error. Les fallades observades depenen de dades locals ignorades absents, ChromeDriver, sockets locals bloquejats, un resultat extern de Flashscore i DNS de Supabase; no equivalen a un baseline comparable del mateix entorn.
- El replay visual utilitza fixtures sintètiques; no valida una surebet real activa. Cap crèdit MoviOdds ni servei de pagament consumit/contractat en aquesta tasca. L'ús real compartit d'API no s'ha pogut verificar.
