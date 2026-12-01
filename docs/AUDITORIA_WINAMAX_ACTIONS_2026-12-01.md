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

En aquesta fase inicial encara no s'havien validat correspondències estrictes ni IDs compartits; la secció d'addendum més avall documenta la verificació posterior amb competició exacta, equips ordenats i minut UTC exacte. No hi ha cap ID canònic compartit entre bases: es preserva l'ID del proveïdor després de validar els camps del partit.

La captura 1X2 més recent va acabar a les 17:49:50 UTC i va superar el límit estricte de 2 h a les 19:49:44 UTC. En acabar el segon probe (20:19 UTC), ja era obsoleta. No s'ha renovat cap timestamp. Per tant, aquestes quotes són una observació històrica, no quotes vigents.

Els fixtures congelats del 4 de novembre permeten comparar els parsers sobre el mateix estat `PRELOADED_STATE`: les dues capes de validació de PrediccionsLliga accepten l'estructura i SurebetMonitor n'extreu 201 registres de 55 partits (53 amb noms i mercat 1X2 de tres vies). No es conserven els cossos originals de les 25 captures del dia 1, així que no és possible reproduir aquestes 25 respostes byte per byte.

La taula `raw_payloads` de SurebetMonitor és buida. La configuració declara `keep_raw_payloads=true` i existeix `Database.save_raw_payload()`, però la crida apareix als tests i no al camí de producció; les quotes conserven `raw_ref` (hash) però no el cos. El publicador Supabase documenta que envia oportunitats calculades i estat del monitor, no les quotes brutes completes. Les dades SQLite actuals, doncs, no són una font cloud/autònoma per a PrediccionsLliga.

Abans de l'adaptador, el JSON publicat de PrediccionsLliga tenia 8 partits del 2 de desembre i 0 combinades SAFE, SEMI i RISKY. Aquest estat de producció no s'ha modificat; l'addendum següent mostra el replay experimental offline que fa servir la captura local.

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

No s'ha fet cap canvi al scraper de producció, a la frescor, al model matemàtic ni als algorismes de combinades. No s'ha modificat SurebetMonitor, cap taula de Supabase, `main` ni cap desplegament. La recuperació autònoma del feed d'Actions continua pendent d'un contracte d'endpoint/payload verificable; l'adaptador experimental offline queda documentat a continuació.

## Validació

- 47 proves offline de `test_winamax_action_diagnostic.py`, `test_winamax_scraper_diagnostics.py`, `test_winamax_partial_feed.py` i `test_winamax_freshness_policy.py`: superades.
- `py_compile` i execució local amb `--help`: superades; aquesta comprovació no fa cap petició a Winamax.
- YAML del workflow: parsejat correctament; `actionlint` no estava instal·lat.
- El run correcte va pujar només l'artefacte JSON sanititzat; no es conserva el cos.

## Addendum: adaptador read-only i replay històric

Després de retirar el workflow diagnòstic, s'ha implementat `adapters/winamax_surebet_sqlite.py` com a adaptador experimental, sense escriptures. La connexió SQLite usa `mode=ro` i `query_only`; la consulta de snapshots filtra explícitament `bookmaker='winamax' AND sport='soccer'`. Com que `odds_snapshots` no té `run_id`, l'adaptador associa cada fila al run explícit només si l'interval és vàlid i no se solapa amb cap altre run Winamax. Rebutja timestamps ingènus, runs fallits i intervals ambigus.

Per a cada partit, la identitat es comprova amb competició exacta, parell local/visitant ordenat amb àlies revisats per competició i minut UTC exacte. Les 63 correspondències són úniques i verificades amb aquests criteris; cada resultat conserva l'ID d'esdeveniment Winamax. El catàleg `events` és mutable i no està versionat per snapshot: el report ho marca i preserva `last_seen_at`, ID de snapshot, timestamp original, `raw_ref`, `market_id` i `selection_id`. Els duplicats idèntics no dupliquen una selecció; els conflictes rebutgen el grup. No s'arrosseguen seleccions absents d'una captura anterior.

La captura 283 (1 de desembre, 17:49:43–17:49:50 UTC) s'ha llegit amb el rellotge històric explícit `2026-12-01T18:00:00+00:00`. El report llegí 4.259 files de snapshots de futbol i verificà:

| Competició | Correspondències úniques | 1X2 complet, actiu i fresc |
| --- | ---: | ---: |
| Premier League | 10/10 | 10/10 |
| Serie A | 10/10 | 10/10 |
| LaLiga | 10/10 | 10/10 |
| EFL Championship | 12/12 | 12/12 |
| Bundesliga | 9/9 | 9/9 |
| Ligue 1 | 9/9 | 9/9 |
| LaLiga Hypermotion | 3/3 | 3/3 |
| **Total** | **63/63** | **63/63** |

La cobertura de mercats de les 63 fixtures és més limitada que la cobertura d'esdeveniments:

| Mercat necessari | Grups complets i frescos dels 63 partits |
| --- | ---: |
| 1X2 | 63/63 |
| Doble oportunitat | 0/63 |
| Gols over/under 2,5 | 0/63 |
| BTTS | 0/63 |
| Targetes | 0/63 |
| Córners | 0/63 |

En tot el run hi ha 1.014 esdeveniments amb 1X2 actiu complet (3.048 files), dos esdeveniments 1X2 suspesos (6 files) i només algunes línies de gols 4,5–7,5. No hi ha línia de gols 2,5, doble oportunitat, BTTS, targetes ni córners; les files `OTHER` no es reinterpreten com a mercats del model.

`scripts/replay_winamax_surebet.py` connecta les quotes importades a les funcions existents de valor i combinades sense canviar-ne les fórmules. El report és `historical_replay_only=true`, `publishable=false`, no desa fitxers i no modifica `web/data/data.json`, `data/laliga.db`, Supabase ni SurebetMonitor.

Resultat del replay sobre les 63 fixtures, sempre a l'instant històric indicat:

- 79 seleccions 1X2 amb EV positiu segons `ValueBetEngine.calculate_market_value`; 6 corresponen als partits del 2 de desembre.
- El 2 de desembre (8 partits de Premier League): 2 SAFE a quotes combinades 2,04 i 2,77; 2 SEMI a 10,12 i 10,29; 2 RISKY a 29,22 i 30,16. Compleixen els intervals existents 2–3, 9–11 i 29–31.
- Per jornada real s'han generat 2/2/2 a Bundesliga J12, Championship J19, LaLiga Hypermotion J13, LaLiga J15, Ligue 1 J13, Premier League J13 i Serie A J14, excepte Hypermotion J13 (3 partits), que permet 1 SAFE, 2 SEMI i 0 RISKY. El motor retorna els resultats parcials sense forçar-ne cap.
- Per dies amb 1 partit no hi ha combinades. Els dies 7 i 9 de desembre tampoc assoleixen totes les categories; el motor conserva les seves sortides parcials.

La base de SurebetMonitor continua sense una captura nova: l'últim run és el 283 i el timestamp màxim de futbol continua sent 17:49:44 UTC. En l'hora actual de la verificació ja supera el màxim de frescor de 2 hores. Per tant, cap resultat del replay és publicable ni es tracta com a quote actual.

## Viabilitat d'un refresc de quotes cada 60 minuts

El workflow diari actual només existeix a `main`; executa els tres cron `23 6,13,22 * * *`, limita el job a 25 minuts i usa el grup de concurrència `daily-pipeline` amb `cancel-in-progress: false` i `queue: max`. Després del càlcul, desa la base local, l'estat i el JSON web en un únic commit. Si `main` canvia amb dades/codi/configuració durant el càlcul, la política de push bloqueja el rebase automàtic. Aquest control evita publicar dades calculades sobre una base que ja ha canviat.

Una separació en un workflow horari és tècnicament viable quan hi hagi un feed vàlid i autoritzat, amb aquest disseny:

1. Llegir la versió més recent de `main` quan s'adquireix el runner i no executar cap predictor/rànquing.
2. Recuperar una captura, preservar el seu timestamp real i validar identitat, esquema i frescor de 2 hores.
3. Actualitzar només les quotes dels partits existents i recalcular-hi valor/combinades amb el model ja desat.
4. Compartir `concurrency.group: daily-pipeline` amb el workflow diari. Mantenir `cancel-in-progress: false`; la concurrència per defecte permet workflows simultanis i un grup només protegeix entre workflows quan comparteixen la mateixa clau ([concurrència d'Actions](https://docs.github.com/en/actions/concepts/workflows-and-actions/concurrency)).
5. Validar que el model no ha avançat abans d'escriure; preparar tots els artefactes, validar-los i publicar-los en un únic commit. Si el commit base o l'esquema han canviat, tornar a llegir i recalcular o fallar tancat, mai empènyer una còpia antiga de `data.json`.

Un cron `23 * * * *` faria 24 invocacions diàries (aprox. 720 al mes) i evitaria el minut `:00`. GitHub pot retardar o descartar execucions programades en períodes de càrrega; el workflow ha de confiar en timestamps de captura i seguir excloent quotes quan superin 2 hores ([schedule i retards](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)). Aquest repositori és públic i usa runners GitHub-hosted estàndard; aquest ús d'Actions és gratuït segons la política vigent ([billing d'Actions](https://docs.github.com/en/actions/concepts/billing-and-usage)). Caldrà conservar runners i fonts sense cost per complir la prohibició de crèdits/APIs de pagament.

Els runners hosted són efímers. La cache `pip` actual redueix baixades de dependències però no és persistència de snapshots; GitHub descriu la cache per a dependències i artefactes de job, i recomana que el job pugui regenerar-los quan no hi ha cache ([cache d'Actions](https://docs.github.com/en/actions/concepts/workflows-and-actions/dependency-caching)). SurebetMonitor local tampoc és accessible de manera autònoma des del runner. La persistència compartida del feed s'hauria de dissenyar sense Supabase actiu en aquesta fase, i qualsevol retard o captura absent ha de deixar les quotes marcades com a obsoletes.

**Decisió:** no s'ha creat el workflow horari. El transport d'Actions provat retorna un payload sense partits, i el snapshot local és temporal i ara caducat. Afegir un cron en aquest estat només repetiria peticions sense obtenir dades útils. La separació es pot implementar quan hi hagi un contracte de feed admès i verificable; el codi nou d'aquesta fase queda limitat a l'adaptador local read-only i al replay offline.

## Proves després de l'adaptador

- 12 proves noves de `tests/test_winamax_surebet_adapter.py`: superades.
- 1 prova nova de `tests/test_winamax_surebet_replay.py`: superada.
- Replay complet amb captura real 283 i rellotge explícit: 63/63 correspondències, 63 grups 1X2 frescos a l'instant històric i cap fallada de mapatge a les prediccions.
- Suite completa offline final: 760 passades, 2 omeses. La primera passada va tenir una fallada intermitent del test de servidor mock local; la prova aïllada i les dues passades completes posteriors van passar.
