# Auditoria Winamax i GitHub Actions — 1 de desembre de 2026

## Diagnòstic d'Actions

Run de diagnòstic: [46728457476](https://github.com/fortiaarumi/Prediccions/actions/runs/46728457476), branca `codex/audit-winamax-combos-2026-12-01`, commit `2dff419`. Ha fet una sola petició GET a l'URL de futbol configurada pel scraper. No ha seguit redireccions, no ha repetit la petició i no ha rebut HTTP 403.

| Camp | Resultat |
| --- | --- |
| HTTP / Content-Type | `200` / `text/html; charset=utf-8` |
| Cos descomprimit / bytes transferits | `30.301` / `8.063` |
| SHA-256 | `e285a3727a26625f7ae80d72ff647bef9ecdcc9c2eddf6a66d4e7faf40abeec2` |
| URL final / redireccions | `https://www.winamax.es/apuestas-deportivas/sports/1` / cap |
| `PRELOADED_STATE` | present |
| Descodificació | `missing_matches_key` |
| Claus arrel | `browser`, `cc`, `events`, `notifications`, `terms` |
| Tipus de `events` | booleà; no és un índex de partits |
| Validació del feed | no executada perquè manca `matches` |
| Etapa de fallada | extracció/esquema del payload (`matches_schema`), després d'un transport HTTP correcte |

El cos complet no s'ha guardat ni adjuntat. L'artefacte de set dies conté només metadades redacted. Configuració efectiva: Python 3.12.16, curl 8.18.0, Chrome 124 com a User-Agent, `Accept-Language: es-ES,es;q=0.9`, timeout de connexió 5 s i total 15 s, antiguitat màxima 2 h, desviació futura 300 s, acceptació de feed parcial desactivada i diagnòstic shadow activat.

El codi/configuració local de SurebetMonitor també fa descobriment dinàmic i consulta `/apuestas-deportivas/sports/1` amb el mateix User-Agent i `Accept-Language`; les seves 25 captures correctes provenen, però, del runtime local. Això indica una diferència de resposta entre runtimes per a una petició equivalent, no prova un bloqueig ni n'identifica la causa. El `PRELOADED_STATE` del runner és diferent del fixture de futbol que tots dos parsers saben processar.

El primer run (`46728002097`, commit `b543481`) no va arribar a la font: el script no trobava el paquet `scraper` perquè s'executava des de `scripts/`. El correu rebut a les 20:36 hora peninsular correspon a aquest run, que va acabar a les 19:35:53 UTC. El run `46728457476` (commit `2dff419`) va ser el primer amb una petició real; va consultar la ruta genèrica una vegada i va obtenir `missing_matches_key`.

Després de trobar al scraper històric la ruta de categoria LaLiga `32`, el run controlat `46736297262` (commit `c6a3df2`) va consultar una sola vegada `https://www.winamax.es/apuestas-deportivas/sports/1/32`. Va rebre HTTP 200, HTML de 30.334 bytes (8.059 bytes transferits), sense redireccions, amb `PRELOADED_STATE` però sense la clau `matches` (`missing_matches_key`). SHA-256: `5a93412aa499d7e543e6708de7ffd9df576fb4c462841eb340f5dec1f8699241`. La resposta és inutilitzable per a la ingesta i no s'han fet més peticions.

El workflow temporal s'ha desactivat a GitHub (`disabled_manually`) i s'elimina d'aquesta branca. Per tant, cap push futur a la branca d'auditoria pot iniciar una petició diagnòstica. El workflow diari no s'ha modificat ni s'ha tornat a executar.

## Captures i cobertura offline

La SQLite local de SurebetMonitor conté 25 runs Winamax `ok` el dia 1, entre les 09:03:47 i les 17:49:43 UTC: 58.378 esdeveniments observats, 240.013 registres desats i 477.973.249 bytes transferits. L'última captura es va completar a les 17:49:50 UTC.

En aquesta última captura hi ha 1.014 esdeveniments de futbol amb les tres seleccions 1X2 actives i preu decimal superior a 1. La correspondència offline per competició, equips/àlies i inici de partit troba un candidat amb 1X2 complet per als 63 partits de les alertes de PrediccionsLliga:

| Competició | Candidats amb 1X2 complet |
| --- | ---: |
| Premier League | 10/10 |
| Serie A | 10/10 |
| LaLiga | 10/10 |
| EFL Championship | 12/12 |
| Bundesliga | 9/9 |
| Ligue 1 | 9/9 |
| LaLiga Hypermotion | 3/3 |

No he validat identificadors d'esdeveniment compartits entre bases: són correspondències per nom, competició i hora, amb traduccions i àlies. Són evidència forta de cobertura de la captura, però no un mapa d'IDs canònic entre bases de dades. Els 10 partits de Serie A també tenen candidat complet; la manca inicial de coincidències provenia de l'estratègia de correspondència, no d'una absència a aquesta captura.

La captura 1X2 més recent va acabar a les 17:49:50 UTC i va superar el límit estricte de 2 h a les 19:49:44 UTC. En acabar el segon probe (20:19 UTC), ja era obsoleta. No s'ha renovat cap timestamp. Per tant, aquestes quotes són una observació històrica, no quotes vigents.

Els fixtures congelats del 4 de novembre permeten comparar els parsers sobre el mateix estat `PRELOADED_STATE`: les dues capes de validació de PrediccionsLliga accepten l'estructura i SurebetMonitor n'extreu 201 registres de 55 partits (53 amb noms i mercat 1X2 de tres vies). No es conserven els cossos originals de les 25 captures del dia 1, així que no és possible reproduir aquestes 25 respostes byte per byte.

La taula `raw_payloads` de SurebetMonitor és buida. La configuració declara `keep_raw_payloads=true` i existeix `Database.save_raw_payload()`, però la crida apareix als tests i no al camí de producció; les quotes conserven `raw_ref` (hash) però no el cos. El publicador Supabase documenta que envia oportunitats calculades i estat del monitor, no les quotes brutes completes. Les dades SQLite actuals, doncs, no són una font cloud/autònoma per a PrediccionsLliga.

Per al 2 de desembre, el JSON publicat de PrediccionsLliga té 8 partits i 0 combinades SAFE, SEMI i RISKY. Indica que s'avaluaran el dia dels partits. La captura de SurebetMonitor contenia 1X2 per als 8, però no s'ha importat al pipeline de PrediccionsLliga ni s'han generat combinades amb ella.

## Freqüència, persistència i cost

El workflow diari configura tres cron (`06:23`, `13:23` i `22:23` UTC), però l'historial dels 31 dies fins a l'1 de desembre mostra 62 runs programats: 29 dies amb dos, un dia amb tres i un dia amb un. La separació mediana entre runs és 11,87 h i la màxima 15,96 h. Amb el límit de frescor de 2 h, dues captures diàries només poden cobrir fins a 4 h de cada dia; tres captures ideals, fins a 6 h. No s'ha ampliat el límit.

El runner és net entre execucions. `setup-python` conserva la memòria pip, però no hi ha `actions/cache` per a quotes Winamax; l'step final només desa `data/laliga.db`, `data/pipeline_state.json`, `data/changelog.json` i `web/data/data.json`. Les cinc caches de torneig versionades a `data/` són del 7–9 de novembre i no es publiquen amb cada run. Una cache d'Actions podria conservar un snapshot amb el seu timestamp original, però no solucionaria els intervals observats de 11–16 h i no el faria fresc. Els cache hits i `restore-keys` poden tornar una còpia anterior, així que la frescor continua depenent del timestamp desat i no del moment de restaurar ([guia de cache d'Actions](https://docs.github.com/en/actions/concepts/workflows-and-actions/dependency-caching)). No s'ha afegit persistència perquè no milloraria la cobertura fresca amb la programació actual.

El repositori és públic. L'API d'Actions informa 0 ms facturables per al run diari mostrat (199 s de durada) i per al diagnòstic (34 s); les execucions estàndard allotjades són gratuïtes als repositoris públics ([ús i facturació](https://docs.github.com/en/actions/concepts/billing-and-usage)).

## Alternatives i decisió

| Alternativa | Evidència i límits | Decisió |
| --- | --- | --- |
| A. Reparar el scraper de PrediccionsLliga | El transport funciona; l'URL actual retorna HTML amb un estat sense `matches`. Cal identificar un contracte de feed admès abans de canviar endpoint o ingesta. | Prioritat, però sense canviar l'endpoint a partir d'una sola resposta de shell. |
| B. Reutilitzar parser/normalització de SurebetMonitor | Els fixtures comuns es processen correctament; no hi ha proves que el parser sigui el bloqueig del run actual, perquè la resposta no conté matches. | No portar parsers encara; evitar duplicar lògica sense evidència d'incompatibilitat. |
| C. Llegir captures actuals de SurebetMonitor | Hi ha cobertura recent de 63/63 al disc local, però no hi ha cossos originals ni font cloud amb tots els mercats; dependria del PC i del seu SQLite. | No compleix l'autonomia requerida. |
| D. Arquitectura híbrida | Podria escollir per integritat i timestamp entre fonts independents, però caldria una font cloud de snapshots, deduplicació i validació per selecció. Les taules actives no s'han de modificar en aquesta fase. | Opció futura; no implementada ni requerida per resoldre el diagnòstic d'avui. |

No s'ha fet cap canvi al scraper de producció, a la frescor, al model matemàtic ni als algorismes de combinades. No s'ha modificat SurebetMonitor, cap taula de Supabase, `main` ni cap desplegament. La correcció funcional queda pendent d'un contracte d'endpoint/payload verificable sense repetir aquesta petició.

## Validació

- 47 proves offline de `test_winamax_action_diagnostic.py`, `test_winamax_scraper_diagnostics.py`, `test_winamax_partial_feed.py` i `test_winamax_freshness_policy.py`: superades.
- `py_compile` i execució local amb `--help`: superades; aquesta comprovació no fa cap petició a Winamax.
- YAML del workflow: parsejat correctament; `actionlint` no estava instal·lat.
- El run correcte va pujar només l'artefacte JSON sanititzat; no es conserva el cos.
