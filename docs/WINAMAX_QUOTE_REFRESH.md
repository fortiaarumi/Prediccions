# Refresc local de quotes verificades

## Components

- `adapters/winamax_surebet_sqlite.py` llegeix una sola execució Winamax de SurebetMonitor amb SQLite en mode `ro` i associa els partits per competició, equips en ordre i minut UTC exacte.
- `scripts/build_surebet_quote_snapshot.py` transforma aquesta lectura en un snapshot local normalitzat. No consulta Winamax ni escriu al fitxer de dades actiu.
- `adapters/quote_refresh.py` valida el format compartit `prediccions.validated-odds-capture/v1`, prepara les quotes, el valor de les apostes i les combinades amb els motors existents, i retorna un pla sense mutar l'entrada.
- `scripts/refresh_quotes_from_snapshot.py` ofereix `--dry-run` i `--apply` explícits per consumir snapshots de qualsevol font que pugui demostrar la seva captura i identitat.

No hi ha cap cron nou ni cap dependència de SurebetMonitor al pipeline autònom. La font futura haurà d'entregar el mateix format validat.

## Dry-run local des d'una captura existent

PowerShell:

```powershell
# Executar un cicle normal del scraper Winamax autoritzat, dins SurebetMonitor.
Set-Location 'C:\Fortia\Personal\SurebetMonitor'
python scripts/run_scraper.py winamax --once --save

# Llegir, en mode només lectura, l'última execució Winamax correcta.
$runId = @'
import sqlite3
db = r'C:\Fortia\Personal\SurebetMonitor\data\surebetmonitor.db'
conn = sqlite3.connect('file:' + db + '?mode=ro', uri=True)
conn.execute('PRAGMA query_only=ON')
row = conn.execute("SELECT id FROM scraper_runs WHERE bookmaker='winamax' AND status='ok' ORDER BY id DESC LIMIT 1").fetchone()
print(row[0] if row else '')
conn.close()
'@ | python -
$runId = $runId.Trim()

# Construir el snapshot amb l'id retornat i preparar el pla sense escriure dades actives.
Set-Location 'C:\Fortia\Personal\PreddicionsLliga'
$snapshot = Join-Path $env:TEMP 'winamax-validated-snapshot.json'
python scripts/build_surebet_quote_snapshot.py `
  --database 'C:\Fortia\Personal\SurebetMonitor\data\surebetmonitor.db' `
  --run-id $runId `
  --snapshot-out $snapshot
python scripts/refresh_quotes_from_snapshot.py `
  --snapshot $snapshot `
  --target-data 'web/data/data.json' `
  --dry-run
```

El pla indica partits actualitzables, grups rebutjats, apostes de valor recalculades, combinades regenerades, hash del fitxer de destinació i confirma `writes_performed: false`. Aquest és el procediment autoritzat actual. El CLI també ofereix `--apply`, però només escriu `web/data/data.json`; com que el pipeline diari no desa aquestes quotes a la base de dades, no executis `--apply` fins que hi hagi persistència duradora validada (vegeu «Persistència respecte del pipeline diari»).

## Validacions i límits

- Només s'accepten mercats complets i actius amb el conjunt exacte de seleccions requerit. Cada grup ha de tenir un `capture_id`, un `raw_ref` coherent i timestamps originals idèntics per a totes les seleccions.
- La frescor màxima és dues hores, amb fins a cinc minuts de desviació futura. El snapshot també ha de ser actual en el moment d'aplicar-lo.
- La correspondència exigeix una única predicció objectiu, competició idèntica, equips en ordre i identitat de partit validada. No es fan associacions aproximades.
- Una quota Winamax existent amb un timestamp igual o posterior es conserva. Les quotes de les altres cases i els seus millors preus es mantenen.
- Només s'actualitzen mercats presents a la captura. El valor es calcula amb probabilitats ja exportades; no s'executa el model predictiu.
- Les combinades només consumeixen mercats Winamax del mateix `source_capture_id`, i només es regeneren abans que comenci la jornada/data.
- `--apply` comprova que el JSON no hagi canviat després del dry-run i usa un bloqueig exclusiu i reemplaçament atòmic. No actualitza Supabase ni fa deploy.
- Els snapshots marcats `historical_replay_only` no es poden refrescar.
- Les combinades reben només seleccions Winamax etiquetades amb el `source_capture_id` actual; altres cases es conserven al match exportat, però no arriben a l'engine de combinades d'aquest refresc.

## Persistència respecte del pipeline diari

`--apply` només reemplaça `web/data/data.json`; no desa quotes a `data/laliga.db`. Aquesta base de dades conserva partits i combinades, però no una taula de snapshots de quotes. El pipeline diari reconstrueix `data.json` des de la base de dades i les quotes recollides pel seu propi cicle, i després publica aquests fitxers des de `main`. Per tant, una aplicació local del JSON no és durable i una execució diària posterior pot reemplaçar-la.

Fins que hi hagi una persistència duradora i validada per a captures importades, limita el procediment a `--dry-run`: no facis `--apply`, no copiïs el JSON a `main` i no el despleguis a Vercel. El pipeline diari existent no rep captures de SurebetMonitor i no les pot preservar. Aquesta limitació evita que una actualització local correcta es publiqui parcialment o desaparegui en la següent exportació.

El manifest per a altres fonts ha d'incloure `schema`, `bookmaker`, `source_capture_id`, `as_of`, `publishable`, `freshness_policy` i `fixtures`. Cada fixture necessita `target_match_id`, `competition_id`, `event_metadata_source: "validated_fixture_match"`, `source_capture_id` i grups amb seleccions i timestamps explícits. Un snapshot sense aquestes proves és rebutjat o només apareix com a saltat al dry-run.
