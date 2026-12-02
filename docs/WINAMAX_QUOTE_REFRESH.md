# Refresc local persistent de quotes Winamax

## Comanda habitual

Des de l'arrel de PrediccionsLliga, una sola comanda detecta l'últim run Winamax correcte, comprova'n la frescor, construeix el snapshot en memòria, verifica les correspondències i calcula el pla amb els motors existents:

```powershell
python scripts/refresh_winamax_quotes.py
```

El mode per defecte és sempre dry-run. No escriu la base de dades local, `web/data/data.json`, Supabase ni Vercel. El resum inclou cobertura, partits associats, mercats complets, antiguitat màxima de les quotes, apostes de valor, combinades i motius dels partits/grups descartats.

Per importar explícitament a l'estat local persistent i exportar el JSON local amb reemplaçament atòmic:

```powershell
python scripts/refresh_winamax_quotes.py --persist-local
```

Aquest mode exigeix una captura fresca i identitats verificades. Escriu primer el snapshot al magatzem privat local i després actualitza `web/data/data.json`. No fa commit, push ni deploy. Si l'exportació no es pot completar, la captura continua guardada i queda pendent de projecció; el següent pipeline local la pot exportar. No executis aquesta opció amb dades que no estiguis autoritzat a conservar.

Si SurebetMonitor és en una altra ubicació, defineix `SUREBETMONITOR_DB` o passa `--surebet-db`. Per desar un informe fora de l'arbre públic, es pot afegir `--report "$env:TEMP\winamax-refresh-report.json"`.

La captura s'ha d'obtenir amb el funcionament ordinari i autoritzat del monitor. PrediccionsLliga no fa cap petició a Winamax, MoviOdds ni altres cases:

```powershell
Set-Location 'C:\Fortia\Personal\SurebetMonitor'
python scripts/run_scraper.py winamax --once --save
Set-Location 'C:\Fortia\Personal\PreddicionsLliga'
python scripts/refresh_winamax_quotes.py
```

El punt d'entrada rebutja iniciar-se si la base de dades indica un run Winamax actiu. No executa cap altra casa.

## Frontera entre persistència local i núvol

El sidecar SQLite és a l'ordinador local i està ignorat per Git. Un runner net de GitHub Actions no el rep ni el pot llegir; el flux `.github/workflows/daily_pipeline.yml` només conserva `data/laliga.db`, estat, changelog i `web/data/data.json`. Per tant, una importació local no es converteix en persistència compartida pel fet de publicar `data.json`.

Si el runner no troba quotes fresques en la captura directa, l'exportador pot recuperar valors del `data.json` anterior només com a còpia desconeguda/obsoleta. Aquests valors no són elegibles per a apostes de valor. Les combinades congelades provenen de la base `data/laliga.db`; el refresc local independent només actualitza `data.json`, així que les combinades que només s'hagin generat en aquell export poden ser substituïdes pel següent pipeline. No s'ha de comptar amb el JSON publicat com a magatzem durador de quotes o combinades locals.

Per compartir persistència entre l'ordinador i GitHub Actions, l'opció compatible amb la infraestructura actual és un magatzem nou i separat dins del mateix projecte Supabase, amb upsert transaccional per partit/mercat i timestamp d'origen, procedència, `source_capture_id` i estats explícits. El runner llegiria una generació consistent i només faria fallback a grups amb menys de dues hores; una captura invàlida no esborraria cap grup vàlid i un tombstone fresc `suspended`/`removed` sí que el retiraria. Això requereix una taula o espai d'emmagatzematge nou, polítiques d'accés i una migració; cap taula activa s'ha modificat ni s'ha desplegat aquesta arquitectura. Reutilitzar el projecte no afegeix necessàriament un servei de pagament, però l'absència de cost només es pot confirmar contra el pla i l'ús actuals de Supabase.

La viabilitat tècnica no concedeix drets de redistribució. Fins a tenir autorització per publicar preus i metadades de Winamax, el magatzem compartit i l'export públic no s'han d'habilitar per a aquestes quotes.

## Persistència i coherència

La font de veritat de les importacions és el sidecar SQLite local `data/winamax_quote_store.sqlite3`, ignorat per Git. No reutilitzem la base activa `data/laliga.db`, que guarda partits/rànquings/combinades i no té una taula de captures de quotes. Un sidecar evita canviar-ne l'esquema compartit amb el pipeline diari i separa clarament les quotes privades importades. SQLite proporciona transaccions, unicitat per `source_capture_id` i run, lectura concurrent consistent i un comptador de generacions.

Cada fila conserva el snapshot d'origen, ID i interval del run, procedència, identitat del partit, `raw_ref`, IDs de files de SurebetMonitor, odds i timestamps originals per selecció. El fingerprint d'idempotència utilitza els fets d'origen, no l'hora de generació de l'informe ni els camps derivats de frescor. El mateix run no es duplica ni pot canviar de contingut sota el mateix ID.

Les quotes es tornen a validar en cada lectura i caduquen després de dues hores; s'admeten com a màxim cinc minuts de desviació futura. Per mercat/partit guanya el grup fresc amb el timestamp més recent. Un grup amb timestamps empatats però contingut diferent queda rebutjat. Les captures noves no esborren mercats absents: l'últim grup actiu anterior continua elegible fins que caduqui. Un estat `suspended` o `removed` només retira el grup si la captura nova ho registra explícitament i és completa, identificable i fresca.

El refresc persistent i el pipeline diari llegeixen el mateix magatzem validat. Si la captura directa del pipeline és invàlida/no disponible, el scraper local conserva el grup importat mentre encara sigui fresc i registra l'últim intent directe als diagnòstics. Quan caduca, deixa de ser elegible; no es torna a presentar com a quota actual.

SQLite és la font duradora i `data.json` n'és una projecció. Es confirma primer la transacció SQLite, després es reemplaça el JSON amb bloqueig exclusiu, verificació SHA-256 i `os.replace`; finalment es marca la generació exportada. Si s'interromp el procés entre persistència i exportació, la generació queda pendent i es pot reconstruir des del magatzem. Si un altre escriptor canvia el JSON, el compare-and-swap falla sense sobreescriure'l. L'exportador diari també usa el mateix reemplaçament atòmic i confirma la generació només després de l'escriptura.

## Validació, valor i combinades

- Les correspondències requereixen competició, equips en ordre i inici UTC exacte validats per la font. No es fan associacions aproximades.
- Només entren grups complets, actius i amb totes les seleccions requerides; els timestamps originals es conserven i la dispersió interna màxima acceptada és un minut, per permetre les insercions de seleccions consecutives al mateix `raw_ref`.
- Cada grup conserva el `raw_ref` i els timestamps de la resposta d'origen. Grups 1X2, totals, córners o targetes obtinguts en respostes diferents poden tenir timestamps diferents; no es força un únic timestamp per run. La captura real run 292 només contenia 1X2 amb un timestamp comú, així que la variació entre mercats s'ha validat pel codi d'agrupació i els fixtures de regressió, no per aquell run.
- Les apostes de valor es recalculen amb les probabilitats ja exportades. No es recalcula el model.
- Les combinades reben únicament mercats Winamax dels IDs de captura verificats per cada partit. Quotes d'altres cases es poden mantenir al registre visible però s'exclouen de l'engine de combinades.
- Les combinades del dia només es regeneren per a la data actual si encara no ha començat; les combinades de jornada es regeneren només si cap partit de la jornada no ha començat.
- Les quotes més antigues no substitueixen captures vigents més recents. Els mercats absents no es tracten com a retirada.
- No s'escriuen taules actives de Supabase, no s'activa cap cron, i no es modifica el model ni l'algoritme matemàtic de combinades.

## Privacitat i publicació

El permís per executar localment el scraper autoritzat i llegir la seva base de dades no implica per si sol autorització per redistribuir captures, preus, IDs de mercat ni historial brut. Fins que hi hagi autorització explícita per compartir aquestes dades, mantén el sidecar, els snapshots, els informes i els `data.json` refrescats només en local. El fitxer `data/winamax_quote_store.sqlite3*` és ignorat per Git. No facis `git add -f`, commit, push ni deploy d'aquests artefactes. Les proves utilitzen fixtures sintètiques a directoris temporals i no s'han de publicar.

El codi i la documentació del mecanisme es poden revisar a la branca d'auditoria; cap captura real ni fixture de prova forma part del canvi. Un deploy web continua sent un acte separat i no forma part de `--persist-local`.

## Proves de regressió

```powershell
python -m pytest -p no:cacheprovider tests/test_persistent_quote_store.py tests/test_quote_refresh.py -q
python -m pytest -p no:cacheprovider
```

La suite cobreix importació idempotent, preservació de timestamps/procedència, substitució per run vàlid més recent, rebuig de captures antigues, expirar als 2 h, persistència de quotes davant payload invàlid, retirada explícita conservadora, generació de combinades del dia/jornada i aïllament de quotes Winamax.
